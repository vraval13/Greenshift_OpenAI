"""Example 1 -- How the scheduler decides, in eight scenarios.

Run:  python examples/01_scheduler_scenarios.py

It is 18:00 UTC (evening peak).  The same grid forecast is used throughout so
you can see how urgency, deadlines and the min-saving threshold change the
answer.  Everything is deterministic and offline.
"""

from __future__ import annotations

import _common as ex  # must be first: isolates state

import random
from datetime import timedelta

from greenshift.models import ForecastPoint, Job, Urgency
from greenshift.scheduler import decide, window_avg

NOW = ex.NOW
FORECAST = ex.make_forecast(hours=24)


def scenario(n: int, title: str, job: Job, forecast=FORECAST, min_saving_pct=15.0):
    ex.section(f"{n}. {title}")
    d = decide(job, forecast, NOW, min_saving_pct=min_saving_pct)
    ex.show_decision(job, d)
    return d


def main() -> None:
    ex.banner("Example 1: the scheduler in eight scenarios (now = 18:00 UTC)")
    print("\nThe grid tonight (hourly):")
    ex.chart(FORECAST, every=2)

    # 1. Urgent work never waits, even though the grid is near its dirtiest.
    scenario(1, "Urgent: a developer is waiting on PR checks",
             Job("pr-checks", Urgency.URGENT, duration_minutes=6, avg_power_watts=25))

    # 2. Flexible work slides into the overnight trough.
    scenario(2, "Flexible: nightly tests, may wait up to 12 h",
             Job("nightly-tests", Urgency.FLEXIBLE, duration_minutes=40,
                 avg_power_watts=25, max_delay_hours=12))

    # 3. A deadline cuts the search off before the deepest dip.
    scenario(3, "Deadline 01:00: an eval that must be ready for a 1 am report",
             Job("eval-suite", Urgency.DEADLINE, duration_minutes=60, avg_power_watts=150,
                 deadline=NOW + timedelta(hours=7)))
    print("  Note      The cleanest hour (03:00) is after the deadline, so it picks the")
    print("            cleanest window that still finishes by 01:00.")

    # 4. The long AI job: 2 hours, has until 08:00 tomorrow.
    scenario(4, "Deadline 08:00: 2-hour model training on a GPU box",
             Job("model-training", Urgency.DEADLINE, duration_minutes=120,
                 avg_power_watts=300, deadline=NOW + timedelta(hours=14), pausable=True))

    # 5. A nearly flat grid: shifting would save almost nothing.
    gentle = [ForecastPoint(p.start, p.end, 300 - 0.4 * i) for i, p in
              enumerate(ex.flat_forecast(300))]
    scenario(5, "Nearly flat grid: is a tiny saving worth the wait?",
             Job("backup", Urgency.FLEXIBLE, duration_minutes=60, avg_power_watts=60,
                 max_delay_hours=8), forecast=gentle)
    print("  Note      Below min_saving_pct (15%) it runs now: waiting has its own cost.")

    # 6. No slack: the deadline is closer than the job's own duration.
    scenario(6, "No slack: 40-minute job due in 30 minutes",
             Job("hotfix-build", Urgency.DEADLINE, duration_minutes=40, avg_power_watts=25,
                 deadline=NOW + timedelta(minutes=30)))

    # 7. Forecast gap: we refuse to guess about hours we have no data for.
    scenario(7, "Forecast too short: only 2 h of data for a 3-hour job",
             Job("data-export", Urgency.FLEXIBLE, duration_minutes=180, avg_power_watts=80,
                 max_delay_hours=12), forecast=FORECAST[:4])

    # 8. Same job, different threshold: the knob teams actually tune.
    ex.section("8. Nightly tests allowed to wait 5 h, at three min_saving_pct settings")
    job = Job("nightly-tests", Urgency.FLEXIBLE, 40, 25, max_delay_hours=5)
    for threshold in (5, 15, 30):
        d = decide(job, FORECAST, NOW, min_saving_pct=threshold)
        what = "RUN NOW" if d.run_now else f"SCHEDULE {d.start_at:%H:%M}"
        print(f"  min_saving_pct={threshold:>2}%  ->  {what:<15} {d.reason}")

    # How a window is costed: time-weighted across the slots it touches.
    ex.section("How a window is scored: time-weighted average")
    start = NOW + timedelta(hours=8)  # 02:00
    end = start + timedelta(minutes=45)
    avg = window_avg(FORECAST, start, end)
    print(f"  A 45-min job from 02:00 covers 30 min of the 02:00 slot (125 g)")
    print(f"  and 15 min of the 02:30 slot (115 g):")
    print(f"    (125 x 30 + 115 x 15) / 45 = {avg:.1f} g/kWh")

    # The two hard rules, checked on many random cases.
    ex.section("Hard rules, checked on 2,000 random jobs and forecasts")
    rng = random.Random(1)
    checked = 0
    for _ in range(2000):
        fc = [ForecastPoint(NOW + timedelta(minutes=30 * i),
                            NOW + timedelta(minutes=30 * (i + 1)), rng.uniform(50, 500))
              for i in range(rng.randint(2, 96))]
        urgency = rng.choice(list(Urgency))
        dur = rng.choice([5, 30, 45, 90, 240])
        deadline = NOW + timedelta(minutes=rng.randint(1, 48 * 60))
        job = Job("random", urgency, dur, rng.uniform(10, 500),
                  deadline=deadline if urgency == Urgency.DEADLINE else None,
                  max_delay_hours=rng.randint(1, 24))
        d = decide(job, fc, NOW, min_saving_pct=rng.uniform(0, 40))
        if urgency == Urgency.URGENT:
            assert d.run_now and d.start_at == NOW, "urgent job was delayed"
        if job.deadline and not d.run_now:
            assert d.start_at + timedelta(minutes=dur) <= job.deadline, "missed deadline"
        assert d.start_at >= NOW
        checked += 1
    print(f"  {checked} decisions: 0 urgent jobs delayed, 0 deadlines missed.")


if __name__ == "__main__":
    main()
