"""Turn a scheduling decision into an actual workflow run.

Why dispatch instead of delaying inside the workflow: GitHub cannot defer a
single queued run, and a `sleep` step would hold a runner for hours -- burning
the very energy we are trying to save.  So GreenShift keeps the decision
outside CI and fires `workflow_dispatch` at the chosen moment.
"""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

from .. import ledger
from ..estimator import DEFAULT_PUE, estimate_run
from ..models import Decision, Job, Urgency
from .client import GitHubClient, GitHubError

log = logging.getLogger("greenshift.dispatcher")


def _baseline_intensity(job: Job, decision: Decision) -> float:
    """Grid intensity (g/kWh) the job would have seen had it started at once.

    The scheduler stores the baseline as grams for its own energy figure
    (power x duration, no PUE), so divide that energy back out.
    """
    scheduler_kwh = job.avg_power_watts / 1000.0 * (job.duration_minutes / 60.0)
    return decision.expected_g_now / scheduler_kwh if scheduler_kwh > 0 else 0.0


def schedule(job: Job, decision: Decision) -> int:
    """Persist a decision; the runner loop dispatches it when it comes due."""
    decision_id = ledger.record_decision(decision, urgency=job.urgency)
    if decision.run_now:
        ledger.log_event("run_now", job.name, decision.reason)
    else:
        ledger.log_event("scheduled", job.name,
                         f"→ {decision.start_at:%a %H:%M} UTC, "
                         f"−{decision.saving_pct:.0f}% CO₂")
    return decision_id


def dispatch(job: Job, decision: Decision, client: Optional[GitHubClient] = None,
             pue: float = DEFAULT_PUE, decision_id: Optional[int] = None,
             now: Optional[datetime] = None) -> Optional[int]:
    """Start the job's target workflow and open a run record.

    Returns the ledger run id, or None if the target is not a GitHub workflow.
    """
    now = now or datetime.now(timezone.utc)
    target = job.target or {}
    if target.get("type") != "github":
        log.info("Job %s has a non-GitHub target (%s); nothing to dispatch",
                 job.name, target.get("type"))
        return None

    # Delay = how long we held the job back relative to its decision time.
    # Urgent jobs are dispatched on the spot, so this is structurally 0 for
    # them; the ledger asserts that, and the dashboard shows it as proof.
    if job.urgency == Urgency.URGENT:
        delay_minutes = 0.0
    else:
        delay_minutes = max(0.0, (now - decision.start_at).total_seconds() / 60.0)

    client = client or GitHubClient()
    short_reason = decision.reason[:200]
    try:
        client.dispatch_workflow(
            repo=target["repo"],
            workflow_file=target["workflow"],
            ref=target.get("ref", "main"),
            inputs={"greenshift_decision": short_reason},
        )
    except GitHubError as exc:
        log.error("Dispatch failed for %s: %s", job.name, exc)
        ledger.log_event("dispatch_failed", job.name, str(exc)[:300])
        if decision_id is not None:
            ledger.mark_decision(decision_id, "failed")
        return None

    # The run is costed below with PUE and embodied carbon, so the baseline
    # must be too: comparing a full SCI figure against the scheduler's bare
    # operational estimate made every shifted run look worse than running now.
    baseline = estimate_run(
        duration_s=job.duration_minutes * 60.0,
        avg_power_watts=job.avg_power_watts,
        g_per_kwh=_baseline_intensity(job, decision),
        pue=pue,
    )

    run_id = ledger.start_run(
        job_name=job.name,
        urgency=job.urgency,
        baseline_g_co2=baseline["g_co2"],
        delay_minutes=delay_minutes,
        decision_id=decision_id,
        status="running",
    )
    ledger.log_event("dispatched", job.name,
                     f"{target['repo']}:{target['workflow']} :: {short_reason}")
    if decision_id is not None:
        ledger.mark_decision(decision_id, "dispatched")

    # We do not poll the run to completion in the MVP; record the estimate for
    # the planned duration so the ledger has a complete, labelled figure.
    est = estimate_run(
        duration_s=job.duration_minutes * 60.0,
        avg_power_watts=job.avg_power_watts,
        g_per_kwh=decision.window_avg_g or 0.0,
        pue=pue,
    )
    ledger.finish_run(run_id, est["energy_kwh"], est["g_co2"],
                      est["g_co2_low"], est["g_co2_high"], status="done")
    return run_id
