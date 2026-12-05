"""GitHub client, dispatcher and runner-loop tests.  All HTTP is mocked."""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from greenshift import ledger
from greenshift.config import Config
from greenshift.estimator import estimate_run
from greenshift.github.client import GitHubClient, GitHubError
from greenshift.github.dispatcher import dispatch, schedule
from greenshift.models import Decision, ForecastPoint, Job, SignalType, Urgency
from greenshift.runner import run_due
from greenshift.scheduler import decide


def response(status=204, payload=None, text=""):
    r = MagicMock()
    r.status_code = status
    r.json.return_value = payload or {}
    r.text = text
    return r


def github_job(name="nightly-tests", urgency=Urgency.FLEXIBLE, target_type="github"):
    target = ({"type": "github", "repo": "o/r", "workflow": f"{name}.yml", "ref": "main"}
              if target_type == "github" else {"type": "local", "command": "echo hi"})
    return Job(name=name, urgency=urgency, duration_minutes=40,
               avg_power_watts=25.0, target=target)


def decision(job="nightly-tests", run_now=False, start_at=None, g_now=100.0):
    return Decision(job_name=job, run_now=run_now,
                    start_at=start_at or datetime.now(timezone.utc),
                    expected_g_now=g_now, expected_g_best=60.0, saving_pct=40.0,
                    reason="Cleanest window 02:00-02:40 UTC: -40% CO2.",
                    signal_type=SignalType.AVERAGE, window_avg_g=150.0)


# ---------------------------------------------------------------- the REST client
def test_dispatch_workflow_posts_ref_and_inputs():
    session = MagicMock()
    session.request.return_value = response(204)
    client = GitHubClient(token="t", session=session)

    assert client.dispatch_workflow("o/r", "nightly-tests.yml", "main",
                                    {"greenshift_decision": "because clean"}) is True
    _, kwargs = session.request.call_args
    assert kwargs["json"] == {"ref": "main",
                              "inputs": {"greenshift_decision": "because clean"}}
    assert kwargs["headers"]["X-GitHub-Api-Version"] == "2022-11-28"
    assert kwargs["headers"]["Authorization"] == "Bearer t"


def test_client_requires_a_token():
    client = GitHubClient(token="", session=MagicMock())
    with pytest.raises(GitHubError, match="GITHUB_TOKEN"):
        client.dispatch_workflow("o/r", "w.yml")


def test_client_never_leaks_the_token_in_an_error():
    """An error message goes into logs and PRs; it must not carry the secret."""
    session = MagicMock()
    session.request.return_value = response(404, text="Not Found")
    client = GitHubClient(token="super-secret-token", session=session)
    with pytest.raises(GitHubError) as exc:
        client.dispatch_workflow("o/r", "missing.yml")
    assert "super-secret-token" not in str(exc.value)
    assert "404" in str(exc.value)


def test_get_file_decodes_base64():
    session = MagicMock()
    session.request.return_value = response(200, {
        "content": base64.b64encode(b"name: x\n").decode(),
        "sha": "abc123", "path": "w.yml",
    })
    client = GitHubClient(token="t", session=session)
    out = client.get_file("o/r", "w.yml")
    assert out == {"content": "name: x\n", "sha": "abc123", "path": "w.yml"}


def test_update_file_encodes_base64():
    session = MagicMock()
    session.request.return_value = response(200, {"commit": {}})
    client = GitHubClient(token="t", session=session)
    client.update_file("o/r", "w.yml", "name: y\n", "abc", "br", "msg")
    _, kwargs = session.request.call_args
    assert base64.b64decode(kwargs["json"]["content"]) == b"name: y\n"
    assert kwargs["json"]["branch"] == "br"


def test_create_branch_uses_the_base_sha():
    session = MagicMock()
    session.request.side_effect = [
        response(200, {"object": {"sha": "basesha"}}),
        response(201, {"ref": "refs/heads/new"}),
    ]
    client = GitHubClient(token="t", session=session)
    client.create_branch("o/r", "new", "main")
    _, kwargs = session.request.call_args
    assert kwargs["json"] == {"ref": "refs/heads/new", "sha": "basesha"}


# ------------------------------------------------------------------- dispatcher
def test_schedule_persists_a_decision():
    job = github_job()
    did = schedule(job, decision(start_at=datetime.now(timezone.utc) + timedelta(hours=3)))
    assert did > 0
    assert ledger.latest_decisions()["nightly-tests"]["status"] == "scheduled"


def test_dispatch_starts_the_workflow_and_records_the_run():
    client = MagicMock()
    client.dispatch_workflow.return_value = True
    job = github_job()
    dec = decision()
    did = schedule(job, dec)

    run_id = dispatch(job, dec, client=client, decision_id=did)
    assert run_id is not None

    kwargs = client.dispatch_workflow.call_args.kwargs
    assert kwargs["repo"] == "o/r" and kwargs["workflow_file"] == "nightly-tests.yml"
    # The run log must explain *why* GreenShift started it then.
    assert "Cleanest window" in kwargs["inputs"]["greenshift_decision"]

    t = ledger.totals()
    assert t["runs"] == 1
    # Baseline is costed like the run itself (PUE + embodied), at the
    # intensity implied by the scheduler's 100 g for 40 min at 25 W.
    expected = estimate_run(40 * 60.0, 25.0, 100.0 / (25 / 1000 * 40 / 60))["g_co2"]
    assert t["g_baseline"] == pytest.approx(expected, abs=0.01)
    assert ledger.latest_decisions()["nightly-tests"]["status"] == "dispatched"


