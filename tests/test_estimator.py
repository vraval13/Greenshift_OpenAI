"""Estimator and ledger tests — acceptance criterion A10."""

from __future__ import annotations

import pytest

from greenshift import ledger
from greenshift.estimator import (DEFAULT_PUE, embodied_g, energy_kwh, estimate_run,
                                  format_with_range, operational_g, sci,
                                  with_uncertainty)
from greenshift.models import Decision, SignalType, Urgency, utcnow


# ------------------------------------------------------------------- estimator
def test_energy_kwh_known_value():
    """100 W for 1 hour at PUE 1.0 = exactly 0.1 kWh."""
    assert energy_kwh(3600.0, 100.0, pue=1.0) == pytest.approx(0.1)


def test_energy_includes_pue_overhead():
    """PUE is a multiplier: cooling and distribution are real energy."""
    assert energy_kwh(3600.0, 100.0, pue=1.2) == pytest.approx(0.12)


def test_energy_scales_linearly():
    assert energy_kwh(7200.0, 25.0, 1.0) == pytest.approx(2 * energy_kwh(3600.0, 25.0, 1.0))


def test_energy_zero_duration():
    assert energy_kwh(0.0, 300.0) == 0.0


def test_energy_rejects_negatives():
    with pytest.raises(ValueError):
        energy_kwh(-1.0, 25.0)
    with pytest.raises(ValueError):
        energy_kwh(60.0, -25.0)


def test_operational_g():
    assert operational_g(0.5, 300.0) == pytest.approx(150.0)


def test_embodied_is_amortised_over_lifetime():
    """A 4-year server's whole embodied cost lands only after 4 years of use."""
    four_years_s = 4.0 * 365.0 * 24.0 * 3600.0
    full = embodied_g(four_years_s, embodied_kg_total=1200.0, lifetime_years=4.0)
    assert full == pytest.approx(1200.0 * 1000.0, rel=1e-6)


def test_embodied_for_a_short_run_is_bounded():
    """A 40-min run gets ~23 g at share=1.0 (a whole dedicated 1200 kg server).

    That exceeds the operational estimate for a 25 W runner, which is the
    honest result: on short CI jobs, hardware manufacturing dominates. Set
    `share` below 1.0 for a shared/virtualised runner.
    """
    g = embodied_g(2400.0)
    assert g == pytest.approx(22.83, abs=0.1)
    assert embodied_g(2400.0, share=0.05) < 2.0


def test_embodied_share_splits_hardware():
    full = embodied_g(3600.0, share=1.0)
    half = embodied_g(3600.0, share=0.5)
    assert half == pytest.approx(full / 2.0)


def test_embodied_zero_lifetime_is_zero_not_a_crash():
    assert embodied_g(3600.0, lifetime_years=0.0) == 0.0


def test_sci_formula():
    """SCI = (E x I + M) / R."""
    assert sci(operational=100.0, embodied=20.0, functional_units=1) == pytest.approx(120.0)
    assert sci(100.0, 20.0, functional_units=4) == pytest.approx(30.0)


def test_sci_rejects_zero_units():
    with pytest.raises(ValueError):
        sci(1.0, 1.0, functional_units=0)


def test_uncertainty_band_is_plus_minus_30_pct():
    low, high = with_uncertainty(100.0)
    assert (low, high) == pytest.approx((70.0, 130.0))


def test_format_with_range_matches_ui_wording():
    assert format_with_range(12.0) == "~12 g (8-16 g)"


def test_estimate_run_is_internally_consistent():
    est = estimate_run(2400.0, 25.0, 300.0, pue=DEFAULT_PUE)
    assert est["g_co2"] == pytest.approx(est["operational_g"] + est["embodied_g"])
    assert est["g_co2_low"] < est["g_co2"] < est["g_co2_high"]
    assert est["energy_kwh"] > 0


def test_estimate_run_can_exclude_embodied():
    est = estimate_run(2400.0, 25.0, 300.0, include_embodied=False)
    assert est["embodied_g"] == 0.0


