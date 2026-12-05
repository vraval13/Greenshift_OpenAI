"""Electricity Maps v3 adapter (optional).

The free tier has no forecast endpoint, only latest + 24h history.  Rather
than pretend otherwise we build an explicitly-labelled naive forecast from
yesterday's same-hour values, so the UI can tell the user what it is looking at.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import requests

from ..models import ForecastPoint, SignalType
from .base import CarbonSource, TTLCache

log = logging.getLogger("greenshift.carbon.electricitymaps")

BASE_URL = "https://api.electricitymap.org/v3"
TIMEOUT = 10
SLOT_MINUTES = 30

NAIVE_FORECAST_REASON = "naive same-hour-yesterday forecast"


class ElectricityMapsSource(CarbonSource):
    name = "electricitymaps"
    signal_type = SignalType.AVERAGE

    def __init__(self, region: Optional[str] = None, session: Any = None,
                 token: Optional[str] = None) -> None:
        self.default_region = region or "GB"
        self._session = session or requests.Session()
        self._token = token or os.environ.get("ELECTRICITYMAPS_TOKEN", "")
        self._cache = TTLCache(ttl_seconds=300.0)

    def _get(self, path: str, zone: str) -> Dict[str, Any]:
        key = f"{path}:{zone}"
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        resp = self._session.get(
            f"{BASE_URL}{path}",
            headers={"auth-token": self._token},
            params={"zone": zone},
            timeout=TIMEOUT,
        )
        resp.raise_for_status()
        payload = resp.json()
        self._cache.set(key, payload)
        return payload

    @staticmethod
    def _parse_ts(raw: str) -> datetime:
        return datetime.fromisoformat(str(raw).replace("Z", "+00:00")).astimezone(timezone.utc)

    def current(self, region: Optional[str] = None) -> ForecastPoint:
        zone = region or self.default_region
        payload = self._get("/carbon-intensity/latest", zone)
        start = self._parse_ts(payload["datetime"])
        return ForecastPoint(
            start=start,
            end=start + timedelta(hours=1),
            g_per_kwh=float(payload["carbonIntensity"]),
            is_forecast=False,
        )

    def history(self, hours: int = 24, region: Optional[str] = None) -> List[ForecastPoint]:
        zone = region or self.default_region
        payload = self._get("/carbon-intensity/history", zone)
        points: List[ForecastPoint] = []
        for row in payload.get("history") or []:
            start = self._parse_ts(row["datetime"])
            points.append(ForecastPoint(
                start=start,
                end=start + timedelta(hours=1),
                g_per_kwh=float(row["carbonIntensity"]),
                is_forecast=False,
            ))
        points.sort(key=lambda p: p.start)
        cutoff = datetime.now(timezone.utc) - timedelta(hours=hours)
        return [p for p in points if p.start >= cutoff]

    def forecast(self, hours: int = 48, region: Optional[str] = None) -> List[ForecastPoint]:
        """Naive forecast: reuse each hour's value from the last 24h of history.

        Labelled `is_forecast=True` and surfaced in the UI with
        NAIVE_FORECAST_REASON so nobody mistakes it for a real forecast.
        """
        history = self.history(hours=24, region=region)
        if not history:
            return []
        by_hour: Dict[int, float] = {}
        for p in history:
            by_hour[p.start.hour] = p.g_per_kwh  # latest value for that hour wins
        mean = sum(by_hour.values()) / len(by_hour)

        now = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        start = now.replace(minute=(now.minute // SLOT_MINUTES) * SLOT_MINUTES)
        slots = int(hours * 60 / SLOT_MINUTES)
        out: List[ForecastPoint] = []
        for i in range(slots):
            slot_start = start + timedelta(minutes=SLOT_MINUTES * i)
            out.append(ForecastPoint(
                start=slot_start,
                end=slot_start + timedelta(minutes=SLOT_MINUTES),
                g_per_kwh=by_hour.get(slot_start.hour, mean),
                is_forecast=True,
            ))
        return out
