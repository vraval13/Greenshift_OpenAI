"""Example 5 -- A week of jobs, end to end, and the savings ledger it produces.

Run:  python examples/05_week_of_savings.py

Simulates seven days of a small team's compute, going through the same path
as production: decide() -> schedule() -> runner -> dispatch() -> ledger.
GitHub is replaced by an in-memory stand-in, and each day's grid has its own
noise so the days differ.

  every day   09:00, 13:00, 16:00  pr-checks       urgent     6 min    25 W
  every day   18:00                nightly-tests   flexible  40 min    25 W
  every day   20:00                nightly-backup  flexible  90 min    60 W
  Saturday    18:00                weekly-eval     deadline   3 h     400 W
"""

from __future__ import annotations

import _common as ex  # must be first: isolates state

import logging
from collections import defaultdict
from datetime import timedelta

from greenshift import ledger
from greenshift.config import Config
from greenshift.github.dispatcher import dispatch, schedule
from greenshift.models import Job, Urgency
from greenshift.runner import run_due
from greenshift.scheduler import decide

logging.basicConfig(level=logging.WARNING)


def gh(workflow: str) -> dict:
    return {"type": "github", "repo": "you/greenshift-demo", "workflow": workflow}


PR_CHECKS = Job("pr-checks", Urgency.URGENT, 6, 25, target=gh("pr-checks.yml"))
NIGHTLY = Job("nightly-tests", Urgency.FLEXIBLE, 40, 25, max_delay_hours=12,
              target=gh("nightly-tests.yml"))
BACKUP = Job("nightly-backup", Urgency.FLEXIBLE, 90, 60, max_delay_hours=10,
             target=gh("backup.yml"))
EVAL = Job("weekly-eval", Urgency.DEADLINE, 180, 400, target=gh("eval.yml"))

CONFIG = Config(source="sim", min_saving_pct=15.0, pue=1.2,
                jobs=[PR_CHECKS, NIGHTLY, BACKUP, EVAL])
RUNNER_LAG = timedelta(minutes=1)  # the runner loop polls every 60 s


def submit(job: Job, at, day: int, github: ex.FakeGitHub) -> None:
    """What happens when a job is triggered at time `at`."""
    forecast = ex.make_forecast(start=at, hours=24, noise=30.0, seed=day)
    d = decide(job, forecast, at, min_saving_pct=CONFIG.min_saving_pct)
    decision_id = schedule(job, d)
    if d.run_now:
        dispatch(job, d, client=github, decision_id=decision_id, now=at)
    else:
        # Fast-forward to when the runner loop would notice it is due.
        run_due(CONFIG, client=github, now=d.start_at + RUNNER_LAG)
    when = "now" if d.run_now else f"-> {d.start_at:%a %H:%M}"
    if job is not PR_CHECKS:
        print(f"    {at:%H:%M} {job.name:<15}{when:<14}{d.reason}")


def main() -> None:
    ex.banner("Example 5: one simulated week through the full pipeline")
    github = ex.FakeGitHub()
    monday = ex.NOW - timedelta(days=ex.NOW.weekday())  # Monday of NOW's week

    for day in range(7):
        base = monday.replace(hour=0) + timedelta(days=day)
        print(f"\n  {base:%A %d %b}")
        for hour in (9, 13, 16):
            submit(PR_CHECKS, base + timedelta(hours=hour), day, github)
        print(f"    09:00/13:00/16:00 pr-checks x3 -> run now (urgent)")
        submit(NIGHTLY, base + timedelta(hours=18), day, github)
        submit(BACKUP, base + timedelta(hours=20), day, github)
        if day == 5:
            EVAL.deadline = base + timedelta(days=1, hours=6)  # Sunday 06:00
            submit(EVAL, base + timedelta(hours=18), day, github)

    runs = ledger.recent_runs(limit=500)
    ex.section(f"GitHub received {len(github.calls)} workflow_dispatch calls; "
               f"the ledger holds {len(runs)} runs")

    by_job = defaultdict(lambda: {"n": 0, "base": 0.0, "act": 0.0, "delay": 0.0})
    for r in runs:
        j = by_job[r["job_name"]]
        j["n"] += 1
        j["base"] += r["baseline_g_co2"]
        j["act"] += r["g_co2"]
        j["delay"] = max(j["delay"], r["delay_minutes"])
    print(f"  {'Job':<16}{'Runs':>5}{'If run at once':>16}{'Actual':>10}{'Saved':>8}"
          f"{'Max delay':>11}")
    for name, j in by_job.items():
        pct = (1 - j["act"] / j["base"]) * 100 if j["base"] else 0.0
        print(f"  {name:<16}{j['n']:>5}{j['base']:>14.0f} g{j['act']:>8.0f} g{pct:>7.0f}%"
              f"{j['delay']:>8.0f} min")

    t = ledger.totals()
    ex.section("Ledger totals (what `greenshift report` and the dashboard show)")
    print(f"  Baseline (every job started immediately)  {t['g_baseline'] / 1000:6.2f} kg CO2")
    print(f"  Actual (GreenShift)                       {t['g_actual'] / 1000:6.2f} kg CO2")
    print(f"  Saved                                     {t['g_saved'] / 1000:6.2f} kg "
          f"({t['pct_saved']:.0f}%)   +/-30%")
    print(f"  Urgent jobs delayed                       {t['urgent_delay_minutes']:6.0f} min"
          "   <- hard rule")
    print("\n  Both columns include PUE and embodied carbon. Embodied carbon does not")
    print("  change with timing, so short CI jobs show a smaller % than the grid")
    print("  difference alone (16% vs a ~70% cleaner grid). The 3-hour, 400 W eval,")
    print("  where electricity dominates, keeps most of it (51% vs 63%).")


if __name__ == "__main__":
    main()
