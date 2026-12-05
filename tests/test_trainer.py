"""Trainer tests — acceptance criterion A7 (resume + atomic checkpoints)."""

from __future__ import annotations

import os
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
import pytest

from greenshift.carbon.simulated import SimulatedSource, clear_spikes, inject_spike
from greenshift.models import Job, SignalType, Urgency
from greenshift.trainer.model import MLP, make_moons
from greenshift.trainer.pausable import (load_checkpoint, read_status, save_checkpoint,
                                         train)


@pytest.fixture
def ckpt(tmp_path):
    return str(tmp_path / "checkpoint.npz")


def training_job(**kw):
    base = dict(name="model-training", urgency=Urgency.DEADLINE, duration_minutes=10,
                avg_power_watts=300.0, pausable=True,
                deadline=datetime.now(timezone.utc) + timedelta(hours=6))
    base.update(kw)
    return Job(**base)


# ------------------------------------------------------------------- the model
def test_make_moons_shape_and_balance():
    X, y = make_moons(n=600)
    assert X.shape == (600, 2) and y.shape == (600, 1)
    assert 0.4 < y.mean() < 0.6


def test_model_learns_a_nonlinear_boundary():
    """Sanity check: the job must be real work, not a sleep loop."""
    X, y = make_moons(n=600, seed=0)
    model = MLP(seed=0)
    first = model.train_epoch(X, y, lr=0.5)
    for _ in range(80):
        last = model.train_epoch(X, y, lr=0.5)
    assert last < first
    assert model.accuracy(X, y) > 0.80


# ------------------------------------------------------------------------- A7
def test_a7_checkpoint_roundtrip(ckpt):
    model = MLP(seed=1)
    save_checkpoint(ckpt, model, epoch=7, loss_history=[0.5, 0.4, 0.3])
    loaded = load_checkpoint(ckpt)
    assert loaded["epoch"] == 7
    assert loaded["loss_history"] == [0.5, 0.4, 0.3]
    for k in ("W1", "b1", "W2", "b2"):
        np.testing.assert_allclose(loaded["state"][k], model.state()[k])


def test_a7_checkpoint_write_is_atomic(ckpt, monkeypatch):
    """A crash mid-write must leave the previous checkpoint intact.

    If this failed, pausing would *lose* work instead of saving carbon.
    """
    good = MLP(seed=1)
    save_checkpoint(ckpt, good, epoch=5, loss_history=[0.5])
    before = Path(ckpt).read_bytes()

    real_replace = os.replace

    def exploding_replace(src, dst):
        raise OSError("simulated crash during rename")

    monkeypatch.setattr(os, "replace", exploding_replace)
    with pytest.raises(OSError):
        save_checkpoint(ckpt, MLP(seed=2), epoch=6, loss_history=[0.1])
    monkeypatch.setattr(os, "replace", real_replace)

    assert Path(ckpt).read_bytes() == before
    assert load_checkpoint(ckpt)["epoch"] == 5


def test_a7_no_partial_file_left_at_the_target_path(ckpt):
    """The target path is only ever a complete file; temps go elsewhere."""
    save_checkpoint(ckpt, MLP(seed=1), epoch=3, loss_history=[0.2])
    assert load_checkpoint(ckpt) is not None
    assert not Path(ckpt + ".tmp").exists()
    assert not Path(ckpt + ".tmp.npz").exists()


def test_a7_resume_continues_at_the_right_epoch(ckpt):
    """Training resumed at epoch 5 of 8 must run exactly the 3 remaining epochs."""
    clear_spikes()
    source = SimulatedSource()
    save_checkpoint(ckpt, MLP(seed=0), epoch=5, loss_history=[0.9] * 5)

    result = train(total_epochs=8, checkpoint_path=ckpt, source=source,
                   job=training_job(), epoch_seconds=0.0, log_to_ledger=False)

    assert result["resumed_from"] == 5
    assert load_checkpoint(ckpt)["epoch"] == 8
    assert len(load_checkpoint(ckpt)["loss_history"]) == 8


def test_a7_resume_does_not_redo_finished_epochs(ckpt):
    clear_spikes()
    save_checkpoint(ckpt, MLP(seed=0), epoch=10, loss_history=[0.1] * 10)
    result = train(total_epochs=10, checkpoint_path=ckpt, source=SimulatedSource(),
                   job=training_job(), log_to_ledger=False)
    assert result["resumed_from"] == 10
    assert load_checkpoint(ckpt)["epoch"] == 10