def test_shifted_run_shows_a_saving_in_the_ledger():
    """A run moved from 368 to 132 g/kWh must show up as a saving, not a loss.

    Regression: the baseline used to omit PUE and embodied carbon while the
    actual run included both, so every dispatched job reported 0% saved.
    """
    job = github_job()
    now = datetime(2026, 12, 5, 18, 0, tzinfo=timezone.utc)
    forecast = [ForecastPoint(now + timedelta(minutes=30 * i),
                              now + timedelta(minutes=30 * (i + 1)),
                              368.0 if i < 10 else 132.0) for i in range(48)]
    dec = decide(job, forecast, now)
    assert not dec.run_now

    dispatch(job, dec, client=MagicMock(), now=dec.start_at)
    t = ledger.totals()
    assert t["g_actual"] < t["g_baseline"]
    assert t["g_saved"] > 0 and t["pct_saved"] > 0


def test_dispatch_failure_is_recorded_not_raised():
    """A GitHub outage must not take down the runner loop."""
    client = MagicMock()
    client.dispatch_workflow.side_effect = GitHubError("502 Bad Gateway")
    job = github_job()
    dec = decision()
    did = schedule(job, dec)

    assert dispatch(job, dec, client=client, decision_id=did) is None
    assert ledger.latest_decisions()["nightly-tests"]["status"] == "failed"
    assert "dispatch_failed" in [e["kind"] for e in ledger.recent_events()]


def test_dispatch_skips_non_github_targets():
    client = MagicMock()
    assert dispatch(github_job(target_type="local"), decision(), client=client) is None
    client.dispatch_workflow.assert_not_called()


def test_dispatch_records_zero_delay_for_urgent_jobs():
    """The A10 invariant holds through the dispatch path too."""
    client = MagicMock()
    job = github_job(name="pr-checks", urgency=Urgency.URGENT)
    dec = decision(job="pr-checks", run_now=True,
                   start_at=datetime.now(timezone.utc) - timedelta(minutes=30))
    dispatch(job, dec, client=client)
    assert ledger.totals()["urgent_delay_minutes"] == 0.0


# ----------------------------------------------------------------- runner loop
def config_with(*jobs):
    return Config(source="sim", jobs=list(jobs))


def test_run_due_dispatches_only_arrived_jobs():
    job = github_job()
    due = decision(start_at=datetime.now(timezone.utc) - timedelta(minutes=1))
    schedule(job, due)

    later = github_job(name="other")
    schedule(later, decision(job="other",
                             start_at=datetime.now(timezone.utc) + timedelta(hours=5)))

    client = MagicMock()
    client.dispatch_workflow.return_value = True
    assert run_due(config_with(job, later), client=client) == ["nightly-tests"]
    assert client.dispatch_workflow.call_count == 1


def test_run_due_is_idempotent():
    """Two passes must not fire the same workflow twice."""
    job = github_job()
    schedule(job, decision(start_at=datetime.now(timezone.utc) - timedelta(minutes=1)))
    client = MagicMock()
    client.dispatch_workflow.return_value = True

    assert run_due(config_with(job), client=client) == ["nightly-tests"]
    assert run_due(config_with(job), client=client) == []
    assert client.dispatch_workflow.call_count == 1


def test_run_due_handles_a_decision_for_an_unknown_job():
    """Config changed under us: mark it orphaned, don't crash the loop."""
    schedule(github_job(name="ghost"),
             decision(job="ghost", start_at=datetime.now(timezone.utc) - timedelta(minutes=1)))
    client = MagicMock()
    assert run_due(config_with(), client=client) == []
    client.dispatch_workflow.assert_not_called()
    assert ledger.latest_decisions()["ghost"]["status"] == "orphaned"


def test_run_due_marks_local_targets_without_dispatching():
    job = github_job(name="model-training", target_type="local")
    schedule(job, decision(job="model-training",
                           start_at=datetime.now(timezone.utc) - timedelta(minutes=1)))
    client = MagicMock()
    assert run_due(config_with(job), client=client) == []
    client.dispatch_workflow.assert_not_called()
    assert ledger.latest_decisions()["model-training"]["status"] == "due_local"


def test_run_due_on_an_empty_ledger():
    assert run_due(config_with(), client=MagicMock()) == []


def test_planned_totals_use_the_latest_pending_decision_per_job():
    job = github_job()
    schedule(job, decision(g_now=100.0))                 # superseded
    did = schedule(job, decision(g_now=200.0))           # latest: 200 -> 60
    urgent = decision("pr-checks", run_now=True, g_now=10.0)
    urgent.expected_g_best = 10.0                        # run now: no saving
    schedule(github_job("pr-checks", Urgency.URGENT), urgent)
    p = ledger.planned_totals(pue=1.0)
    assert p["jobs"] == 2 and p["shifted"] == 1 and p["run_now"] == 1
    assert p["g_baseline"] == 210.0 and p["g_saved"] == 140.0

    # Once dispatched it is a run (verified), no longer a plan.
    ledger.mark_decision(did, "dispatched")
    assert ledger.planned_totals()["jobs"] == 1


def test_planned_totals_scale_by_pue_and_filter_jobs():
    schedule(github_job(), decision(g_now=100.0))
    schedule(github_job("other"), decision("other", g_now=100.0))
    p = ledger.planned_totals(job_names=["nightly-tests"], pue=1.2)
    assert p["jobs"] == 1 and p["g_baseline"] == 120.0


def test_scheduled_event_is_short_and_readable():
    start = datetime(2026, 12, 6, 5, 0, tzinfo=timezone.utc)
    schedule(github_job(), decision(start_at=start))
    detail = ledger.recent_events(1)[0]["detail"]
    assert detail == "→ Sun 05:00 UTC, −40% CO₂"
