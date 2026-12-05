"""Scheduler tests — acceptance criteria A1-A4."""

from __future__ import annotations

from datetime import timedelta

import pytest

from greenshift.models import ForecastPoint, Job, Urgency
from greenshift.scheduler import decide, should_pause, should_resume, window_avg


def job(**kw) -> Job:
    base = dict(name="j", urgency=Urgency.FLEXIBLE, duration_minutes=60,
                avg_power_watts=100.0)
    base.update(kw)
    return Job(**base)


# ------------------------------------------------------------------------ A1
def test_a1_urgent_always_runs_now(dip_forecast, now):
    """A1: an urgent job runs immediately even when a huge saving is available."""
    d = decide(job(urgency=Urgency.URGENT), dip_forecast, now)
    assert d.run_now is True
    assert d.start_at == now
    assert d.saving_pct == 0.0
    assert "Urgent" in d.reason


def test_a1_urgent_never_delayed_even_with_deadline(dip_forecast, now):
    d = decide(job(urgency=Urgency.URGENT, deadline=now + timedelta(hours=20)),
               dip_forecast, now)
    assert d.run_now and d.start_at == now


# ------------------------------------------------------------------------ A2
def test_a2_never_schedules_past_deadline(dip_forecast, now):
    """A2: the chosen window must end at or before the deadline."""
    deadline = now + timedelta(hours=5)  # dip is 4h-6h, so it must be truncated
    d = decide(job(urgency=Urgency.DEADLINE, deadline=deadline), dip_forecast, now)
    assert d.start_at + timedelta(minutes=60) <= deadline


@pytest.mark.parametrize("hours", [1, 2, 3, 5, 8, 12, 24])
def test_a2_deadline_respected_across_horizons(dip_forecast, now, hours):
    deadline = now + timedelta(hours=hours)
    j = job(urgency=Urgency.DEADLINE, deadline=deadline, duration_minutes=45)
    d = decide(j, dip_forecast, now)
    assert d.start_at + timedelta(minutes=45) <= deadline
    assert d.start_at >= now


def test_a2_no_slack_runs_now(dip_forecast, now):
    """A deadline that leaves no room must run now, not slip."""
    j = job(urgency=Urgency.DEADLINE, deadline=now + timedelta(minutes=50),
            duration_minutes=60)
    d = decide(j, dip_forecast, now)
    assert d.run_now is True
    assert "No slack" in d.reason


def test_deadline_without_deadline_value_is_an_error(dip_forecast, now):
    with pytest.raises(ValueError):
        decide(job(urgency=Urgency.DEADLINE), dip_forecast, now)


# ------------------------------------------------------------------------ A3
def test_a3_low_saving_runs_now(flat_forecast, now):
    """A3: a flat grid offers no saving, so don't delay anything."""
    d = decide(job(), flat_forecast, now)
    assert d.run_now is True
    assert "not worth waiting" in d.reason


def test_a3_threshold_boundary(dip_forecast, now):
    """A 67% saving clears a 15% bar but not a 90% bar."""
    assert decide(job(), dip_forecast, now, min_saving_pct=15.0).run_now is False
    assert decide(job(), dip_forecast, now, min_saving_pct=90.0).run_now is True


# ------------------------------------------------------------------------ A4
def test_a4_picks_lowest_window(dip_forecast, now):
    """A4: the chosen start must be the cleanest valid candidate."""
    d = decide(job(duration_minutes=60), dip_forecast, now)
    assert d.run_now is False
    assert d.start_at == now + timedelta(hours=4)
    assert d.window_avg_g == pytest.approx(100.0)
    # 100 vs 300 g/kWh => 66.7% less CO2
    assert d.saving_pct == pytest.approx(200.0 / 3.0, abs=0.5)


def test_a4_ties_prefer_earliest(flat_forecast, now):
    """With every window identical the earliest start wins (free optionality)."""
    d = decide(job(), flat_forecast, now, min_saving_pct=-1.0)
    assert d.start_at == now


