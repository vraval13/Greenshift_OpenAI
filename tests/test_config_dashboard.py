"""Config parsing and dashboard API tests — acceptance criterion A9."""

from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import pytest

from greenshift.config import Config, load_config, parse_deadline
from greenshift.dashboard.app import create_app
from greenshift.models import Job, Urgency


# ---------------------------------------------------------------------- config
def test_parse_iso8601_deadline():
    d = parse_deadline("2026-12-06T08:00:00Z")
    assert d == datetime(2026, 12, 6, 8, 0, tzinfo=timezone.utc)


def test_parse_naive_iso_is_treated_as_utc():
    """Everything is UTC internally; a naive string must not become local time."""
    assert parse_deadline("2026-12-06T08:00:00").tzinfo == timezone.utc


def test_parse_relative_tomorrow():
    now = datetime(2026, 12, 5, 15, 30, tzinfo=timezone.utc)
    assert parse_deadline("tomorrow 08:00", now=now) == datetime(
        2026, 12, 6, 8, 0, tzinfo=timezone.utc)


def test_parse_relative_today_and_offsets():
    now = datetime(2026, 12, 5, 15, 30, tzinfo=timezone.utc)
    assert parse_deadline("today 23:00", now=now).hour == 23
    assert parse_deadline("+6h", now=now) == now + timedelta(hours=6)
    assert parse_deadline("90m", now=now) == now + timedelta(minutes=90)


def test_parse_deadline_none():
    assert parse_deadline(None) is None and parse_deadline("") is None


def test_parse_deadline_rejects_nonsense():
    with pytest.raises(ValueError):
        parse_deadline("whenever you feel like it")


def test_load_config_from_yaml(tmp_path, monkeypatch):
    path = tmp_path / ".greenshift.yml"
    path.write_text("""
source: sim
region: 13
min_saving_pct: 20
pue: 1.3
jobs:
  - name: pr-checks
    urgency: urgent
    duration_minutes: 6
    avg_power_watts: 25
    target: {type: github, repo: o/r, workflow: pr-checks.yml, ref: main}
  - name: model-training
    urgency: deadline
    deadline: "tomorrow 08:00"
    duration_minutes: 120
    avg_power_watts: 300
    pausable: true
    target: {type: local, command: "greenshift train"}
""")
    cfg = load_config(path)
    assert cfg.source == "sim" and cfg.region == "13"
    assert cfg.min_saving_pct == 20.0 and cfg.pue == 1.3
    assert cfg.job_names == ["pr-checks", "model-training"]

    urgent = cfg.job("pr-checks")
    assert urgent.urgency == Urgency.URGENT and urgent.duration_minutes == 6

    training = cfg.job("model-training")
    assert training.pausable is True
    assert training.deadline is not None and training.deadline.tzinfo is not None


def test_env_overrides_the_configured_source(tmp_path, monkeypatch):
    """One env var must be able to force a demo offline."""
    path = tmp_path / ".greenshift.yml"
    path.write_text("source: uk\njobs: []\n")
    monkeypatch.setenv("CARBON_SOURCE", "sim")
    assert load_config(path).source == "sim"


def test_missing_config_file_yields_defaults(tmp_path):
    cfg = load_config(tmp_path / "nope.yml")
    assert cfg.source == "uk" and cfg.jobs == []


def test_unknown_job_name_lists_the_known_ones():
    cfg = Config(jobs=[Job(name="a", urgency=Urgency.FLEXIBLE, duration_minutes=1,
                           avg_power_watts=1.0)])
    with pytest.raises(KeyError, match="a"):
        cfg.job("missing")


def test_shipped_config_file_is_valid():
    """The committed .greenshift.yml must actually load."""
    from pathlib import Path

    repo_config = Path(__file__).resolve().parents[1] / ".greenshift.yml"
    cfg = load_config(repo_config)
    assert {"pr-checks", "nightly-tests", "model-training"} <= set(cfg.job_names)
    assert cfg.job("pr-checks").urgency == Urgency.URGENT
    assert cfg.job("model-training").pausable is True


# ------------------------------------------------------------------------- A9
@pytest.fixture
def client():
    cfg = Config(source="sim", region=None, min_saving_pct=15.0, jobs=[
        Job(name="pr-checks", urgency=Urgency.URGENT, duration_minutes=6,
            avg_power_watts=25.0,
            target={"type": "github", "repo": "o/r", "workflow": "pr-checks.yml"}),
        Job(name="nightly-tests", urgency=Urgency.FLEXIBLE, duration_minutes=40,
            avg_power_watts=25.0, max_delay_hours=12,
            target={"type": "github", "repo": "o/r", "workflow": "nightly-tests.yml"}),
    ])
    app = create_app(cfg)
    app.config.update(TESTING=True)
    return app.test_client()


def test_index_page_renders(client):
    r = client.get("/")
    assert r.status_code == 200
    body = r.data.decode()
    assert "GreenShift" in body
    # The honesty elements must be on the page, not just in the API.
    assert "±30%" in body
    assert "Urgent jobs delayed" in body
    assert "chart.js" in body.lower()


def test_static_js_is_served(client):
    r = client.get("/static/app.js")
    assert r.status_code == 200 and b"Chart" in r.data


def test_api_forecast_shape(client):
    r = client.get("/api/forecast")
    assert r.status_code == 200
    d = r.get_json()
    assert d["source"] == "sim"
    assert d["signal_type"] in ("average", "marginal")
    assert len(d["points"]) == 96
    assert d["current"]["g_per_kwh"] > 0
    assert d["best_window"]["start"] and d["best_window"]["end"]


