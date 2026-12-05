"""Shared helpers for the examples.

Import this module FIRST in every example: it points GreenShift's ledger,
spike file and trainer status at a throwaway temp directory *before* any
greenshift module is imported, so running an example never touches your real
`.greenshift/` state or the dashboard's numbers.
"""

from __future__ import annotations

import os
import random
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Dict, List, Optional

STATE_DIR = Path(tempfile.mkdtemp(prefix="greenshift-example-"))
os.environ["GREENSHIFT_DB"] = str(STATE_DIR / "ledger.db")
os.environ["GREENSHIFT_SPIKE_FILE"] = str(STATE_DIR / "spikes.json")
os.environ["GREENSHIFT_TRAINER_STATUS"] = str(STATE_DIR / "trainer_status.json")
os.environ["CARBON_SOURCE"] = "sim"  # examples never need the network

from greenshift.estimator import format_with_range  # noqa: E402
from greenshift.models import Decision, ForecastPoint, Job  # noqa: E402

REPO_ROOT = Path(__file__).resolve().parents[1]

#: A fixed "now": 18:00 UTC, the evening peak.  Fixed so every run of an
#: example prints the same numbers you can quote on a slide.
NOW = datetime(2026, 12, 5, 18, 0, tzinfo=timezone.utc)

# A realistic winter-evening grid, in gCO2/kWh per 30-minute slot, starting at
# 18:00 UTC.  Evening peak -> deep overnight trough (wind, low demand) ->
# morning ramp -> a midday solar dip -> back up to the evening peak.
_DAY_FROM_18 = [
    330, 335,  # 18:00
    340, 330,  # 19:00
    310, 295,  # 20:00
    280, 265,  # 21:00
    250, 235,  # 22:00
    215, 200,  # 23:00
    185, 170,  # 00:00
    155, 140,  # 01:00
    125, 115,  # 02:00
    110, 112,  # 03:00  <- cleanest
    118, 130,  # 04:00
    150, 175,  # 05:00
    205, 235,  # 06:00
    260, 280,  # 07:00
    295, 300,  # 08:00
    290, 270,  # 09:00
    245, 220,  # 10:00
    200, 190,  # 11:00  <- midday solar dip
    185, 190,  # 12:00
    200, 215,  # 13:00
    235, 255,  # 14:00
    275, 295,  # 15:00
    315, 330,  # 16:00
    340, 335,  # 17:00
]
assert len(_DAY_FROM_18) == 48


def g_at(dt: datetime, noise: float = 0.0, seed: int = 0) -> float:
    """Intensity of the example grid at `dt` (any day), optionally jittered."""
    slot = ((dt.hour - 18) % 24) * 2 + (1 if dt.minute >= 30 else 0)
    g = float(_DAY_FROM_18[slot])
    if noise:
        rng = random.Random(seed * 100_003 + int(dt.timestamp()) // 1800)
        g += rng.uniform(-noise, noise)
    return max(20.0, g)


def make_forecast(start: datetime = NOW, hours: int = 24, noise: float = 0.0,
                  seed: int = 0) -> List[ForecastPoint]:
    """A list of 30-minute ForecastPoints, exactly what a CarbonSource returns."""
    return [
        ForecastPoint(start=start + timedelta(minutes=30 * i),
                      end=start + timedelta(minutes=30 * (i + 1)),
                      g_per_kwh=g_at(start + timedelta(minutes=30 * i), noise, seed))
        for i in range(hours * 2)
    ]


def flat_forecast(g: float, start: datetime = NOW, hours: int = 24) -> List[ForecastPoint]:
    return [ForecastPoint(start + timedelta(minutes=30 * i),
                          start + timedelta(minutes=30 * (i + 1)), g)
            for i in range(hours * 2)]


def make_history(days: int = 7, end: datetime = NOW) -> List[ForecastPoint]:
    """`days` of past data following the same daily pattern, with noise."""
    start = end - timedelta(days=days)
    points = make_forecast(start=start, hours=24 * days, noise=25.0, seed=7)
    for p in points:
        p.is_forecast = False
    return points


# ----------------------------------------------------------------- printing
def banner(title: str) -> None:
    print("\n" + "=" * 72)
    print(f"  {title}")
    print("=" * 72)


def section(title: str) -> None:
    print(f"\n--- {title} " + "-" * max(0, 66 - len(title)))


def hhmm(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%a %H:%M UTC")


def chart(points: List[ForecastPoint], every: int = 1, mark: Optional[Dict] = None) -> None:
    """Tiny ASCII bar chart of a forecast."""
    mark = mark or {}
    for p in points[::every]:
        bar = "#" * int(p.g_per_kwh / 10)
        tag = mark.get(p.start, "")
        print(f"  {p.start:%H:%M}  {p.g_per_kwh:5.0f} g/kWh  {bar} {tag}")


def show_decision(job: Job, d: Decision) -> None:
    what = "RUN NOW" if d.run_now else f"SCHEDULE {hhmm(d.start_at)}"
    deadline = f", deadline {hhmm(job.deadline)}" if job.deadline else ""
    print(f"  Job       {job.name} ({job.urgency.value}, {job.duration_minutes} min, "
          f"{job.avg_power_watts:.0f} W{deadline})")
    print(f"  Decision  {what}")
    print(f"  Reason    {d.reason}")
    print(f"  CO2       now {format_with_range(d.expected_g_now)}  ->  "
          f"chosen {format_with_range(d.expected_g_best)}   saving {d.saving_pct:.0f}%")


class FakeGitHub:
    """Stands in for GitHubClient so examples run with no token or network.

    Records every call so the example can show what *would* have been sent.
    """

    def __init__(self, files: Optional[Dict[str, str]] = None) -> None:
        self.files = files or {}
        self.calls: List[tuple] = []

    def dispatch_workflow(self, repo, workflow_file, ref="main", inputs=None):
        self.calls.append(("dispatch_workflow", repo, workflow_file, ref, inputs))
        return True

    def get_file(self, repo, path, ref="main"):
        self.calls.append(("get_file", repo, path, ref))
        return {"content": self.files[path], "sha": "abc123"}

    def create_branch(self, repo, new_branch, from_ref="main"):
        self.calls.append(("create_branch", repo, new_branch, from_ref))
        return {"ref": f"refs/heads/{new_branch}"}

    def update_file(self, repo, path, content, sha, branch, message):
        self.calls.append(("update_file", repo, path, branch, message))
        self.files[path] = content
        return {}

    def open_pr(self, repo, head, base, title, body):
        self.calls.append(("open_pr", repo, head, base, title))
        self.last_pr_body = body
        return {"html_url": f"https://github.com/{repo}/pull/1"}
