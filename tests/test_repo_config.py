"""The committed job config and demo workflows must stay consistent.

A job pointing at a workflow file that does not exist, or one GreenShift
cannot start, would only fail on demo day.
"""

from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path

import pytest

from greenshift.carbon.simulated import SimulatedSource
from greenshift.config import load_config
from greenshift.github.pr_bot import find_cron_lines, rewrite_cron
from greenshift.models import Urgency
from greenshift.scheduler import decide

ROOT = Path(__file__).resolve().parents[1]
WORKFLOWS = ROOT / "demo_repo_workflows"
NOW = datetime(2026, 12, 5, 18, 0, tzinfo=timezone.utc)
CFG = load_config(ROOT / ".greenshift.yml", now=NOW)
GITHUB_JOBS = [j for j in CFG.jobs if (j.target or {}).get("type") == "github"]


def test_config_has_every_urgency_and_target_type():
    assert {j.urgency for j in CFG.jobs} == set(Urgency)
    assert {j.target["type"] for j in CFG.jobs} == {"github", "local"}
    assert len(set(CFG.job_names)) == len(CFG.jobs), "job names must be unique"


@pytest.mark.parametrize("job", GITHUB_JOBS, ids=lambda j: j.name)
def test_github_jobs_have_a_dispatchable_workflow(job):
    path = WORKFLOWS / job.target["workflow"]
    assert path.exists(), f"{job.name}: missing {path.name}"
    text = path.read_text()
    assert "workflow_dispatch:" in text
    assert "greenshift_decision" in text  # the dispatcher passes this input


@pytest.mark.parametrize("job", CFG.jobs, ids=lambda j: j.name)
def test_every_job_gets_a_valid_decision(job):
    forecast = SimulatedSource().forecast(hours=48)
    now = forecast[0].start
    d = decide(job, forecast, now, min_saving_pct=CFG.min_saving_pct)
    if job.urgency == Urgency.URGENT:
        assert d.run_now
    assert d.reason


@pytest.mark.parametrize("name,old,expected", [
    ("container-rebuild.yml", "30 18 * * *", "30 3 * * *"),   # minute kept
    ("weekly-fuzzing.yml", "0 20 * * 6", "0 3 * * 6"),        # day-of-week kept
    ("dependency-scan.yml", "0 19 * * *", "0 3 * * *"),
])
def test_pr_bot_rewrites_the_new_workflows(name, old, expected):
    text = (WORKFLOWS / name).read_text()
    assert find_cron_lines(text) == [old]
    new = rewrite_cron(text, old, 3)
    assert find_cron_lines(new) == [expected]
    assert sum(a != b for a, b in zip(text.splitlines(), new.splitlines())) == 1