def test_api_jobs_lists_config_jobs(client):
    d = client.get("/api/jobs").get_json()
    assert [j["name"] for j in d["jobs"]] == ["pr-checks", "nightly-tests"]
    assert all(j["decision"] is None for j in d["jobs"])  # nothing decided yet
    assert d["min_saving_pct"] == 15.0


def test_api_decide_urgent_runs_now(client):
    d = client.post("/api/decide/pr-checks").get_json()
    assert d["run_now"] is True and d["saving_pct"] == 0.0
    assert "Urgent" in d["reason"]
    assert d["signal_type"] == "average"


def test_api_decide_then_jobs_shows_the_decision(client):
    client.post("/api/decide/nightly-tests")
    jobs = client.get("/api/jobs").get_json()["jobs"]
    nightly = next(j for j in jobs if j["name"] == "nightly-tests")
    assert nightly["decision"] is not None
    assert nightly["decision"]["reason"]


def test_api_decide_unknown_job_is_404(client):
    assert client.post("/api/decide/nope").status_code == 404


def test_api_spike_injects_and_is_honest_about_scope(client):
    before = client.get("/api/forecast").get_json()["current"]["g_per_kwh"]
    r = client.post("/api/spike", json={"minutes": 2, "g_per_kwh": 900})
    assert r.status_code == 200
    d = r.get_json()
    assert d["spike"]["g_per_kwh"] == 900.0
    assert "simulated" in d["note"].lower()
    assert d["applies_to_active_source"] is True
    after = client.get("/api/forecast").get_json()["current"]["g_per_kwh"]
    assert after == 900.0 and after > before


def test_api_ledger_includes_totals_and_a_range(client):
    d = client.get("/api/ledger").get_json()
    assert d["totals"]["urgent_delay_minutes"] == 0.0
    assert "g_saved_low" in d["totals"] and "g_saved_high" in d["totals"]
    assert isinstance(d["events"], list) and isinstance(d["runs"], list)


def test_api_trainer_idle_before_any_run(client):
    assert client.get("/api/trainer").get_json()["status"] == "idle"


def test_badge_is_valid_svg(client):
    r = client.get("/badge.svg")
    assert r.status_code == 200
    assert r.headers["Content-Type"].startswith("image/svg+xml")
    body = r.data.decode()
    assert body.startswith("<svg") and "CO₂ saved" in body
    assert "planned" in body and "verified" in body


def test_decide_logs_an_event_for_the_event_log(client):
    client.post("/api/decide/pr-checks")
    client.post("/api/decide/nightly-tests")
    events = client.get("/api/ledger").get_json()["events"]
    logged = {e["job_name"] for e in events if e["kind"] in ("run_now", "scheduled")}
    assert logged == {"pr-checks", "nightly-tests"}


def test_decide_updates_planned_savings_straight_away(client):
    before = client.get("/api/ledger").get_json()["planned"]
    assert before["jobs"] == 0 and before["g_saved"] == 0

    client.post("/api/decide/pr-checks")
    d = client.post("/api/decide/nightly-tests").get_json()
    p = client.get("/api/ledger").get_json()["planned"]
    assert p["jobs"] == 2 and p["run_now"] == (2 if d["run_now"] else 1)
    assert p["g_planned"] <= p["g_baseline"]
    assert p["g_saved_low"] <= p["g_saved"] <= p["g_saved_high"]
    # Planned is a forecast: it must not leak into the verified totals.
    assert client.get("/api/ledger").get_json()["totals"]["runs"] == 0


def test_deciding_twice_does_not_double_count(client):
    client.post("/api/decide/nightly-tests")
    once = client.get("/api/ledger").get_json()["planned"]
    client.post("/api/decide/nightly-tests")
    twice = client.get("/api/ledger").get_json()["planned"]
    assert twice["jobs"] == once["jobs"] == 1
    assert twice["g_baseline"] == pytest.approx(once["g_baseline"], rel=0.05)


def test_forecast_survives_a_broken_live_source(monkeypatch):
    """A9/A6: the dashboard renders even when the live source throws."""
    import greenshift.dashboard.app as dash

    class Broken:
        name = "uk"

        def forecast(self, hours=48, region=None):
            raise RuntimeError("no network")

        def current(self, region=None):
            raise RuntimeError("no network")

    monkeypatch.setattr(dash, "get_source", lambda *a, **k: Broken())
    app = create_app(Config(source="uk", jobs=[]))
    app.config.update(TESTING=True)
    r = app.test_client().get("/api/forecast")
    assert r.status_code == 200
    assert r.get_json()["source"] == "sim"


def test_undecide_one_job(client):
    client.post("/api/decide/pr-checks")
    client.post("/api/decide/nightly-tests")
    assert client.post("/api/undecide/nightly-tests").get_json()["undone"] == 1
    jobs = {j["name"]: j for j in client.get("/api/jobs").get_json()["jobs"]}
    assert jobs["nightly-tests"]["decision"] is None
    assert jobs["pr-checks"]["decision"] is not None
    d = client.get("/api/ledger").get_json()
    assert d["planned"]["jobs"] == 1
    assert any(e["kind"] == "undecided" for e in d["events"])


def test_undecide_all_clears_plans_and_stops_dispatch(client):
    from greenshift import ledger
    client.post("/api/decide/pr-checks")
    client.post("/api/decide/nightly-tests")
    assert client.post("/api/undecide").get_json()["undone"] == 2
    assert all(j["decision"] is None for j in client.get("/api/jobs").get_json()["jobs"])
    assert client.get("/api/ledger").get_json()["planned"]["jobs"] == 0
    far_future = datetime.now(timezone.utc) + timedelta(days=3)
    assert ledger.due_decisions(now=far_future) == []  # runner will not start them


def test_undecide_unknown_job_is_404(client):
    assert client.post("/api/undecide/nope").status_code == 404
