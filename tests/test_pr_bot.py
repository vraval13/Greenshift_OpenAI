"""PR bot tests — acceptance criterion A8.  All HTTP is mocked."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from greenshift.github.pr_bot import (best_hour_utc, build_pr_body, find_cron_lines,
                                      hourly_averages, propose, rewrite_cron)
from greenshift.models import ForecastPoint, SignalType

WORKFLOW = """name: nightly-tests
on:
  schedule:
    # 18:00 UTC is deliberately a dirty hour
    - cron: "0 18 * * *"
  workflow_dispatch:
    inputs:
      greenshift_decision:
        description: "Why GreenShift started this run"
        required: false
jobs:
  test:
    runs-on: ubuntu-latest   # trailing comment
    steps:
      - uses: actions/checkout@v4
      - name: Fake test suite
        run: sleep 30 && echo "tests passed"
"""


# ---------------------------------------------------------------- cron parsing
def test_find_cron_lines():
    assert find_cron_lines(WORKFLOW) == ["0 18 * * *"]


def test_find_cron_lines_unquoted_and_single_quoted():
    text = "on:\n  schedule:\n    - cron: 30 4 * * 1\n    - cron: '15 6 * * *'\n"
    assert find_cron_lines(text) == ["30 4 * * 1", "15 6 * * *"]


def test_find_cron_lines_none():
    assert find_cron_lines("on:\n  push:\n") == []


# ------------------------------------------------------------------------- A8
def test_a8_rewrite_changes_only_the_hour():
    """A8: only the hour field changes; every other byte is identical."""
    out = rewrite_cron(WORKFLOW, "0 18 * * *", 2)
    assert find_cron_lines(out) == ["0 2 * * *"]
    assert out == WORKFLOW.replace('"0 18 * * *"', '"0 2 * * *"')


def test_a8_preserves_comments_and_formatting():
    out = rewrite_cron(WORKFLOW, "0 18 * * *", 3)
    assert "# 18:00 UTC is deliberately a dirty hour" in out
    assert "runs-on: ubuntu-latest   # trailing comment" in out
    assert out.count("\n") == WORKFLOW.count("\n")


def test_a8_preserves_other_cron_fields():
    """Minute, day-of-month, month and day-of-week survive untouched."""
    text = '    - cron: "37 18 1 * 5"\n'
    assert rewrite_cron(text, "37 18 1 * 5", 2) == '    - cron: "37 2 1 * 5"\n'


def test_a8_preserves_quote_style():
    assert rewrite_cron("- cron: '0 18 * * *'\n", "0 18 * * *", 4) == "- cron: '0 4 * * *'\n"
    assert rewrite_cron("- cron: 0 18 * * *\n", "0 18 * * *", 4) == "- cron: 0 4 * * *\n"


def test_a8_only_rewrites_the_targeted_line():
    """A file with two schedules must only have the matching one changed."""
    text = '    - cron: "0 18 * * *"\n    - cron: "0 20 * * *"\n'
    out = rewrite_cron(text, "0 20 * * *", 2)
    assert find_cron_lines(out) == ["0 18 * * *", "0 2 * * *"]


def test_rewrite_rejects_a_missing_expression():
    with pytest.raises(ValueError):
        rewrite_cron(WORKFLOW, "0 9 * * *", 2)


def test_rewrite_rejects_a_bad_hour():
    for bad in (-1, 24, 99):
        with pytest.raises(ValueError):
            rewrite_cron(WORKFLOW, "0 18 * * *", bad)


def test_rewrite_rejects_a_malformed_cron():
    with pytest.raises(ValueError):
        rewrite_cron("- cron: 0 18 * *\n", "0 18 * *", 2)


# -------------------------------------------------------------- best_hour_utc
def history_with_clean_hour(clean_hour: int = 2, days: int = 7):
    """Synthetic week where `clean_hour` is clearly the cleanest."""
    points = []
    start = datetime(2026, 12, 1, 0, 0, tzinfo=timezone.utc)
    for i in range(days * 48):
        s = start + timedelta(minutes=30 * i)
        g = 100.0 if s.hour == clean_hour else 400.0
        points.append(ForecastPoint(s, s + timedelta(minutes=30), g, is_forecast=False))
    return points


def test_hourly_averages_covers_the_day():
    avgs = hourly_averages(history_with_clean_hour())
    assert set(avgs) == set(range(24))
    assert avgs[2] == pytest.approx(100.0)


def test_best_hour_finds_the_clean_hour():
    hour, best, current = best_hour_utc(history_with_clean_hour(2), 40, current_hour=18)
    assert hour == 2
    assert best == pytest.approx(100.0)
    assert current == pytest.approx(400.0)


def test_best_hour_accounts_for_jobs_spanning_hours():
    """A 3-hour job cannot hide inside a single clean hour."""
    hist = history_with_clean_hour(2)
    hour, best, _ = best_hour_utc(hist, duration_minutes=180, current_hour=18)
    # Starting at 00:00 spans 00,01,02 -> one clean hour of three.
    assert best > 100.0
    assert hour in (0, 1, 2)


def test_best_hour_wraps_past_midnight():
    hist = history_with_clean_hour(0)
    hour, _, _ = best_hour_utc(hist, duration_minutes=120, current_hour=18)
    assert hour in (23, 0)


def test_best_hour_rejects_empty_history():
    with pytest.raises(ValueError):
        best_hour_utc([], 40)


# ------------------------------------------------------------------- PR body
def test_pr_body_states_utc_and_uncertainty():
    """Two things judges and reviewers always ask about must be in the body."""
    body = build_pr_body(".github/workflows/nightly-tests.yml", "0 18 * * *", 2, 18,
                         100.0, 400.0, 75.0, 50.0, {2: 100.0, 18: 400.0},
                         "uk", "average", 40, 168)
    assert "UTC" in body
    assert "±30%" in body
    assert "average" in body and "uk" in body
    assert "-75% CO2" in body
    assert "| 02:00 |" in body and "**new**" in body


# -------------------------------------------------------------------- propose
class FakeClient:
    def __init__(self, text=WORKFLOW):
        self.text = text
        self.created_branch = None
        self.updated = None
        self.pr = None

    def get_file(self, repo, path, ref="main"):
        return {"content": self.text, "sha": "deadbeef", "path": path}

    def create_branch(self, repo, new_branch, from_ref="main"):
        self.created_branch = new_branch
        return {}

    def update_file(self, repo, path, content, sha, branch, message):
        self.updated = content
        return {}

    def open_pr(self, repo, head, base, title, body):
        self.pr = {"title": title, "body": body, "head": head}
        return {"html_url": "https://github.com/o/r/pull/1"}


class FakeSource:
    name = "sim"
    signal_type = SignalType.AVERAGE

    def __init__(self, hist):
        self._hist = hist

    def history(self, hours=168, region=None):
        return self._hist


def test_propose_opens_a_pr_with_the_rewritten_cron():
    client = FakeClient()
    url = propose("o/r", ".github/workflows/nightly-tests.yml",
                  FakeSource(history_with_clean_hour(2)), duration_minutes=40,
                  client=client)
    assert url == "https://github.com/o/r/pull/1"
    assert find_cron_lines(client.updated) == ["0 2 * * *"]
    assert client.created_branch.startswith("greenshift/cron-0200")
    assert "02:00 UTC" in client.pr["title"]


def test_propose_skips_when_saving_is_below_threshold():
    """No PR for noise: a reviewer's attention is a cost too."""
    flat = []
    start = datetime(2026, 12, 1, tzinfo=timezone.utc)
    for i in range(7 * 48):
        s = start + timedelta(minutes=30 * i)
        flat.append(ForecastPoint(s, s + timedelta(minutes=30), 300.0, is_forecast=False))
    client = FakeClient()
    assert propose("o/r", "w.yml", FakeSource(flat), client=client) is None
    assert client.pr is None


def test_propose_skips_when_already_on_the_best_hour():
    text = '    - cron: "0 2 * * *"\n'
    client = FakeClient(text)
    assert propose("o/r", "w.yml", FakeSource(history_with_clean_hour(2)),
                   client=client) is None


def test_propose_skips_when_there_is_no_cron():
    client = FakeClient("on:\n  push:\n")
    assert propose("o/r", "w.yml", FakeSource(history_with_clean_hour(2)),
                   client=client) is None


def test_propose_dry_run_opens_nothing():
    client = FakeClient()
    assert propose("o/r", "w.yml", FakeSource(history_with_clean_hour(2)),
                   client=client, dry_run=True) is None
    assert client.pr is None and client.created_branch is None


def test_propose_handles_a_source_without_history():
    class NoHistory(FakeSource):
        def history(self, hours=168, region=None):
            return []

    assert propose("o/r", "w.yml", NoHistory([]), client=FakeClient()) is None
