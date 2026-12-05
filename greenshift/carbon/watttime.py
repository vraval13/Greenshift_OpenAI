"""WattTime v3 adapter (optional) — a *marginal* signal.

MOER answers "what does the next kWh of load emit?", which is the right
question for shifting decisions, but it is not comparable with the average
signal used for reporting.  That is why every number carries `signal_type`.
"""

from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import requests

from ..models import ForecastPoint, SignalType
from .base import CarbonSource, TTLCache

log = logging.getLogger("greenshift.carbon.watttime")

LOGIN_URL = "https://api.watttime.org/login"
BASE_URL = "https://api.watttime.org/v3"
TIMEOUT = 10

#: lbs CO2 per MWh -> g CO2 per kWh.  1 lb = 453.592 g, 1 MWh = 1000 kWh.
LBS_PER_MWH_TO_G_PER_KWH = 0.4536

SLOT_MINUTES = 30


class WattTimeSource(CarbonSource):
    name = "watttime"
    signal_type = SignalType.MARGINAL

    #: The free plan only grants this region.
    FREE_REGION = "CAISO_NORTH"

    def __init__(self, region: Optional[str] = None, session: Any = None,
                 user: Optional[str] = None, password: Optional[str] = None) -> None:
        self.default_region = region or self.FREE_REGION
        self._session = session or requests.Session()
        self._user = user or os.environ.get("WATTTIME_USER", "")
        self._password = password or os.environ.get("WATTTIME_PASSWORD", "")
        self._token: Optional[str] = None
        self._cache = TTLCache(ttl_seconds=300.0)

    # ------------------------------------------------------------------ auth
    def _login(self) -> str:
        resp = self._session.get(LOGIN_URL, auth=(self._user, self._password), timeout=TIMEOUT)
        resp.raise_for_status()
        token = resp.json().get("token")
        if not token:
            raise RuntimeError("WattTime login returned no token")
        self._token = token
        return token

    def _get(self, path: str, params: Dict[str, Any]) -> Dict[str, Any]:
        key = f"{path}?{sorted(params.items())}"
        cached = self._cache.get(key)
        if cached is not None:
            return cached
        if not self._token:
            self._login()
        for attempt in range(2):
            resp = self._session.get(
                f"{BASE_URL}{path}",
                headers={"Authorization": f"Bearer {self._token}"},
                params=params,
                timeout=TIMEOUT,
            )
            if resp.status_code == 401 and attempt == 0:
                self._login()  # tokens last ~30 min; refresh once and retry
                continue
            resp.raise_for_status()
            payload = resp.json()
            self._cache.set(key, payload)
            return payload
        raise RuntimeError("WattTime request failed after token refresh")

    # --------------------------------------------------------------- parsing
    @staticmethod
    def _to_g_per_kwh(value: float, units: str) -> float:
        if units and "lbs" in units.lower():
            return float(value) * LBS_PER_MWH_TO_G_PER_KWH
        return float(value)

    @classmethod
    def _bucket(cls, payload: Dict[str, Any]) -> List[ForecastPoint]:
        """Aggregate WattTime's 5-minute points into 30-minute buckets.

        Every other source is on 30-minute slots; normalising here keeps the
        scheduler's time-weighting logic uniform.
        """
        units = ((payload.get("meta") or {}).get("units")) or ""
        rows = payload.get("data") or []
        buckets: Dict[datetime, List[float]] = {}
        for row in rows:
            raw = row.get("point_time") or row.get("start")
            if raw is None:
                continue
            ts = datetime.fromisoformat(str(raw).replace("Z", "+00:00"))
            ts = ts.astimezone(timezone.utc)
            slot = ts.replace(minute=(ts.minute // SLOT_MINUTES) * SLOT_MINUTES,
                              second=0, microsecond=0)
            buckets.setdefault(slot, []).append(
                cls._to_g_per_kwh(row["value"], units)
            )
        return [
            ForecastPoint(
                start=slot,
                end=slot + timedelta(minutes=SLOT_MINUTES),
                g_per_kwh=sum(vals) / len(vals),
            )
            for slot, vals in sorted(buckets.items())
        ]

    # --------------------------------------------------------------- queries
    def forecast(self, hours: int = 48, region: Optional[str] = None) -> List[ForecastPoint]:
        payload = self._get("/forecast", {
            "region": region or self.default_region,
            "signal_type": "co2_moer",
        })
        points = self._bucket(payload)
        cutoff = datetime.now(timezone.utc) + timedelta(hours=hours)
        return [p for p in points if p.start < cutoff]

    def current(self, region: Optional[str] = None) -> ForecastPoint:
        points = self.forecast(hours=2, region=region)
        if not points:
            raise RuntimeError("WattTime returned no forecast points")
        now = datetime.now(timezone.utc)
        for p in points:
            if p.start <= now < p.end:
                return p
        return points[0]

    def history(self, hours: int = 168, region: Optional[str] = None) -> List[ForecastPoint]:
        end = datetime.now(timezone.utc)
        payload = self._get("/historical", {
            "region": region or self.default_region,
            "signal_type": "co2_moer",
            "start": (end - timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M%z"),
            "end": end.strftime("%Y-%m-%dT%H:%M%z"),
        })
        points = self._bucket(payload)
        for p in points:
            p.is_forecast = False
        return points