# ---------------------------------------------------------------------- ledger
def decision(job="nightly-tests", run_now=False, g_now=100.0, g_best=60.0):
    return Decision(job_name=job, run_now=run_now, start_at=utcnow(),
                    expected_g_now=g_now, expected_g_best=g_best,
                    saving_pct=40.0, reason="test", signal_type=SignalType.AVERAGE,
                    window_avg_g=200.0)


def test_record_and_read_decision():
    did = ledger.record_decision(decision(), urgency=Urgency.FLEXIBLE)
    assert did > 0
    latest = ledger.latest_decisions()
    assert latest["nightly-tests"]["reason"] == "test"


def test_latest_decisions_returns_only_the_newest_per_job():
    ledger.record_decision(decision(g_best=90.0))
    ledger.record_decision(decision(g_best=10.0))
    assert ledger.latest_decisions()["nightly-tests"]["expected_g_best"] == 10.0


def test_run_lifecycle_and_totals():
    rid = ledger.start_run("nightly-tests", urgency=Urgency.FLEXIBLE,
                           baseline_g_co2=100.0, delay_minutes=120.0)
    ledger.finish_run(rid, energy_kwh=0.02, g_co2=60.0, g_co2_low=42.0, g_co2_high=78.0)
    t = ledger.totals()
    assert t["runs"] == 1
    assert t["g_baseline"] == 100.0 and t["g_actual"] == 60.0
    assert t["g_saved"] == 40.0
    assert t["pct_saved"] == pytest.approx(40.0)


def test_a10_urgent_delay_is_always_zero():
    """A10: the headline proof — urgent work is never delayed."""
    rid = ledger.start_run("pr-checks", urgency=Urgency.URGENT, baseline_g_co2=10.0)
    ledger.finish_run(rid, 0.001, 10.0, 7.0, 13.0)
    rid2 = ledger.start_run("nightly-tests", urgency=Urgency.FLEXIBLE,
                            baseline_g_co2=100.0, delay_minutes=240.0)
    ledger.finish_run(rid2, 0.02, 60.0, 42.0, 78.0)
    assert ledger.totals()["urgent_delay_minutes"] == 0.0


def test_delaying_an_urgent_job_trips_an_assertion():
    """The invariant is enforced in code, not merely hoped for."""
    with pytest.raises(AssertionError):
        ledger.start_run("pr-checks", urgency=Urgency.URGENT, delay_minutes=5.0)


def test_totals_on_empty_ledger():
    t = ledger.totals()
    assert t == {"runs": 0, "energy_kwh": 0.0, "g_actual": 0.0, "g_baseline": 0.0,
                 "g_saved": 0.0, "pct_saved": 0.0, "urgent_delay_minutes": 0.0,
                 "scheduled_pending": 0}


def test_savings_never_go_negative():
    """A run dirtier than its baseline reports 0 saved, not a negative saving."""
    rid = ledger.start_run("j", urgency=Urgency.FLEXIBLE, baseline_g_co2=50.0)
    ledger.finish_run(rid, 0.02, 80.0, 56.0, 104.0)
    assert ledger.totals()["g_saved"] == 0.0


def test_events_roundtrip():
    ledger.log_event("paused", "model-training", "epoch=7")
    ledger.log_event("resumed", "model-training", "epoch=7")
    events = ledger.recent_events()
    assert [e["kind"] for e in events] == ["resumed", "paused"]  # newest first


def test_due_decisions_only_returns_arrived_ones():
    from datetime import timedelta

    soon = decision()
    soon.start_at = utcnow() - timedelta(minutes=1)
    ledger.record_decision(soon)

    later = decision(job="other")
    later.start_at = utcnow() + timedelta(hours=3)
    ledger.record_decision(later)

    due = ledger.due_decisions()
    assert [d["job_name"] for d in due] == ["nightly-tests"]


def test_marking_a_decision_removes_it_from_due():
    from datetime import timedelta

    d = decision()
    d.start_at = utcnow() - timedelta(minutes=1)
    did = ledger.record_decision(d)
    ledger.mark_decision(did, "dispatched")
    assert ledger.due_decisions() == []


def test_run_now_decisions_are_never_due_for_dispatch():
    """A 'run now' decision was already acted on; the loop must not re-fire it."""
    ledger.record_decision(decision(run_now=True))
    assert ledger.due_decisions() == []
