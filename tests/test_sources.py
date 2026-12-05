"""Carbon source tests — acceptance criteria A5, A6.  No network."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from greenshift.carbon import build_source, get_source
from greenshift.carbon.electricitymaps import (NAIVE_FORECAST_REASON,
                                               ElectricityMapsSource)
from greenshift.carbon.simulated import (SimulatedSource, base_curve, clear_spikes,
                                         inject_spike)
from greenshift.carbon.uk import UKCarbonIntensitySource
from greenshift.carbon.watttime import (LBS_PER_MWH_TO_G_PER_KWH, WattTimeSource)
from greenshift.models import SignalType


def fake_session(payloads):
    """A requests.Session stand-in that returns queued JSON payloads in order."""
    session = MagicMock()
    responses = []
    for p in payloads:
        r = MagicMock()
        r.status_code = 200
        r.json.return_value = p
        r.raise_for_status.return_value = None
        responses.append(r)
    session.get.side_effect = responses
    session.request.side_effect = responses
    return session


# ---------------------------------------------------------------------- UK API
def test_uk_parses_national_forecast(load_fixture):
    src = UKCarbonIntensitySource(session=fake_session([load_fixture("uk_fw48h.json")]))
    points = src.forecast(hours=48)
    assert len(points) > 90
    assert all(p.start.tzinfo is not None for p in points), "datetimes must be tz-aware"
    assert points == sorted(points, key=lambda p: p.start)
    assert all(p.end - p.start == timedelta(minutes=30) for p in points)
    assert src.signal_type == SignalType.AVERAGE


def test_uk_parses_regional_forecast(load_fixture):
    """Regional responses nest the rows one level deeper than national ones."""
    src = UKCarbonIntensitySource(region="13",
                                  session=fake_session([load_fixture("uk_regional_fw48h.json")]))
    points = src.forecast(hours=48)
    assert len(points) > 90
    assert all(p.g_per_kwh > 0 for p in points)


def test_uk_history_prefers_actuals(load_fixture):
    src = UKCarbonIntensitySource(session=fake_session([load_fixture("uk_history.json")]))
    points = src.history(hours=168)
    assert len(points) > 300
    assert all(p.is_forecast is False for p in points), "history must be marked actual"


def test_uk_caches_within_ttl(load_fixture):
    """One HTTP call for two identical requests: free tiers have rate limits."""
    session = fake_session([load_fixture("uk_fw48h.json")])
    src = UKCarbonIntensitySource(session=session)
    src.forecast(hours=48)
    src.forecast(hours=48)
    assert session.get.call_count == 1


def test_uk_retries_then_raises():
    session = MagicMock()
    session.get.side_effect = RuntimeError("connection reset")
    src = UKCarbonIntensitySource(session=session)
    with pytest.raises(RuntimeError):
        src.forecast()
    assert session.get.call_count == 3  # initial + 2 retries


def test_uk_skips_slots_with_no_data():
    payload = {"data": [
        {"from": "2026-12-05T12:00Z", "to": "2026-12-05T12:30Z",
         "intensity": {"forecast": None, "actual": None}},
        {"from": "2026-12-05T12:30Z", "to": "2026-12-05T13:00Z",
         "intensity": {"forecast": 210, "actual": None}},
    ]}
    src = UKCarbonIntensitySource(session=fake_session([payload]))
    points = src._points(payload["data"])
    assert len(points) == 1 and points[0].g_per_kwh == 210


# ----------------------------------------------------------------------- A5
def test_a5_watttime_converts_lbs_per_mwh_to_g_per_kwh(load_fixture):
    """A5: WattTime reports lbs/MWh; we store g/kWh (x0.4536)."""
    fixture = load_fixture("watttime_forecast.json")
    src = WattTimeSource(session=fake_session([fixture]), user="u", password="p")
    src._token = "tok"  # skip login
    points = src.forecast(hours=48)
    assert points, "expected bucketed points"

    # First 30-min bucket covers the first six 5-minute raw points.
    raw = [row["value"] for row in fixture["data"][:6]]
    expected = (sum(raw) / len(raw)) * LBS_PER_MWH_TO_G_PER_KWH
    assert points[0].g_per_kwh == pytest.approx(expected, rel=1e-6)
    assert src.signal_type == SignalType.MARGINAL


def test_a5_conversion_constant_is_correct():
    """1 lb = 453.59 g over 1000 kWh => ~0.4536 g/kWh per lb/MWh."""
    assert LBS_PER_MWH_TO_G_PER_KWH == pytest.approx(453.592 / 1000.0, abs=1e-4)
    assert WattTimeSource._to_g_per_kwh(1000.0, "lbs_co2_per_mwh") == pytest.approx(453.6)


def test_watttime_passes_through_metric_units():
    """If WattTime ever reports grams, don't convert twice."""
    assert WattTimeSource._to_g_per_kwh(500.0, "g_co2_per_kwh") == 500.0


def test_watttime_buckets_5min_points_into_30min(load_fixture):
    fixture = load_fixture("watttime_forecast.json")
    src = WattTimeSource(session=fake_session([fixture]), user="u", password="p")
    src._token = "tok"
    points = src.forecast(hours=48)
    assert all(p.end - p.start == timedelta(minutes=30) for p in points)
    # 288 five-minute points => 48 half-hour buckets
    assert len(points) == 48


