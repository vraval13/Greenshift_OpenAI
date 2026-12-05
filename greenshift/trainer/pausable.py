"""Carbon-aware training that checkpoints, pauses on spikes and resumes.

Long AI jobs are the case time-shifting actually matters for, and they are
exactly the ones a scheduler cannot simply defer -- they may already be
running when the grid gets dirty.  So the job watches the grid itself.

Checkpoints are written atomically (temp file + os.replace): a process killed
mid-write must never leave a corrupt checkpoint, because then the pause
feature would *lose* work rather than save carbon.
"""

from __future__ import annotations

import json
import logging
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Optional

import numpy as np

from .. import ledger
from ..carbon.base import CarbonSource
from ..estimator import DEFAULT_PUE, estimate_run
from ..models import Decision, Job, Urgency
from ..scheduler import should_pause, should_resume
from .model import MLP, make_moons

log = logging.getLogger("greenshift.trainer")

DEFAULT_CHECKPOINT = ".greenshift/checkpoint.npz"
STATUS_FILE = Path(os.environ.get("GREENSHIFT_TRAINER_STATUS",
                                  ".greenshift/trainer_status.json"))


# --------------------------------------------------------------------------
# Status is published to a file so the dashboard (a separate process) can show
# live epoch/paused state without the two processes sharing memory.
# --------------------------------------------------------------------------

def write_status(**fields: Any) -> None:
    STATUS_FILE.parent.mkdir(parents=True, exist_ok=True)
    payload = read_status()
    payload.update(fields)
    payload["updated_at"] = datetime.now(timezone.utc).isoformat()
    tmp = STATUS_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(payload, indent=2))
    os.replace(tmp, STATUS_FILE)


def read_status() -> Dict[str, Any]:
    try:
        return json.loads(STATUS_FILE.read_text())
    except (OSError, ValueError):
        return {}


def save_checkpoint(path: str, model: MLP, epoch: int, loss_history: list) -> None:
    """Atomic checkpoint write: temp file first, then a single rename."""
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_suffix(target.suffix + ".tmp")
    state = model.state()
    np.savez(tmp, epoch=np.array(epoch), loss_history=np.array(loss_history,
             dtype=float), **state)
    # np.savez appends .npz when the name lacks it; resolve what it wrote.
    written = tmp if tmp.exists() else Path(str(tmp) + ".npz")
    os.replace(written, target)


def load_checkpoint(path: str) -> Optional[Dict[str, Any]]:
    target = Path(path)
    if not target.exists():
        return None
    try:
        with np.load(target, allow_pickle=False) as data:
            return {
                "epoch": int(data["epoch"]),
                "loss_history": [float(x) for x in data["loss_history"]],
                "state": {k: np.array(data[k]) for k in ("W1", "b1", "W2", "b2")},
            }
    except Exception as exc:  # noqa: BLE001 - a bad checkpoint restarts, never crashes
        log.warning("Ignoring unreadable checkpoint %s: %s", target, exc)
        return None


