"""Every script in examples/ must run cleanly and show its key result.

The examples are documentation people run; if the code changes under them they
should fail here, not in front of a judge.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

EXAMPLES = Path(__file__).resolve().parents[1] / "examples"

CASES = {
    "01_scheduler_scenarios.py": ["SCHEDULE Sun 03:00 UTC", "0 urgent jobs delayed, 0 deadlines missed"],
    "02_carbon_estimates.py": ["Embodied carbon", "408.2 gCO2/kWh"],
    "03_pause_resume.py": ["Paused at epoch", "resumed_from=3", "paused 0x"],
    "04_pr_bot_preview.py": ['+    - cron: "0 3 * * *"', "Lines changed: 1 of", "returned None"],
    "05_week_of_savings.py": ["Urgent jobs delayed                            0 min"],
}


def test_every_example_is_covered():
    assert {p.name for p in EXAMPLES.glob("0*.py")} == set(CASES)


@pytest.mark.parametrize("script", sorted(CASES))
def test_example_runs(script, tmp_path):
    result = subprocess.run([sys.executable, str(EXAMPLES / script)], cwd=tmp_path,
                            capture_output=True, text=True, timeout=120)
    assert result.returncode == 0, result.stderr
    for expected in CASES[script]:
        assert expected in result.stdout, f"{script}: missing {expected!r}"
