"""The `CarbonSource` interface every data provider implements.

The scheduler only ever sees `list[ForecastPoint]`, so swapping UK data for
WattTime or Electricity Maps never touches scheduling logic.
"""

from __future__ import annotations

import logging
import time
from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Tuple

from ..models import ForecastPoint, SignalType

log = logging.getLogger("greenshift.carbon")


class CarbonSource(ABC):
    name: str = "base"
    signal_type: SignalType = SignalType.AVERAGE

    @abstractmethod
    def current(self, region: Optional[str] = None) -> ForecastPoint:
        """Carbon intensity right now."""

    @abstractmethod
    def forecast(self, hours: int = 48, region: Optional[str] = None) -> List[ForecastPoint]:
        """Forward-looking intensity, ordered by start time."""

    def history(self, hours: int = 168, region: Optional[str] = None) -> List[ForecastPoint]:
        """Past intensity.  Used by the PR bot to find the cleanest hour-of-day."""
        raise NotImplementedError(f"{self.name} does not provide history")


class TTLCache:
    """Tiny in-memory response cache.

    Free API tiers have rate limits and a dashboard polling every 5s would
    burn through them; 5 minutes of staleness is irrelevant for 30-min slots.
    """

    def __init__(self, ttl_seconds: float = 300.0) -> None:
        self.ttl = ttl_seconds
        self._store: Dict[str, Tuple[float, Any]] = {}

    def get(self, key: str) -> Optional[Any]:
        hit = self._store.get(key)
        if hit is None:
            return None
        stamp, value = hit
        if time.time() - stamp > self.ttl:
            del self._store[key]
            return None
        return value

    def set(self, key: str, value: Any) -> None:
        self._store[key] = (time.time(), value)

    def clear(self) -> None:
        self._store.clear()
