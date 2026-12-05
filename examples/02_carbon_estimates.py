"""Example 2 -- How much CO2 does a job emit, and what does shifting save?

Run:  python examples/02_carbon_estimates.py

Uses the estimator (Green Software Foundation SCI method) on five realistic
workloads, from a 6-minute CI run to a 12-hour multi-GPU training job.
Every figure carries the +/-30% band GreenShift always reports.
"""

from __future__ import annotations

import _common as ex  # must be first: isolates state

from greenshift.carbon.watttime import LBS_PER_MWH_TO_G_PER_KWH
from greenshift.estimator import (DEFAULT_PUE, embodied_g, energy_kwh, estimate_run,
                                  format_with_range, operational_g)

PEAK = 335.0   # g/kWh, evening peak in the example grid
CLEAN = 112.0  # g/kWh, the 03:00 overnight trough

WORKLOADS = [
    # name, minutes, watts
    ("PR checks (2-vCPU runner)",        6,    25),
    ("Nightly test suite",              40,    25),
    ("Nightly database backup",         90,    60),
    ("Fine-tune on 1 GPU",             240,   400),
    ("Training run on 8 GPUs",         720,  3200),
]


def main() -> None:
    ex.banner("Example 2: CO2 per run, at peak vs. overnight")

    ex.section("The formula (SCI = (E x I + M) / R, R = 1 run)")
    print(f"  E  energy    = watts x PUE ({DEFAULT_PUE}) x hours / 1000   (kWh)")
    print(f"  I  intensity = grid gCO2/kWh at the time the job runs")
    print(f"  M  embodied  = 1,200 kg server / 4-year life x this run's share of time")
    print(f"  Every result is shown as ~value (low-high), a +/-30% band.")

    ex.section(f"Five workloads at {PEAK:.0f} g/kWh (peak) vs {CLEAN:.0f} g/kWh (03:00)")
    print(f"  {'Workload':<28}{'Energy':>12}  {'At peak':<26}{'At 03:00':<24}{'Saved':>6}")
    for name, minutes, watts in WORKLOADS:
        peak = estimate_run(minutes * 60, watts, PEAK, include_embodied=False)
        clean = estimate_run(minutes * 60, watts, CLEAN, include_embodied=False)
        saved = (1 - clean["g_co2"] / peak["g_co2"]) * 100
        print(f"  {name:<28}{peak['energy_kwh']:>8.3f} kWh  "
              f"{format_with_range(peak['g_co2']):<26}{format_with_range(clean['g_co2']):<24}"
              f"{saved:>5.0f}%")
    print("  (operational only; the % saved is the same for every job -- it is the")
    print("   ratio of the two grid intensities. What differs is the absolute grams.)")

    ex.section("Embodied carbon: why shifting is not the whole story for short jobs")
    print(f"  {'Workload':<28}{'Operational':>12}{'Embodied':>11}{'Embodied share':>16}")
    for name, minutes, watts in WORKLOADS:
        op = operational_g(energy_kwh(minutes * 60, watts), PEAK)
        emb = embodied_g(minutes * 60)
        print(f"  {name:<28}{op:>10.1f} g{emb:>9.1f} g{emb / (op + emb) * 100:>15.0f}%")
    print("  Embodied carbon (making the hardware) does not depend on *when* a job")
    print("  runs, so time-shifting cannot reduce it. For a small CI runner it is most")
    print("  of the footprint at share=1.0 -- which is why GreenShift reports it")
    print("  separately and also targets big AI jobs, where operational dominates.")

    ex.section("One job, a whole year")
    name, minutes, watts = WORKLOADS[1]
    per_run = (estimate_run(minutes * 60, watts, PEAK, include_embodied=False)["g_co2"]
               - estimate_run(minutes * 60, watts, CLEAN, include_embodied=False)["g_co2"])
    print(f"  {name}: {per_run:.1f} g saved per run")
    print(f"    x 365 nights                 = {per_run * 365 / 1000:6.1f} kg CO2 / year")
    print(f"    x 100 repos in a company     = {per_run * 365 * 100 / 1000:6.0f} kg CO2 / year")
    name, minutes, watts = WORKLOADS[4]
    per_run = (estimate_run(minutes * 60, watts, PEAK, include_embodied=False)["g_co2"]
               - estimate_run(minutes * 60, watts, CLEAN, include_embodied=False)["g_co2"])
    print(f"  {name}: {per_run / 1000:.1f} kg saved per run")
    print(f"    x 1 run a week               = {per_run * 52 / 1000:6.0f} kg CO2 / year")
    print("  One big training job per week saves more than a hundred repos of nightly")
    print("  tests -- the reason GreenShift's pausable trainer exists.")

    ex.section("Units: marginal signals from WattTime come in lbs/MWh")
    for lbs in (500, 900, 1400):
        print(f"  {lbs:>5} lbs/MWh x {LBS_PER_MWH_TO_G_PER_KWH} = "
              f"{lbs * LBS_PER_MWH_TO_G_PER_KWH:6.1f} gCO2/kWh")
    print("  Average (UK API) and marginal (WattTime) numbers measure different")
    print("  things, so every decision stores which signal_type it used.")


if __name__ == "__main__":
    main()
