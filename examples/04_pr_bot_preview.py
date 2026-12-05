"""Example 4 -- The PR bot: move a nightly workflow to a cleaner hour.

Run:  python examples/04_pr_bot_preview.py

Runs the real `propose()` end to end against an in-memory stand-in for
GitHub, so no token or network is needed.  It uses the demo repo's
`nightly-tests.yml` (cron at 18:00 UTC, a deliberately dirty hour) and a week
of grid history, then shows exactly what the bot would push: the one-line
diff, the PR title and the PR body.
"""

from __future__ import annotations

import _common as ex  # must be first: isolates state

import difflib
import logging

from greenshift.github.pr_bot import best_hour_utc, find_cron_lines, hourly_averages, propose
from greenshift.models import SignalType

logging.basicConfig(level=logging.WARNING)

WORKFLOW = ".github/workflows/nightly-tests.yml"
ORIGINAL = (ex.REPO_ROOT / "demo_repo_workflows" / "nightly-tests.yml").read_text()


class WeekOfHistory:
    """A CarbonSource that only needs to answer history() for the PR bot."""

    name = "example-grid"
    signal_type = SignalType.AVERAGE

    def history(self, hours=168, region=None):
        return ex.make_history(days=hours // 24)


def main() -> None:
    ex.banner("Example 4: the PR bot moves a cron to the cleanest hour")
    source = WeekOfHistory()
    history = source.history()

    ex.section("Step 1: average intensity by hour of day, over the last 7 days")
    hourly = hourly_averages(history)
    best, best_avg, cur_avg = best_hour_utc(history, duration_minutes=40, current_hour=18)
    for hour, g in hourly.items():
        tag = " <- current (cron 0 18)" if hour == 18 else (" <- cleanest" if hour == best else "")
        print(f"  {hour:02d}:00  {g:5.0f} g/kWh  {'#' * int(g / 10)}{tag}")
    print(f"\n  Current 18:00 averages {cur_avg:.0f} g/kWh; {best:02d}:00 averages "
          f"{best_avg:.0f} g/kWh  ->  -{(1 - best_avg / cur_avg) * 100:.0f}% per run")

    ex.section("Step 2: open the PR (against a fake GitHub)")
    github = ex.FakeGitHub(files={WORKFLOW: ORIGINAL})
    url = propose("you/greenshift-demo", WORKFLOW, source, duration_minutes=40,
                  avg_power_watts=25, client=github)
    for call in github.calls:
        print(f"  {call[0]:<16} {', '.join(str(a) for a in call[1:])}"[:110])
    print(f"  -> {url}")

    ex.section("Step 3: the diff -- only the hour changed, comments kept")
    diff = difflib.unified_diff(ORIGINAL.splitlines(keepends=True),
                                github.files[WORKFLOW].splitlines(keepends=True),
                                fromfile="a/" + WORKFLOW, tofile="b/" + WORKFLOW, n=2)
    print("  " + "  ".join(diff))
    changed = [a for a, b in zip(ORIGINAL.splitlines(), github.files[WORKFLOW].splitlines())
               if a != b]
    print(f"  Lines changed: {len(changed)} of {len(ORIGINAL.splitlines())}. "
          f"New cron: {find_cron_lines(github.files[WORKFLOW])[0]!r}")

    ex.section("Step 4: the PR description reviewers see")
    for line in github.last_pr_body.splitlines():
        print("  | " + line)

    ex.section("Step 5: run it again on the fixed workflow")
    again = propose("you/greenshift-demo", WORKFLOW, source, duration_minutes=40,
                    avg_power_watts=25, client=ex.FakeGitHub(files=dict(github.files)))
    print(f"  propose() returned {again!r}: already at the cleanest hour, so no PR.")
    print("  The bot only opens a PR when the saving clears min_saving_pct (15%).")


if __name__ == "__main__":
    main()
