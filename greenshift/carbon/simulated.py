"""Deterministic simulated carbon source for offline demos and tests.

Why this exists: venue Wi-Fi fails and free APIs rate-limit.  Every live
source falls back to this one, and the whole test suite runs against it so
tests never need the network.
"""

from __future__ import annotations

import json
import math
import os
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import List, Optional

from ..models import ForecastPoint, SignalType
from .base import CarbonSource

SPIKE_FILE = Path(os.environ.get("GREENSHIFT_SPIKE_FILE", ".greenshift/spikes.json"))

SLOT_MINUTES = 30


def _floor_to_slot(dt: datetime) -> datetime:
    """Snap down to a 30-minute boundary so sim slots line up with the UK API."""
    minute = (dt.minute // SLOT_MINUTES) * SLOT_MINUTES
    return dt.replace(minute=minute, second=0, microsecond=0)


def base_curve(dt: datetime, seed: int = 42) -> float:
    """Daily carbon curve: cleanest ~2-4am, dirtiest ~6-8pm.

    Deterministic given the timestamp, so a demo rehearsed at 3pm behaves the
    same way on stage at 3pm.
    """
    hour = dt.hour + dt.minute / 60.0
    g = 250.0 + 120.0 * math.sin(2.0 * math.pi * (hour - 14.0) / 24.0)
    rng = random.Random(seed + int(dt.timestamp()) // (SLOT_MINUTES * 60))
    return max(20.0, g + rng.uniform(-12.0, 12.0))


# --------------------------------------------------------------------------
# Spikes are shared through a small JSON file so that the trainer process and
# the dashboard process see the same injected state.
# --------------------------------------------------------------------------


def _load_spikes() -> List[dict]:
    try:
        return json.loads(SPIKE_FILE.read_text())
    except (OSError, ValueError):
        return []


def _save_spikes(spikes: List[dict]) -> None:
    SPIKE_FILE.parent.mkdir(parents=True, exist_ok=True)
    tmp = SPIKE_FILE.with_suffix(".tmp")
    tmp.write_text(json.dumps(spikes, indent=2))
    os.replace(tmp, SPIKE_FILE)  # atomic: a reader never sees a half-written file


def inject_spike(start: Optional[datetime] = None, minutes: float = 1.0,
                 g_per_kwh: float = 600.0) -> dict:
    """Add a temporary high-intensity period (dashboard button / trainer demo)."""
    start = start or datetime.now(timezone.utc)
    spike = {
        "start": start.isoformat(),
        "end": (start + timedelta(minutes=minutes)).isoformat(),
        "g_per_kwh": float(g_per_kwh),
    }
    spikes = [s for s in _load_spikes()
              if datetime.fromisoformat(s["end"]) > datetime.now(timezone.utc)]
    spikes.append(spike)
    _save_spikes(spikes)
    return spike


def clear_spikes() -> None:
    _save_spikes([])


def _spike_value(start: datetime, end: datetime) -> Optional[float]:
    """Highest spike overlapping [start, end), or None."""
    best = None
    for s in _load_spikes():
        s_start = datetime.fromisoformat(s["start"])
        s_end = datetime.fromisoformat(s["end"])
        if s_start < end and s_end > start:
            v = float(s["g_per_kwh"])
            best = v if best is None else max(best, v)
    return best


class SimulatedSource(CarbonSource):
    name = "sim"
    signal_type = SignalType.AVERAGE

    def __init__(self, seed: int = 42) -> None:
        self.seed = seed

    def _point(self, start: datetime, minutes: int = SLOT_MINUTES,
               is_forecast: bool = True) -> ForecastPoint:
        end = start + timedelta(minutes=minutes)
        g = _spike_value(start, end)
        if g is None:
            g = base_curve(start, self.seed)
        return ForecastPoint(start=start, end=end, g_per_kwh=g, is_forecast=is_forecast)

    def current(self, region: Optional[str] = None) -> ForecastPoint:
        now = datetime.now(timezone.utc)
        # Use a 1-minute window so an injected spike registers immediately
        # rather than being averaged away inside a 30-minute slot.
        end = now + timedelta(minutes=1)
        g = _spike_value(now, end)
        if g is None:
            g = base_curve(_floor_to_slot(now), self.seed)
        return ForecastPoint(start=now, end=end, g_per_kwh=g, is_forecast=False)

    def forecast(self, hours: int = 48, region: Optional[str] = None) -> List[ForecastPoint]:
        start = _floor_to_slot(datetime.now(timezone.utc))
        slots = int(hours * 60 / SLOT_MINUTES)
        return [self._point(start + timedelta(minutes=SLOT_MINUTES * i)) for i in range(slots)]

    def history(self, hours: int = 168, region: Optional[str] = None) -> List[ForecastPoint]:
        end = _floor_to_slot(datetime.now(timezone.utc))
        slots = int(hours * 60 / SLOT_MINUTES)
        start = end - timedelta(minutes=SLOT_MINUTES * slots)
        return [self._point(start + timedelta(minutes=SLOT_MINUTES * i), is_forecast=False)
                for i in range(slots)]