def train(total_epochs: int, checkpoint_path: str = DEFAULT_CHECKPOINT,
          source: Optional[CarbonSource] = None, job: Optional[Job] = None,
          decision: Optional[Decision] = None, poll_every_epochs: int = 1,
          epoch_seconds: float = 0.0, pause_poll_seconds: float = 5.0,
          max_wait_seconds: Optional[float] = None,
          log_to_ledger: bool = True) -> Dict[str, Any]:
    """Train for `total_epochs`, pausing while the grid is dirty.

    Resumes from `checkpoint_path` if one exists, so an interrupted run never
    repeats finished work.
    """
    from ..carbon import get_source

    source = source or get_source("sim", probe=False)
    job_name = job.name if job else "model-training"
    power = job.avg_power_watts if job else 300.0

    # Reference intensity that defines "normal" for spike detection.
    #
    # The planned window average is only a fair yardstick while we are
    # actually inside the window the scheduler picked. Started outside it
    # (someone ran `greenshift train` by hand at a dirty hour), that average
    # is lower than anything we will ever see, so every epoch would look like
    # a spike and the job would pause until its deadline forced it through.
    # Outside the planned window we therefore anchor on the prevailing
    # intensity at start-up, and detect genuine departures from it.
    started_at = datetime.now(timezone.utc)
    window_avg = source.current().g_per_kwh
    if decision is not None and decision.window_avg_g:
        planned_end = decision.start_at + timedelta(
            minutes=job.duration_minutes if job else 120)
        if decision.start_at <= started_at <= planned_end:
            window_avg = decision.window_avg_g

    # Latest moment we may still be paused: after this we push on regardless,
    # because missing a deadline is a worse failure than a dirty run.
    if job and job.deadline:
        latest_finish = job.deadline
    else:
        latest_finish = datetime.now(timezone.utc) + timedelta(hours=12)

    X, y = make_moons(seed=0)
    model = MLP(seed=0)
    start_epoch = 0
    loss_history: list = []

    resumed = load_checkpoint(checkpoint_path)
    if resumed:
        model.load_state(resumed["state"])
        start_epoch = resumed["epoch"]
        loss_history = list(resumed["loss_history"])
        log.info("Resumed from epoch %d", start_epoch)
        if log_to_ledger:
            ledger.log_event("resumed_from_checkpoint", job_name,
                             f"epoch={start_epoch}")

    run_id = None
    if log_to_ledger:
        run_id = ledger.start_run(
            job_name,
            urgency=job.urgency if job else Urgency.DEADLINE,
            baseline_g_co2=0.0,
            status="running",
        )

    write_status(job_name=job_name, status="running", epoch=start_epoch,
                 total_epochs=total_epochs, loss=(loss_history[-1] if loss_history else None),
                 paused=False, window_avg_g=round(window_avg, 1),
                 source=source.name, signal_type=source.signal_type.value)

    total_energy_kwh = 0.0
    total_g = 0.0
    pauses = 0
    wait_started = time.time()

    # Baseline = the same work with no pausing.  Without a pause, the work done
    # after resuming would have run *during* the spike instead, so for as many
    # seconds of work as the pause lasted we cost the baseline at the
    # intensity seen while paused.  Epochs that never paused cost the same in
    # both columns, so the difference is exactly what pausing avoided.
    baseline_g = 0.0
    owed_s = 0.0        # seconds of work that would have hit the spike
    owed_g = 0.0        # mean intensity seen while paused

    for epoch in range(start_epoch, total_epochs):
        epoch_start = time.time()
        loss = model.train_epoch(X, y, lr=0.5)
        loss_history.append(loss)
        if epoch_seconds > 0:
            time.sleep(epoch_seconds)  # make the demo visible to the eye
        duration_s = max(time.time() - epoch_start, 1e-3)

        # Checkpoint BEFORE considering a pause, so a pause can never lose an epoch.
        save_checkpoint(checkpoint_path, model, epoch + 1, loss_history)

        intensity = source.current().g_per_kwh
        est = estimate_run(duration_s, power, intensity, pue=DEFAULT_PUE,
                           include_embodied=False)
        total_energy_kwh += est["energy_kwh"]
        total_g += est["g_co2"]
        if owed_s > 0:
            dirty = min(1.0, owed_s / duration_s)
            baseline_g += est["energy_kwh"] * (dirty * owed_g + (1 - dirty) * intensity)
            owed_s = max(0.0, owed_s - duration_s)
        else:
            baseline_g += est["g_co2"]

        write_status(status="running", epoch=epoch + 1, total_epochs=total_epochs,
                     loss=round(loss, 4), paused=False,
                     current_g=round(intensity, 1),
                     energy_kwh=round(total_energy_kwh, 6), g_co2=round(total_g, 3))

        if (epoch + 1) % max(1, poll_every_epochs) != 0:
            continue

        slack = latest_finish - datetime.now(timezone.utc)
        if should_pause(intensity, window_avg, slack):
            pauses += 1
            log.info("Paused at epoch %d (grid %.0f vs planned %.0f g/kWh)",
                     epoch + 1, intensity, window_avg)
            if log_to_ledger:
                ledger.log_event("paused", job_name,
                                 f"epoch={epoch + 1} current={intensity:.0f} "
                                 f"window_avg={window_avg:.0f}")
                if run_id:
                    ledger.set_run_status(run_id, "paused")
            write_status(status="paused", paused=True, epoch=epoch + 1,
                         current_g=round(intensity, 1))

            wait_started = time.time()
            seen = [intensity]
            while True:
                time.sleep(pause_poll_seconds)
                intensity = source.current().g_per_kwh
                seen.append(intensity)
                slack = latest_finish - datetime.now(timezone.utc)
                write_status(current_g=round(intensity, 1))
                if should_resume(intensity, window_avg, slack):
                    break
                if (max_wait_seconds is not None
                        and time.time() - wait_started > max_wait_seconds):
                    log.warning("Pause wait exceeded %.0fs; resuming to protect the deadline",
                                max_wait_seconds)
                    break

            # The pause's readings, excluding the final one that allowed the resume.
            dirty_readings = seen[:-1] or seen
            paused_s = time.time() - wait_started
            owed_g = ((owed_g * owed_s + sum(dirty_readings) / len(dirty_readings) * paused_s)
                      / (owed_s + paused_s)) if (owed_s + paused_s) > 0 else owed_g
            owed_s += paused_s

            log.info("Resumed from epoch %d (grid %.0f g/kWh)", epoch + 1, intensity)
            if log_to_ledger:
                ledger.log_event("resumed", job_name,
                                 f"epoch={epoch + 1} current={intensity:.0f}")
                if run_id:
                    ledger.set_run_status(run_id, "running")
            write_status(status="running", paused=False, epoch=epoch + 1)

    accuracy = model.accuracy(X, y)
    low, high = total_g * 0.7, total_g * 1.3
    if log_to_ledger and run_id:
        ledger.finish_run(run_id, total_energy_kwh, total_g, low, high, status="done",
                          baseline_g_co2=baseline_g)
        saved = max(0.0, baseline_g - total_g)
        ledger.log_event("training_done", job_name,
                         f"epochs={total_epochs} acc={accuracy:.3f} pauses={pauses} "
                         f"saved={saved:.3f} g")
    write_status(status="done", paused=False, epoch=total_epochs,
                 accuracy=round(accuracy, 4), pauses=pauses,
                 energy_kwh=round(total_energy_kwh, 6), g_co2=round(total_g, 3))

    return {
        "epochs": total_epochs,
        "accuracy": accuracy,
        "final_loss": loss_history[-1] if loss_history else None,
        "pauses": pauses,
        "energy_kwh": total_energy_kwh,
        "g_co2": total_g,
        "g_co2_low": low,
        "g_co2_high": high,
        "baseline_g_co2": baseline_g,
        "resumed_from": start_epoch,
    }
