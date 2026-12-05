"""PR bot: move a scheduled workflow's cron to a historically cleaner hour.

This is the "act" step.  A measurement dashboard changes nothing; a pull
request with a number in it gets merged.

The rewrite is a surgical text replacement on the exact `cron:` line rather
than a YAML round-trip, because re-dumping YAML would strip the comments and
formatting the repo's owners wrote, and that is how a bot's PR gets closed.
"""

from __future__ import annotations

import logging
import re
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from ..carbon.base import CarbonSource
from ..estimator import DEFAULT_PUE, energy_kwh
from ..models import ForecastPoint
from .client import GitHubClient

log = logging.getLogger("greenshift.pr_bot")

CRON_RE = re.compile(r"""cron\s*:\s*(['"]?)(?P<expr>[^'"\n#]+)\1""")


def find_cron_lines(yaml_text: str) -> List[str]:
    """Return the cron expressions in a workflow file, in order."""
    return [m.group("expr").strip() for m in CRON_RE.finditer(yaml_text)]


def rewrite_cron(yaml_text: str, old: str, new_hour: int) -> str:
    """Replace only the hour field of the `old` cron expression.

    Minute, day-of-month, month and day-of-week are preserved exactly, and
    every other byte of the file is untouched.
    """
    if not 0 <= new_hour <= 23:
        raise ValueError(f"hour out of range: {new_hour}")
    fields = old.split()
    if len(fields) != 5:
        raise ValueError(f"not a 5-field cron expression: {old!r}")
    new_expr = " ".join([fields[0], str(new_hour), fields[2], fields[3], fields[4]])

    old_norm = " ".join(fields)
    replaced = False
    out_lines = []
    for line in yaml_text.splitlines(keepends=True):
        m = CRON_RE.search(line)
        if not replaced and m and " ".join(m.group("expr").split()) == old_norm:
            start, end = m.span("expr")
            line = line[:start] + new_expr + line[end:]
            replaced = True
        out_lines.append(line)
    if not replaced:
        raise ValueError(f"cron expression {old!r} not found in workflow")
    return "".join(out_lines)


def hourly_averages(history: List[ForecastPoint]) -> Dict[int, float]:
    """Mean intensity per hour-of-day (UTC) across the history window."""
    buckets: Dict[int, List[float]] = {}
    for point in history:
        buckets.setdefault(point.start.hour, []).append(point.g_per_kwh)
    return {h: sum(v) / len(v) for h, v in sorted(buckets.items())}