def test_a4_reason_is_human_readable(dip_forecast, now):
    d = decide(job(), dip_forecast, now)
    assert "Cleanest window" in d.reason
    assert "g/kWh" in d.reason and "%" in d.reason


# ------------------------------------------------- time-weighted window average
def test_window_avg_weights_partial_slots(now):
    """A window straddling two slots is weighted by minutes, not slot count."""
    pts = [
        ForecastPoint(now, now + timedelta(minutes=30), 100.0),
        ForecastPoint(now + timedelta(minutes=30), now + timedelta(minutes=60), 200.0),
    ]
    # 15 min at 100 + 30 min at 200 = (1500+6000)/45 = 166.67
    avg = window_avg(pts, now + timedelta(minutes=15), now + timedelta(minutes=60))
    assert avg == pytest.approx(166.667, abs=0.01)


def test_window_avg_returns_none_on_gap(now):
    """An uncovered window yields None: we never guess at missing data."""
    pts = [ForecastPoint(now, now + timedelta(minutes=30), 100.0)]
    assert window_avg(pts, now, now + timedelta(minutes=90)) is None


def test_window_avg_handles_hole_in_the_middle(now):
    pts = [
        ForecastPoint(now, now + timedelta(minutes=30), 100.0),
        # 30-60 missing
        ForecastPoint(now + timedelta(minutes=60), now + timedelta(minutes=90), 100.0),
    ]
    assert window_avg(pts, now, now + timedelta(minutes=90)) is None


# ------------------------------------------------------------- forecast gaps (9)
def test_short_forecast_runs_now(now):
    """Too little forecast to cost the job at all => run now."""
    pts = [ForecastPoint(now, now + timedelta(minutes=30), 300.0)]
    d = decide(job(duration_minutes=120), pts, now)
    assert d.run_now is True


def test_only_fully_covered_candidates_considered(now):
    """A clean tail that the forecast cannot fully cover must not be chosen."""
    pts = [
        ForecastPoint(now + timedelta(minutes=30 * i),
                      now + timedelta(minutes=30 * (i + 1)),
                      300.0 if i < 4 else 50.0)
        for i in range(5)  # clean slot is the last one, 2h-2.5h out
    ]
    d = decide(job(duration_minutes=60), pts, now, min_saving_pct=1.0)
    # A 60-min job starting in the clean slot would need data past the horizon.
    assert d.start_at + timedelta(minutes=60) <= pts[-1].end


def test_empty_forecast_runs_now(now):
    d = decide(job(), [], now)
    assert d.run_now is True


# ----------------------------------------------------------------- pause/resume
def test_should_pause_on_spike_with_slack():
    assert should_pause(450.0, 300.0, timedelta(hours=2)) is True


def test_should_not_pause_below_spike_factor():
    """A 20% rise is noise, not a spike; the threshold is 30%."""
    assert should_pause(360.0, 300.0, timedelta(hours=2)) is False


def test_should_not_pause_without_slack():
    """Deadline pressure beats carbon: never pause with no slack left."""
    assert should_pause(900.0, 300.0, timedelta(0)) is False
    assert should_pause(900.0, 300.0, timedelta(minutes=-5)) is False


def test_should_resume_when_grid_recovers():
    assert should_resume(305.0, 300.0, timedelta(hours=2)) is True
    assert should_resume(450.0, 300.0, timedelta(hours=2)) is False


def test_should_resume_forced_when_out_of_slack():
    """Out of slack: resume regardless of how dirty the grid is."""
    assert should_resume(999.0, 300.0, timedelta(0)) is True


def test_pause_and_resume_are_not_both_true():
    """The two rules must never fire at once, or the trainer would thrash."""
    for current in (100.0, 290.0, 300.0, 315.0, 390.0, 400.0, 900.0):
        slack = timedelta(hours=1)
        assert not (should_pause(current, 300.0, slack)
                    and should_resume(current, 300.0, slack))
