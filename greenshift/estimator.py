"""Energy and CO2 estimation, following the Green Software Foundation SCI method.

Every number here is an estimate: GitHub does not expose runner location or
the grid intensity it draws on, and we do not meter the hardware.  Rather than
quote false precision we attach a +/-30% band to every figure and say so in the
UI, the PR body and the badge.
"""

from __future__ import annotations

from typing import Tuple

#: GitHub-hosted Linux runner (2 vCPU VM).  Documented assumption, not a
#: measurement -- override per job in .greenshift.yml.
DEFAULT_RUNNER_WATTS = 25.0

#: Power Usage Effectiveness: data-centre overhead (cooling, distribution).
DEFAULT_PUE = 1.2

#: Embodied carbon of a server, amortised across its service life.
DEFAULT_EMBODIED_KG = 1200.0
DEFAULT_LIFETIME_YEARS = 4.0

#: Our honest-uncertainty band.
DEFAULT_UNCERTAINTY = 0.30

SECONDS_PER_YEAR = 365.0 * 24.0 * 3600.0


def energy_kwh(duration_s: float, avg_power_watts: float, pue: float = DEFAULT_PUE) -> float:
    """Electricity drawn by a run, including data-centre overhead."""
    if duration_s < 0 or avg_power_watts < 0:
        raise ValueError("duration and power must be non-negative")
    return (avg_power_watts * pue * duration_s) / 3_600_000.0


def operational_g(energy_kwh_value: float, g_per_kwh: float) -> float:
    """Operational emissions: energy x grid carbon intensity."""
    return energy_kwh_value * g_per_kwh


def embodied_g(duration_s: float, embodied_kg_total: float = DEFAULT_EMBODIED_KG,
               lifetime_years: float = DEFAULT_LIFETIME_YEARS, share: float = 1.0) -> float:
    """This run's slice of the hardware's manufacturing emissions."""
    if lifetime_years <= 0:
        return 0.0
    g_total = embodied_kg_total * 1000.0
    return g_total * (duration_s / (lifetime_years * SECONDS_PER_YEAR)) * share


def sci(operational: float, embodied: float, functional_units: int = 1) -> float:
    """SCI = (E x I + M) / R.  Here R = 1 run, so this is gCO2e per run."""
    if functional_units <= 0:
        raise ValueError("functional_units must be positive")
    return (operational + embodied) / functional_units


def with_uncertainty(g: float, pct: float = DEFAULT_UNCERTAINTY) -> Tuple[float, float]:
    """(low, high) band for a CO2 figure."""
    return (g * (1.0 - pct), g * (1.0 + pct))


def estimate_run(duration_s: float, avg_power_watts: float, g_per_kwh: float,
                 pue: float = DEFAULT_PUE, include_embodied: bool = True) -> dict:
    """One call that produces everything the ledger and UI need for a run."""
    kwh = energy_kwh(duration_s, avg_power_watts, pue)
    op = operational_g(kwh, g_per_kwh)
    emb = embodied_g(duration_s) if include_embodied else 0.0
    total = sci(op, emb)
    low, high = with_uncertainty(total)
    return {
        "energy_kwh": kwh,
        "operational_g": op,
        "embodied_g": emb,
        "g_co2": total,
        "g_co2_low": low,
        "g_co2_high": high,
    }


def format_with_range(g: float, pct: float = DEFAULT_UNCERTAINTY) -> str:
    """Render as the UI shows it, e.g. "~= 12 g (8-16 g)"."""
    low, high = with_uncertainty(g, pct)
    return f"~{g:.0f} g ({low:.0f}-{high:.0f} g)"
