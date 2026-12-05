"""Shared test fixtures.

Every test runs offline: the ledger and spike files are redirected into a
tmp_path so tests never touch a developer's real `.greenshift/` directory.
"""

from __future__ import annotations

import importlib
import json
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture(autouse=True)
def isolated_state(tmp_path, monkeypatch):
    """Point every on-disk artefact at a per-test temp directory."""
    monkeypatch.setenv("GREENSHIFT_DB", str(tmp_path / "ledger.db"))
    monkeypatch.setenv("GREENSHIFT_SPIKE_FILE", str(tmp_path / "spikes.json"))
    monkeypatch.setenv("GREENSHIFT_TRAINER_STATUS", str(tmp_path / "status.json"))
    monkeypatch.delenv("CARBON_SOURCE", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)

    # These modules bind their paths at import time.
    from greenshift import ledger
    from greenshift.carbon import simulated
    from greenshift.trainer import pausable

    monkeypatch.setattr(ledger, "DB_PATH", tmp_path / "ledger.db")
    monkeypatch.setattr(simulated, "SPIKE_FILE", tmp_path / "spikes.json")
    monkeypatch.setattr(pausable, "STATUS_FILE", tmp_path / "status.json")
    yield tmp_path


@pytest.fixture
def load_fixture():
    def _load(name: str):
        return json.loads((FIXTURES / name).read_text())
    return _load


@pytest.fixture
def now():
    """A fixed, slot-aligned instant so decisions are reproducible."""
    return datetime(2026, 12, 5, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def flat_forecast(now):
    """48h of constant 300 g/kWh — a baseline with no reason to shift."""
    from greenshift.models import ForecastPoint

    return [
        ForecastPoint(
            start=now + timedelta(minutes=30 * i),
            end=now + timedelta(minutes=30 * (i + 1)),
            g_per_kwh=300.0,
        )
        for i in range(96)
    ]


@pytest.fixture
def dip_forecast(now):
    """300 g/kWh everywhere except a deep clean dip 4h-6h out (100 g/kWh)."""
    from greenshift.models import ForecastPoint

    points = []
    for i in range(96):
        start = now + timedelta(minutes=30 * i)
        hours_out = (start - now).total_seconds() / 3600.0
        g = 100.0 if 4.0 <= hours_out < 6.0 else 300.0
        points.append(ForecastPoint(start=start, end=start + timedelta(minutes=30),
                                    g_per_kwh=g))
    return points
