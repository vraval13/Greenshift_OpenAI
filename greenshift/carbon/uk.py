"""UK Carbon Intensity API — the default source.

Chosen as the default because it needs no API key, publishes a 48h forecast
and covers 13+ regions.  That removes the single biggest demo risk: an
expired or rate-limited credential.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional

import requests

from ..models import ForecastPoint, SignalType
from .base import CarbonSource, TTLCache

log = logging.getLogger("greenshift.carbon.uk")

BASE_URL = "https://api.carbonintensity.org.uk"
TIMEOUT = 10
RETRIES = 2


def _iso_z(dt: datetime) -> str:
    """The API wants `2026-12-05T14:00Z`, not `+00:00`."""
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%MZ")


def _parse_dt(raw: str) -> datetime:
    return datetime.strptime(raw, "%Y-%m-%dT%H:%MZ").replace(tzinfo=timezone.utc)


class UKCarbonIntensitySource(CarbonSource):
    name = "uk"
    signal_type = SignalType.AVERAGE

    def __init__(self, region: Optional[str] = None, session: Any = None) -> None:
        self.default_region = str(region) if region not in (None, "") else None
        self._session = session or requests.Session()
        self._cache = TTLCache(ttl_seconds=300.0)

    # ----------------------------------------------------------------- HTTP
    def _get(self, path: str) -> Dict[str, Any]:
        cached = self._cache.get(path)
        if cached is not None:
            return cached
        last_err: Optional[Exception] = None
        for attempt in range(RETRIES + 1):
            try:
                resp = self._session.get(
                    f"{BASE_URL}{path}",
                    headers={"Accept": "application/json"},
                    timeout=TIMEOUT,
                )
                resp.raise_for_status()
                payload = resp.json()
                self._cache.set(path, payload)
                return payload
            except Exception as exc:  # noqa: BLE001 - retry anything transient
                last_err = exc
                log.debug("UK API attempt %s failed for %s: %s", attempt + 1, path, exc)
        raise RuntimeError(f"UK Carbon Intensity API failed for {path}: {last_err}")

    # ------------------------------------------------------------- parsing
    @staticmethod
    def _points(rows: List[dict], prefer_actual: bool = False) -> List[ForecastPoint]:
        points: List[ForecastPoint] = []
        for row in rows:
            intensity = row.get("intensity") or {}
            actual = intensity.get("actual")
            forecast = intensity.get("forecast")
            if prefer_actual and actual is not None:
                value, is_forecast = actual, False
            elif forecast is not None:
                value, is_forecast = forecast, True
            elif actual is not None:
                value, is_forecast = actual, False
            else:
                continue  # slot with no data at all
            points.append(
                ForecastPoint(
                    start=_parse_dt(row["from"]),
                    end=_parse_dt(row["to"]),
                    g_per_kwh=float(value),
                    is_forecast=is_forecast,
                )
            )
        return sorted(points, key=lambda p: p.start)

    def _region(self, region: Optional[str]) -> Optional[str]:
        r = region if region not in (None, "") else self.default_region
        return str(r) if r not in (None, "") else None

    # ------------------------------------------------------------- queries
    def current(self, region: Optional[str] = None) -> ForecastPoint:
        points = self.forecast(hours=1, region=region)
        if not points:
            raise RuntimeError("UK API returned no current intensity")
        return points[0]

    def forecast(self, hours: int = 48, region: Optional[str] = None) -> List[ForecastPoint]:
        reg = self._region(region)
        # Ask from the start of the current slot so "now" is always covered.
        start = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        start = start.replace(minute=(start.minute // 30) * 30)
        frm = _iso_z(start)
        if reg:
            payload = self._get(f"/regional/intensity/{frm}/fw48h/regionid/{reg}")
            rows = (payload.get("data") or {}).get("data") or []
        else:
            payload = self._get(f"/intensity/{frm}/fw48h")
            rows = payload.get("data") or []
        points = self._points(rows)
        cutoff = start + timedelta(hours=hours)
        return [p for p in points if p.start < cutoff]

    def history(self, hours: int = 168, region: Optional[str] = None) -> List[ForecastPoint]:
        """National only — the regional endpoints are forecast-only."""
        end = datetime.now(timezone.utc).replace(second=0, microsecond=0)
        end = end.replace(minute=(end.minute // 30) * 30)
        start = end - timedelta(hours=hours)
        payload = self._get(f"/intensity/{_iso_z(start)}/{_iso_z(end)}")
        return self._points(payload.get("data") or [], prefer_actual=True)
