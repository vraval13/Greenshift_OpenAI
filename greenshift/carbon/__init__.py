"""Carbon source factory.

Hard rule: a live source that fails must never crash the demo.  `get_source`
probes the chosen source once and silently degrades to `sim` with a warning.
"""

from __future__ import annotations

import logging
import os
from typing import Optional

from .base import CarbonSource
from .simulated import SimulatedSource

log = logging.getLogger("greenshift.carbon")

__all__ = ["CarbonSource", "SimulatedSource", "get_source", "build_source"]


def build_source(name: str, region: Optional[str] = None) -> CarbonSource:
    """Construct a source without probing it.  Raises on an unknown name."""
    key = (name or "uk").strip().lower()
    if key == "sim":
        return SimulatedSource()
    if key == "uk":
        from .uk import UKCarbonIntensitySource

        return UKCarbonIntensitySource(region=region)
    if key == "watttime":
        from .watttime import WattTimeSource

        return WattTimeSource(region=region)
    if key in ("electricitymaps", "em"):
        from .electricitymaps import ElectricityMapsSource

        return ElectricityMapsSource(region=region)
    raise ValueError(f"Unknown carbon source: {name!r}")


def get_source(name: Optional[str] = None, region: Optional[str] = None,
               probe: bool = True) -> CarbonSource:
    """Return a working CarbonSource, falling back to `sim` on any failure."""
    name = name or os.environ.get("CARBON_SOURCE", "uk")
    try:
        source = build_source(name, region=region)
    except Exception as exc:  # noqa: BLE001
        log.warning("Could not build carbon source %r (%s); falling back to sim", name, exc)
        return SimulatedSource()

    if isinstance(source, SimulatedSource) or not probe:
        return source

    try:
        # One cheap call proves credentials, network and response shape.
        if not source.forecast(hours=2, region=region):
            raise RuntimeError("empty forecast")
        return source
    except Exception as exc:  # noqa: BLE001
        log.warning("Carbon source %r unavailable (%s); falling back to sim", source.name, exc)
        return SimulatedSource()
