"""Example 3 -- A long AI job that pauses during a carbon spike and resumes.

Run:  python examples/03_pause_resume.py      (about 15 seconds)

Runs the real pausable trainer against the simulated grid and injects spikes
from a background thread, the same way the dashboard's "Simulate carbon
spike" button does.  Shows four things:

  A. the pause/resume rule as a table
  B. a live pause during a spike, then resume from the same epoch
  C. surviving a crash: a restarted job continues from its checkpoint
  D. deadline beats carbon: with no time left, it trains straight through
"""

from __future__ import annotations

import _common as ex  # must be first: isolates state

import logging
import sys
import threading
import time
from datetime import datetime, timedelta, timezone

from greenshift import ledger
from greenshift.carbon.simulated import SimulatedSource, clear_spikes, inject_spike
from greenshift.models import Job, Urgency
from greenshift.scheduler import should_pause, should_resume
from greenshift.trainer.pausable import train

sys.stdout.reconfigure(line_buffering=True)  # keep trainer logs in order
logging.basicConfig(level=logging.INFO, format="    [trainer] %(message)s", stream=sys.stdout)
logging.getLogger("greenshift.carbon").setLevel(logging.WARNING)

FAST = dict(epoch_seconds=0.4, pause_poll_seconds=0.5, max_wait_seconds=20)


def part_a_rule_table() -> None:
    ex.section("A. The rule: pause at >= 1.3x normal, resume at <= 1.05x, deadline wins")
    ref = 300.0
    rows = [
        ("normal grid",              300, timedelta(hours=3)),
        ("a bit dirtier (+20%)",     360, timedelta(hours=3)),
        ("spike (+30%)",             390, timedelta(hours=3)),
        ("big spike (2x)",           600, timedelta(hours=3)),
        ("big spike, no time left",  600, timedelta(0)),
    ]
    print(f"  normal (reference window average) = {ref:.0f} g/kWh")
    print(f"  {'Situation':<26}{'Grid':>6}{'Time left':>11}   {'If running':<12}{'If paused'}")
    for label, g, slack in rows:
        pause = "PAUSE" if should_pause(g, ref, slack) else "keep going"
        resume = "RESUME" if should_resume(g, ref, slack) else "stay paused"
        print(f"  {label:<26}{g:>6.0f}{str(slack)[:-3]:>11}   {pause:<12}{resume}")


def part_b_live_spike() -> None:
    ex.section("B. Live: train 8 epochs, a 900 g/kWh spike hits after ~1.5 s")
    clear_spikes()

    def spike_later() -> None:
        time.sleep(1.5)
        inject_spike(minutes=0.05, g_per_kwh=900)  # 3-second spike
        print("    >>> spike injected: 900 g/kWh for 3 seconds")

    threading.Thread(target=spike_later, daemon=True).start()
    result = train(8, checkpoint_path=str(ex.STATE_DIR / "b.npz"),
                   source=SimulatedSource(), **FAST)
    print(f"  Result: {result['epochs']} epochs, accuracy {result['accuracy']:.1%}, "
          f"paused {result['pauses']}x, ~{result['energy_kwh'] * 1000:.2f} Wh")

    print("  Ledger timeline:")
    for e in reversed(ledger.recent_events(limit=10)):
        print(f"    {e['created_at'][11:19]}  {e['kind']:<24}{e['detail']}")


def part_c_crash_and_resume() -> None:
    ex.section("C. Crash recovery: stop after 3 epochs, restart, it continues at 4")
    ckpt = str(ex.STATE_DIR / "c.npz")
    first = train(3, checkpoint_path=ckpt, source=SimulatedSource(), log_to_ledger=False)
    print(f"  First process stopped after epoch 3 (loss {first['final_loss']:.3f}).")
    print("  ... process killed, machine rebooted, job restarted ...")
    second = train(8, checkpoint_path=ckpt, source=SimulatedSource(), log_to_ledger=False)
    print(f"  Second process resumed_from={second['resumed_from']}, ran epochs 4-8, "
          f"final loss {second['final_loss']:.3f}, accuracy {second['accuracy']:.1%}.")
    print("  No epoch was repeated. Checkpoints are written to a temp file and")
    print("  renamed in one step, so a crash mid-save can never corrupt them.")


def part_d_deadline_wins() -> None:
    ex.section("D. Deadline beats carbon: grid is dirty but there is no time left")
    clear_spikes()
    inject_spike(minutes=1, g_per_kwh=900)  # dirty for the whole run
    overdue = Job("model-training", Urgency.DEADLINE, duration_minutes=120,
                  avg_power_watts=300, pausable=True,
                  deadline=datetime.now(timezone.utc) - timedelta(minutes=1))
    # Reference is "normal" for this hour, so 900 g/kWh is clearly a spike.
    result = train(4, checkpoint_path=str(ex.STATE_DIR / "d.npz"), job=overdue,
                   source=_NormalReference(SimulatedSource()), log_to_ledger=False, **FAST)
    clear_spikes()
    print(f"  Grid at 900 g/kWh throughout, deadline already reached: "
          f"paused {result['pauses']}x, finished all {result['epochs']} epochs.")
    print("  Missing a deadline is a worse failure than one dirty run.")


class _NormalReference:
    """Wraps a source so the trainer's start-up reading is the normal level.

    Without this, the trainer would read 900 at start-up and treat the spike
    itself as "normal" -- correct behaviour, but it would hide the point of
    part D, which is the deadline rule.
    """

    def __init__(self, inner: SimulatedSource) -> None:
        self.inner = inner
        self.name, self.signal_type = inner.name, inner.signal_type
        self._first = True

    def current(self, region=None):
        point = self.inner.current(region)
        if self._first:
            self._first = False
            point.g_per_kwh = 300.0
        return point


def main() -> None:
    ex.banner("Example 3: pause on a carbon spike, resume, never miss a deadline")
    part_a_rule_table()
    part_b_live_spike()
    part_c_crash_and_resume()
    part_d_deadline_wins()


if __name__ == "__main__":
    main()