def _window_avg_from_hours(hourly: Dict[int, float], start_hour: int,
                           duration_minutes: int) -> Optional[float]:
    """Average across the hours a job starting at `start_hour` would span."""
    if not hourly:
        return None
    hours_needed = max(1, -(-duration_minutes // 60))  # ceil
    values = []
    for i in range(hours_needed):
        v = hourly.get((start_hour + i) % 24)
        if v is None:
            return None
        values.append(v)
    return sum(values) / len(values)


def best_hour_utc(history: List[ForecastPoint], duration_minutes: int,
                  current_hour: Optional[int] = None) -> Tuple[int, float, float]:
    """(best_hour, avg_g_at_best, avg_g_at_current) from hour-of-day averages."""
    hourly = hourly_averages(history)
    if not hourly:
        raise ValueError("no history to analyse")
    scored = []
    for hour in sorted(hourly):
        avg = _window_avg_from_hours(hourly, hour, duration_minutes)
        if avg is not None:
            scored.append((avg, hour))
    if not scored:
        raise ValueError("could not score any hour")
    best_avg, best = min(scored)  # ties -> earliest hour
    current_avg = (
        _window_avg_from_hours(hourly, current_hour, duration_minutes)
        if current_hour is not None else None
    )
    if current_avg is None:
        current_avg = best_avg
    return best, best_avg, current_avg


def _table(hourly: Dict[int, float], best: int, current: Optional[int]) -> str:
    rows = ["| Hour (UTC) | Avg gCO2/kWh | |", "|---|---|---|"]
    for hour in sorted(hourly):
        mark = ""
        if hour == best:
            mark = "**new**"
        elif hour == current:
            mark = "current"
        rows.append(f"| {hour:02d}:00 | {hourly[hour]:.0f} | {mark} |")
    return "\n".join(rows)


def build_pr_body(workflow_path: str, old_cron: str, new_hour: int, current_hour: int,
                  best_avg: float, current_avg: float, saving_pct: float,
                  g_saved_per_run: float, hourly: Dict[int, float],
                  source_name: str, signal_type: str, duration_minutes: int,
                  history_hours: int) -> str:
    monthly = g_saved_per_run * 30.0
    return f"""## 🌱 GreenShift: move `{workflow_path}` to a cleaner hour

This workflow runs on a schedule, and the grid's carbon intensity varies by
hour. Moving the run to a cleaner hour cuts its emissions with no change to
what it does.

| | Current | Proposed |
|---|---|---|
| Start (UTC) | `{current_hour:02d}:00` | `{new_hour:02d}:00` |
| Avg carbon intensity | {current_avg:.0f} gCO2/kWh | {best_avg:.0f} gCO2/kWh |

**Estimated saving: -{saving_pct:.0f}% CO2 per run**
(~{g_saved_per_run:.0f} g per run, ~{monthly/1000.0:.2f} kg per month at one run a day)

### Average carbon intensity by hour of day
Based on the last {history_hours}h of data from **{source_name}** ({signal_type} signal).

{_table(hourly, new_hour, current_hour)}

### Notes
- **GitHub Actions cron is always UTC**, so the hour above is UTC, not local time.
- Only the hour field of `cron: {old_cron}` changed; the rest of the file is untouched.
- Assumed run length {duration_minutes} min. **All CO2 figures are estimates, ±30%** —
  runner location and actual power draw are not exposed by GitHub.

---
🤖 Opened by [GreenShift](https://github.com/) · carbon-aware compute for CI and AI workloads
"""


def propose(repo: str, workflow_path: str, source: CarbonSource,
            duration_minutes: int = 40, avg_power_watts: float = 25.0,
            min_saving_pct: float = 15.0, base: str = "main",
            client: Optional[GitHubClient] = None, history_hours: int = 168,
            dry_run: bool = False) -> Optional[str]:
    """Open a PR moving the workflow's cron to the cleanest hour.

    Returns the PR URL, or None when the saving does not clear
    `min_saving_pct` (we do not spend a reviewer's attention on noise).
    """
    client = client or GitHubClient()
    history = source.history(hours=history_hours)
    if not history:
        log.warning("No history from %s; cannot propose a cron change", source.name)
        return None

    file_info = client.get_file(repo, workflow_path, ref=base)
    text = file_info["content"]
    crons = find_cron_lines(text)
    if not crons:
        log.warning("No cron line in %s", workflow_path)
        return None
    old_cron = crons[0]
    current_hour_field = old_cron.split()[1]
    current_hour = int(current_hour_field) if current_hour_field.isdigit() else 0

    best, best_avg, current_avg = best_hour_utc(history, duration_minutes, current_hour)
    saving_pct = ((current_avg - best_avg) / current_avg * 100.0) if current_avg > 0 else 0.0

    if best == current_hour or saving_pct < min_saving_pct:
        log.info("Saving %.1f%% below threshold %.1f%%; no PR opened", saving_pct, min_saving_pct)
        return None

    kwh = energy_kwh(duration_minutes * 60.0, avg_power_watts, DEFAULT_PUE)
    g_saved = kwh * (current_avg - best_avg)

    new_text = rewrite_cron(text, old_cron, best)
    hourly = hourly_averages(history)
    title = (f"🌱 GreenShift: move {workflow_path.rsplit('/', 1)[-1].rsplit('.', 1)[0]} "
             f"to {best:02d}:00 UTC (-{saving_pct:.0f}% CO₂)")
    body = build_pr_body(workflow_path, old_cron, best, current_hour, best_avg,
                         current_avg, saving_pct, g_saved, hourly, source.name,
                         source.signal_type.value, duration_minutes, history_hours)

    if dry_run:
        log.info("[dry-run] would open PR: %s", title)
        return None

    branch = f"greenshift/cron-{best:02d}00-{datetime.now(timezone.utc):%Y%m%d%H%M%S}"
    client.create_branch(repo, branch, from_ref=base)
    client.update_file(repo, workflow_path, new_text, file_info["sha"], branch,
                       f"chore: move {workflow_path} cron to {best:02d}:00 UTC (-{saving_pct:.0f}% CO2)")
    pr = client.open_pr(repo, branch, base, title, body)
    return pr.get("html_url")