def test_watttime_refreshes_token_on_401():
    session = MagicMock()
    unauth = MagicMock(status_code=401)
    ok = MagicMock(status_code=200)
    ok.json.return_value = {"data": [], "meta": {"units": "lbs_co2_per_mwh"}}
    ok.raise_for_status.return_value = None
    login = MagicMock(status_code=200)
    login.json.return_value = {"token": "fresh"}
    login.raise_for_status.return_value = None
    session.get.side_effect = [login, unauth, login, ok]

    src = WattTimeSource(session=session, user="u", password="p")
    src.forecast()
    assert src._token == "fresh"


# -------------------------------------------------------------- Electricity Maps
def test_em_naive_forecast_is_built_from_history(load_fixture):
    """Free tier has no forecast endpoint, so we reuse yesterday's same hour."""
    src = ElectricityMapsSource(region="DE",
                                session=fake_session([load_fixture("em_history.json")]),
                                token="t")
    points = src.forecast(hours=12)
    assert len(points) == 24  # 12h of 30-min slots
    assert all(p.is_forecast for p in points), "naive values must be labelled forecast"

    # Every value is either a real observed history value or, for an hour the
    # history window did not cover, the documented mean fallback.
    observed = {float(h["carbonIntensity"])
                for h in load_fixture("em_history.json")["history"]}
    mean = sum(observed) / len(observed)
    for p in points:
        assert p.g_per_kwh in observed or p.g_per_kwh == pytest.approx(mean, rel=0.25)
    assert "naive" in NAIVE_FORECAST_REASON


def test_em_naive_forecast_repeats_the_same_hour(load_fixture):
    """Two slots in the same hour get the same value — that is what makes it naive."""
    src = ElectricityMapsSource(region="DE",
                                session=fake_session([load_fixture("em_history.json")]),
                                token="t")
    points = src.forecast(hours=6)
    by_hour = {}
    for p in points:
        by_hour.setdefault(p.start.hour, set()).add(p.g_per_kwh)
    assert all(len(v) == 1 for v in by_hour.values())


def test_em_latest(load_fixture):
    src = ElectricityMapsSource(region="DE",
                                session=fake_session([load_fixture("em_latest.json")]),
                                token="t")
    current = src.current()
    assert current.g_per_kwh == 412.0
    assert current.is_forecast is False


# ------------------------------------------------------------------ simulated
def test_sim_curve_is_cleanest_overnight():
    """The sim curve must behave like a real grid or the demo teaches the wrong thing."""
    day = datetime(2026, 12, 5, tzinfo=timezone.utc)
    night = base_curve(day.replace(hour=3))
    evening = base_curve(day.replace(hour=19))
    assert night < evening


def test_sim_is_deterministic():
    ts = datetime(2026, 12, 5, 3, 0, tzinfo=timezone.utc)
    assert base_curve(ts) == base_curve(ts)


def test_sim_forecast_shape():
    src = SimulatedSource()
    points = src.forecast(hours=48)
    assert len(points) == 96
    assert all(p.end - p.start == timedelta(minutes=30) for p in points)
    assert all(p.start.tzinfo is not None for p in points)


def test_sim_spike_raises_current_intensity():
    src = SimulatedSource()
    clear_spikes()
    before = src.current().g_per_kwh
    inject_spike(minutes=5, g_per_kwh=900.0)
    after = src.current().g_per_kwh
    assert after == 900.0 and after > before


def test_sim_spike_expires():
    src = SimulatedSource()
    clear_spikes()
    inject_spike(start=datetime.now(timezone.utc) - timedelta(minutes=10),
                 minutes=1, g_per_kwh=900.0)
    assert src.current().g_per_kwh != 900.0


def test_sim_history_is_marked_actual():
    points = SimulatedSource().history(hours=24)
    assert points and all(p.is_forecast is False for p in points)


# ------------------------------------------------------------------------ A6
def test_a6_falls_back_to_sim_when_live_source_fails(monkeypatch, caplog):
    """A6: a dead live source degrades to sim, with a warning, never a crash."""
    import greenshift.carbon as carbon

    class Broken:
        name = "uk"
        signal_type = SignalType.AVERAGE

        def forecast(self, hours=48, region=None):
            raise RuntimeError("network unreachable")

    monkeypatch.setattr(carbon, "build_source", lambda name, region=None: Broken())
    with caplog.at_level("WARNING"):
        source = get_source("uk")
    assert isinstance(source, SimulatedSource)
    assert "falling back to sim" in caplog.text


def test_a6_falls_back_on_empty_forecast(monkeypatch):
    """An empty forecast is a failure too: we cannot schedule on nothing."""
    import greenshift.carbon as carbon

    class Empty:
        name = "uk"
        signal_type = SignalType.AVERAGE

        def forecast(self, hours=48, region=None):
            return []

    monkeypatch.setattr(carbon, "build_source", lambda name, region=None: Empty())
    assert isinstance(get_source("uk"), SimulatedSource)


def test_a6_unknown_source_name_falls_back():
    assert isinstance(get_source("not-a-real-source"), SimulatedSource)


def test_build_source_rejects_unknown_name():
    """build_source is the strict variant, used where a typo should surface."""
    with pytest.raises(ValueError):
        build_source("nope")


def test_build_source_returns_each_adapter():
    assert build_source("sim").name == "sim"
    assert build_source("uk").name == "uk"
    assert build_source("watttime").name == "watttime"
    assert build_source("electricitymaps").name == "electricitymaps"


def test_get_source_reads_env(monkeypatch):
    monkeypatch.setenv("CARBON_SOURCE", "sim")
    assert isinstance(get_source(), SimulatedSource)