def test_a7_missing_checkpoint_starts_fresh(ckpt):
    assert load_checkpoint(ckpt) is None


def test_a7_corrupt_checkpoint_is_ignored_not_fatal(ckpt):
    """A truncated file restarts training rather than crashing the job."""
    Path(ckpt).write_bytes(b"not an npz file at all")
    assert load_checkpoint(ckpt) is None


# ------------------------------------------------------------- pause on a spike
def test_training_pauses_on_a_spike_and_resumes(ckpt):
    """The demo path: spike -> pause -> spike expires -> resume from checkpoint."""
    clear_spikes()
    source = SimulatedSource()
    window_avg = source.current().g_per_kwh

    # A spike that is live now and expires shortly, so resume happens by itself.
    inject_spike(start=datetime.now(timezone.utc), minutes=0.05,
                 g_per_kwh=window_avg * 4)

    from greenshift.models import Decision

    decision = Decision(job_name="model-training", run_now=False,
                        start_at=datetime.now(timezone.utc),
                        expected_g_now=0.0, expected_g_best=0.0, saving_pct=0.0,
                        reason="test", signal_type=SignalType.AVERAGE,
                        window_avg_g=window_avg)

    result = train(total_epochs=3, checkpoint_path=ckpt, source=source,
                   job=training_job(), decision=decision, epoch_seconds=0.0,
                   pause_poll_seconds=0.2, max_wait_seconds=20.0,
                   log_to_ledger=True)

    assert result["pauses"] >= 1, "a 4x spike should have paused training"
    assert result["epochs"] == 3
    assert load_checkpoint(ckpt)["epoch"] == 3  # finished despite pausing

    from greenshift import ledger

    kinds = [e["kind"] for e in ledger.recent_events(50)]
    assert "paused" in kinds and "resumed" in kinds

    # Pausing avoided the spike, so the ledger must show a saving against
    # the no-pause baseline (it used to record a baseline of 0).
    assert result["baseline_g_co2"] > result["g_co2"]
    run = ledger.recent_runs(1)[0]
    assert run["baseline_g_co2"] == pytest.approx(result["baseline_g_co2"])
    assert run["baseline_g_co2"] > run["g_co2"]


def test_training_does_not_pause_on_a_clean_grid(ckpt):
    clear_spikes()
    source = SimulatedSource()
    result = train(total_epochs=3, checkpoint_path=ckpt, source=source,
                   job=training_job(), epoch_seconds=0.0, log_to_ledger=False)
    assert result["pauses"] == 0
    # No pause, nothing avoided: baseline and actual are the same work.
    assert result["baseline_g_co2"] == pytest.approx(result["g_co2"])


def test_deadline_pressure_prevents_pausing(ckpt):
    """With the deadline already past, a spike must not stop the job."""
    clear_spikes()
    source = SimulatedSource()
    inject_spike(minutes=5, g_per_kwh=5000.0)
    job = training_job(deadline=datetime.now(timezone.utc) - timedelta(minutes=1))
    result = train(total_epochs=2, checkpoint_path=ckpt, source=source, job=job,
                   epoch_seconds=0.0, pause_poll_seconds=0.1,
                   max_wait_seconds=5.0, log_to_ledger=False)
    assert result["pauses"] == 0


# -------------------------------------------------------------------- reporting
def test_training_records_energy_and_co2(ckpt):
    clear_spikes()
    result = train(total_epochs=3, checkpoint_path=ckpt, source=SimulatedSource(),
                   job=training_job(), epoch_seconds=0.0, log_to_ledger=False)
    assert result["energy_kwh"] > 0 and result["g_co2"] > 0
    assert result["g_co2_low"] < result["g_co2"] < result["g_co2_high"]


def test_status_file_is_published_for_the_dashboard(ckpt):
    clear_spikes()
    train(total_epochs=2, checkpoint_path=ckpt, source=SimulatedSource(),
          job=training_job(), epoch_seconds=0.0, log_to_ledger=False)
    status = read_status()
    assert status["status"] == "done"
    assert status["epoch"] == 2 and status["total_epochs"] == 2
    assert "accuracy" in status
