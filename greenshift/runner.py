"""Background loop: dispatch scheduled jobs when their chosen time arrives."""

from __future__ import annotations

import logging
import threading
import time
from datetime import datetime, timezone
from typing import List, Optional

from . import ledger
from .config import Config, load_config
from .github.client import GitHubClient
from .github.dispatcher import dispatch
from .models import Decision, SignalType

log = logging.getLogger("greenshift.runner")


def _decision_from_row(row: dict) -> Decision:
    return Decision(
        job_name=row["job_name"],
        run_now=bool(row["run_now"]),
        start_at=datetime.fromisoformat(row["start_at"]),
        expected_g_now=float(row["expected_g_now"]),
        expected_g_best=float(row["expected_g_best"]),
        saving_pct=float(row["saving_pct"]),
        reason=row["reason"],
        signal_type=SignalType(row["signal_type"]),
        window_avg_g=float(row["window_avg_g"] or 0.0),
    )


def run_due(config: Optional[Config] = None, client: Optional[GitHubClient] = None,
            now: Optional[datetime] = None) -> List[str]:
    """One pass: dispatch every scheduled job that is now due.

    Returns the names of the jobs dispatched.  Safe to call repeatedly --
    each decision is marked `dispatched` so it never fires twice.
    """
    config = config or load_config()
    now = now or datetime.now(timezone.utc)
    dispatched: List[str] = []

    for row in ledger.due_decisions(now=now):
        try:
            job = config.job(row["job_name"])
        except KeyError:
            log.warning("Decision %s references unknown job %r; skipping",
                        row["id"], row["job_name"])
            ledger.mark_decision(int(row["id"]), "orphaned")
            continue

        decision = _decision_from_row(row)
        if (job.target or {}).get("type") != "github":
            # Local jobs (e.g. the trainer) are started by the operator, not us.
            ledger.mark_decision(int(row["id"]), "due_local")
            ledger.log_event("due_local", job.name, "local target is due to run")
            continue

        run_id = dispatch(job, decision, client=client, pue=config.pue,
                          decision_id=int(row["id"]), now=now)
        if run_id is not None:
            dispatched.append(job.name)
            log.info("Dispatched %s (%s)", job.name, decision.reason)
    return dispatched


class RunnerThread(threading.Thread):
    """Checks for due jobs every `interval` seconds alongside the dashboard."""

    def __init__(self, config: Optional[Config] = None, interval: float = 60.0) -> None:
        super().__init__(name="greenshift-runner", daemon=True)
        self.config = config
        self.interval = interval
        self._stop = threading.Event()

    def stop(self) -> None:
        self._stop.set()

    def run(self) -> None:
        log.info("Runner loop started (every %.0fs)", self.interval)
        while not self._stop.is_set():
            try:
                run_due(self.config)
            except Exception as exc:  # noqa: BLE001 - a bad pass must not kill the loop
                log.error("Runner pass failed: %s", exc)
            self._stop.wait(self.interval)


def serve_runner(config: Optional[Config] = None, interval: float = 60.0) -> RunnerThread:
    thread = RunnerThread(config=config, interval=interval)
    thread.start()
    return thread
