"""Deadline-aware cleanest-window scheduler.

Deliberately plain arithmetic rather than a model: a decision that delays
someone's build has to be explainable in one sentence and reproducible in a
test.  Two invariants are enforced with assertions because violating them
would make the tool worse than useless:

  1. An urgent job is never delayed.
  2. No job is ever scheduled to finish after its deadline.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta
from typing import List, Optional, Tuple

from .models import Decision, ForecastPoint, Job, SignalType, Urgency

log = logging.getLogger("greenshift.scheduler")

SLOT_MINUTES = 30


def _snap_up(dt: datetime, minutes: int = SLOT_MINUTES) -> datetime:
    """Round up to the next slot boundary (candidate starts align to slots)."""
    floored = dt.replace(minute=(dt.minute // minutes) * minutes, second=0, microsecond=0)
    return floored if floored == dt else floored + timedelta(minutes=minutes)


def window_avg(forecast: List[ForecastPoint], start: datetime, end: datetime) -> Optional[float]:
    """Time-weighted mean intensity over [start, end).

    Partial overlaps are weighted by the minutes they actually cover, so a job
    straddling a slot boundary is costed correctly.  Returns None when the
    forecast does not fully cover the window -- the caller must not guess.
    """
    if end <= start:
        return None
    total_minutes = 0.0
    weighted = 0.0
    for point in forecast:
        overlap_start = max(start, point.start)
        overlap_end = min(end, point.end)
        if overlap_end <= overlap_start:
            continue
        minutes = (overlap_end - overlap_start).total_seconds() / 60.0
        weighted += point.g_per_kwh * minutes
        total_minutes += minutes

    required = (end - start).total_seconds() / 60.0
    # Allow a sub-second rounding gap but nothing larger: a real gap means we
    # have no basis for a claim about that window.
    if total_minutes + 0.01 < required:
        return None
    return weighted / total_minutes


def _fmt(dt: datetime) -> str:
    return dt.strftime("%H:%M")


def decide(job: Job, forecast: List[ForecastPoint], now: datetime,
           min_saving_pct: float = 15.0) -> Decision:
    """Pick the cleanest start time for `job` that respects its deadline."""
    duration = timedelta(minutes=job.duration_minutes)
    signal = SignalType.AVERAGE

    def run_now(reason: str, g_now: float = 0.0, avg_now: float = 0.0) -> Decision:
        return Decision(
            job_name=job.name,
            run_now=True,
            start_at=now,
            expected_g_now=g_now,
            expected_g_best=g_now,
            saving_pct=0.0,
            reason=reason,
            signal_type=signal,
            window_avg_g=avg_now,
        )

    # 1. Urgent work is never delayed, whatever the grid is doing.
    if job.urgency == Urgency.URGENT:
        avg_now = window_avg(forecast, now, now + duration) or 0.0
        energy = job.avg_power_watts / 1000.0 * (job.duration_minutes / 60.0)
        return run_now("Urgent job: runs immediately.", energy * avg_now, avg_now)

    # 2. Latest moment we could still start and finish in time.
    if job.urgency == Urgency.DEADLINE:
        if job.deadline is None:
            raise ValueError(f"Job {job.name!r} has urgency 'deadline' but no deadline set")
        latest = job.deadline - duration
    else:  # FLEXIBLE
        latest = now + timedelta(hours=job.max_delay_hours) - duration

    energy_kwh = job.avg_power_watts / 1000.0 * (job.duration_minutes / 60.0)
    avg_now = window_avg(forecast, now, now + duration)

    if latest <= now:
        g = energy_kwh * (avg_now or 0.0)
        return run_now("No slack before deadline.", g, avg_now or 0.0)

    if avg_now is None:
        # We cannot even cost "run now", so we have no baseline to shift against.
        return run_now("Forecast does not cover this job; running now.")

    g_now = energy_kwh * avg_now

    # 3-5. Score every 30-minute candidate start and keep the cleanest.
    #      Ties go to the earliest start: finishing sooner is free optionality.
    best_start: Optional[datetime] = None
    best_avg: Optional[float] = None
    candidate = _snap_up(now)
    while candidate <= latest:
        avg = window_avg(forecast, candidate, candidate + duration)
        if avg is not None and (best_avg is None or avg < best_avg - 1e-9):
            best_avg, best_start = avg, candidate
        candidate += timedelta(minutes=SLOT_MINUTES)

    # 9. No fully-covered candidate window => don't speculate, run now.
    if best_start is None or best_avg is None:
        return run_now("No fully-covered forecast window before the deadline; running now.",
                       g_now, avg_now)

    g_best = energy_kwh * best_avg
    saving_pct = ((g_now - g_best) / g_now * 100.0) if g_now > 0 else 0.0

    # 8. Waiting has its own costs (latency, scheduling complexity); only do it
    #    when the payoff clears the bar.
    if saving_pct < min_saving_pct:
        return Decision(
            job_name=job.name,
            run_now=True,
            start_at=now,
            expected_g_now=g_now,
            expected_g_best=g_now,
            saving_pct=0.0,
            reason=f"Only {saving_pct:.0f}% saving; not worth waiting.",
            signal_type=signal,
            window_avg_g=avg_now,
        )

    end_at = best_start + duration
    reason = (
        f"Cleanest window {_fmt(best_start)}-{_fmt(end_at)} UTC "
        f"(avg {best_avg:.0f} g/kWh vs {avg_now:.0f} now): -{saving_pct:.0f}% CO2."
    )
    decision = Decision(
        job_name=job.name,
        run_now=False,
        start_at=best_start,
        expected_g_now=g_now,
        expected_g_best=g_best,
        saving_pct=saving_pct,
        reason=reason,
        signal_type=signal,
        window_avg_g=best_avg,
    )

    # Hard invariants (CLAUDE.md): assert rather than trust the arithmetic.
    assert decision.start_at >= now, "scheduler produced a start time in the past"
    if job.deadline is not None:
        assert decision.start_at + duration <= job.deadline, (
            f"scheduler would miss the deadline for {job.name}"
        )
    return decision


def should_pause(current_g: float, window_avg_g: float, time_left_before_latest: timedelta,
                 spike_factor: float = 1.3) -> bool:
    """Pause a pausable job during a carbon spike -- but only if we have slack.

    Slack is the safety valve: once `time_left_before_latest` runs out we keep
    computing through a dirty grid rather than miss a deadline.
    """
    if time_left_before_latest <= timedelta(0):
        return False
    if window_avg_g <= 0:
        return False
    return current_g >= window_avg_g * spike_factor


def should_resume(current_g: float, window_avg_g: float,
                  time_left_before_latest: timedelta,
                  resume_factor: float = 1.05) -> bool:
    """Resume when the grid recovers, or unconditionally when slack is gone."""
    if time_left_before_latest <= timedelta(0):
        return True  # never miss a deadline
    if window_avg_g <= 0:
        return True
    return current_g <= window_avg_g * resume_factor


def cleanest_window(forecast: List[ForecastPoint], duration_minutes: int,
                    now: Optional[datetime] = None) -> Tuple[Optional[datetime], Optional[float]]:
    """Convenience for the CLI/dashboard: cleanest start in the whole forecast."""
    if not forecast:
        return None, None
    duration = timedelta(minutes=duration_minutes)
    start_from = now or forecast[0].start
    best: Tuple[Optional[datetime], Optional[float]] = (None, None)
    candidate = _snap_up(start_from)
    horizon = forecast[-1].end
    while candidate + duration <= horizon:
        avg = window_avg(forecast, candidate, candidate + duration)
        if avg is not None and (best[1] is None or avg < best[1]):
            best = (candidate, avg)
        candidate += timedelta(minutes=SLOT_MINUTES)
    return best
