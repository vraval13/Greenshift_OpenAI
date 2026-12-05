"""Core data models for GreenShift.

All datetimes are timezone-aware UTC internally; convert to local time only
in the UI.  Keeping one timezone everywhere is what lets the scheduler compare
forecast slots and deadlines without a class of off-by-one-hour bugs.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from enum import Enum
from typing import Optional


class Urgency(str, Enum):
    """How much freedom the scheduler has over *when* a job runs."""

    URGENT = "urgent"  # run now, never delay
    DEADLINE = "deadline"  # must finish before `deadline`
    FLEXIBLE = "flexible"  # anytime within `max_delay_hours` (default 24)


class SignalType(str, Enum):
    """Which kind of carbon signal a number came from.

    Average and marginal signals can disagree (sometimes in direction), so we
    always store and display which one a decision was based on.
    """

    AVERAGE = "average"  # UK API, Electricity Maps
    MARGINAL = "marginal"  # WattTime MOER


@dataclass
class ForecastPoint:
    start: datetime  # timezone-aware UTC
    end: datetime
    g_per_kwh: float
    is_forecast: bool = True

    @property
    def minutes(self) -> float:
        return (self.end - self.start).total_seconds() / 60.0

    def to_dict(self) -> dict:
        return {
            "start": self.start.isoformat(),
            "end": self.end.isoformat(),
            "g_per_kwh": round(self.g_per_kwh, 2),
            "is_forecast": self.is_forecast,
        }


@dataclass
class Job:
    name: str
    urgency: Urgency
    duration_minutes: int
    avg_power_watts: float  # estimated draw of the machine while running
    deadline: Optional[datetime] = None
    max_delay_hours: int = 24
    pausable: bool = False
    # e.g. {"type": "github", "repo": "o/r", "workflow": "nightly-tests.yml", "ref": "main"}
    target: dict = field(default_factory=dict)
    region: Optional[str] = None  # source-specific region id

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "urgency": self.urgency.value,
            "duration_minutes": self.duration_minutes,
            "avg_power_watts": self.avg_power_watts,
            "deadline": self.deadline.isoformat() if self.deadline else None,
            "max_delay_hours": self.max_delay_hours,
            "pausable": self.pausable,
            "target": self.target,
            "region": self.region,
        }


@dataclass
class Decision:
    job_name: str
    run_now: bool
    start_at: datetime
    expected_g_now: float  # gCO2 if started immediately (baseline)
    expected_g_best: float  # gCO2 at chosen start
    saving_pct: float
    reason: str  # human-readable explanation, shown in UI/PR
    signal_type: SignalType
    window_avg_g: float = 0.0  # time-weighted avg intensity of the chosen window

    def to_dict(self) -> dict:
        return {
            "job_name": self.job_name,
            "run_now": self.run_now,
            "start_at": self.start_at.isoformat(),
            "expected_g_now": round(self.expected_g_now, 2),
            "expected_g_best": round(self.expected_g_best, 2),
            "saving_pct": round(self.saving_pct, 1),
            "reason": self.reason,
            "signal_type": self.signal_type.value,
            "window_avg_g": round(self.window_avg_g, 1),
        }


@dataclass
class RunRecord:
    job_name: str
    started_at: datetime
    ended_at: Optional[datetime]
    energy_kwh: float
    g_co2: float
    baseline_g_co2: float
    g_co2_low: float  # uncertainty range
    g_co2_high: float
    status: str  # scheduled | running | paused | done | failed


def utcnow() -> datetime:
    """Timezone-aware 'now'.  Single chokepoint so tests can monkeypatch it."""
    return datetime.now(timezone.utc)
