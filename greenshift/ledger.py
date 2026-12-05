"""SQLite savings ledger.

The ledger is what turns a claim into evidence: every decision, run and
pause/resume event is recorded with its baseline, so savings are reported
*against what would have happened* rather than asserted.
"""

from __future__ import annotations

import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from .models import Decision, Urgency

DB_PATH = Path(os.environ.get("GREENSHIFT_DB", ".greenshift/ledger.db"))

SCHEMA = """
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_name TEXT NOT NULL,
    created_at TEXT NOT NULL,
    run_now INTEGER NOT NULL,
    start_at TEXT NOT NULL,
    expected_g_now REAL NOT NULL,
    expected_g_best REAL NOT NULL,
    saving_pct REAL NOT NULL,
    reason TEXT NOT NULL,
    signal_type TEXT NOT NULL,
    window_avg_g REAL NOT NULL DEFAULT 0,
    urgency TEXT NOT NULL DEFAULT 'flexible',
    status TEXT NOT NULL DEFAULT 'scheduled'
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_name TEXT NOT NULL,
    started_at TEXT NOT NULL,
    ended_at TEXT,
    energy_kwh REAL NOT NULL DEFAULT 0,
    g_co2 REAL NOT NULL DEFAULT 0,
    baseline_g_co2 REAL NOT NULL DEFAULT 0,
    g_co2_low REAL NOT NULL DEFAULT 0,
    g_co2_high REAL NOT NULL DEFAULT 0,
    status TEXT NOT NULL,
    urgency TEXT NOT NULL DEFAULT 'flexible',
    delay_minutes REAL NOT NULL DEFAULT 0,
    decision_id INTEGER
);
CREATE TABLE IF NOT EXISTS events (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    job_name TEXT,
    created_at TEXT NOT NULL,
    kind TEXT NOT NULL,
    detail TEXT
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


@contextmanager
def connect(path: Optional[Path] = None) -> Iterator[sqlite3.Connection]:
    db = Path(path or os.environ.get("GREENSHIFT_DB", DB_PATH))
    db.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db))
    conn.row_factory = sqlite3.Row
    try:
        conn.executescript(SCHEMA)
        yield conn
        conn.commit()
    finally:
        conn.close()


def init_db(path: Optional[Path] = None) -> None:
    with connect(path):
        pass


def record_decision(decision: Decision, urgency: Urgency = Urgency.FLEXIBLE,
                    path: Optional[Path] = None) -> int:
    status = "run_now" if decision.run_now else "scheduled"
    with connect(path) as conn:
        cur = conn.execute(
            """INSERT INTO decisions (job_name, created_at, run_now, start_at,
                   expected_g_now, expected_g_best, saving_pct, reason,
                   signal_type, window_avg_g, urgency, status)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)""",
            (decision.job_name, _now(), int(decision.run_now),
             decision.start_at.isoformat(), decision.expected_g_now,
             decision.expected_g_best, decision.saving_pct, decision.reason,
             decision.signal_type.value, decision.window_avg_g,
             urgency.value if isinstance(urgency, Urgency) else str(urgency), status),
        )
        return int(cur.lastrowid)


def due_decisions(now: Optional[datetime] = None, path: Optional[Path] = None) -> List[dict]:
    """Scheduled decisions whose start time has arrived."""
    now = now or datetime.now(timezone.utc)
    with connect(path) as conn:
        rows = conn.execute(
            "SELECT * FROM decisions WHERE status='scheduled' AND run_now=0 ORDER BY start_at"
        ).fetchall()
    return [dict(r) for r in rows
            if datetime.fromisoformat(r["start_at"]) <= now]


def mark_decision(decision_id: int, status: str, path: Optional[Path] = None) -> None:
    with connect(path) as conn:
        conn.execute("UPDATE decisions SET status=? WHERE id=?", (status, decision_id))


def latest_decisions(path: Optional[Path] = None) -> Dict[str, dict]:
    """Most recent decision per job, for the dashboard jobs table."""
    with connect(path) as conn:
        rows = conn.execute("SELECT * FROM decisions ORDER BY id DESC").fetchall()
    out: Dict[str, dict] = {}
    for row in rows:
        out.setdefault(row["job_name"], dict(row))
    return out


def start_run(job_name: str, urgency: Urgency = Urgency.FLEXIBLE,
              baseline_g_co2: float = 0.0, delay_minutes: float = 0.0,
              decision_id: Optional[int] = None, status: str = "running",
              path: Optional[Path] = None) -> int:
    urgency_value = urgency.value if isinstance(urgency, Urgency) else str(urgency)
    # Invariant: urgent work is never delayed, so a non-zero delay here is a bug.
    assert not (urgency_value == Urgency.URGENT.value and delay_minutes > 0), (
        f"urgent job {job_name!r} was delayed by {delay_minutes} min"
    )
    with connect(path) as conn:
        cur = conn.execute(
            """INSERT INTO runs (job_name, started_at, status, urgency,
                   baseline_g_co2, delay_minutes, decision_id)
               VALUES (?,?,?,?,?,?,?)""",
            (job_name, _now(), status, urgency_value, baseline_g_co2,
             delay_minutes, decision_id),
        )
        return int(cur.lastrowid)


def finish_run(run_id: int, energy_kwh: float, g_co2: float, g_co2_low: float,
               g_co2_high: float, status: str = "done",
               baseline_g_co2: Optional[float] = None,
               path: Optional[Path] = None) -> None:
    """Close a run.  Pass `baseline_g_co2` when it is only known at the end
    (the pausable trainer learns what a pause avoided only after it happens)."""
    with connect(path) as conn:
        conn.execute(
            """UPDATE runs SET ended_at=?, energy_kwh=?, g_co2=?, g_co2_low=?,
                   g_co2_high=?, status=? WHERE id=?""",
            (_now(), energy_kwh, g_co2, g_co2_low, g_co2_high, status, run_id),
        )
        if baseline_g_co2 is not None:
            conn.execute("UPDATE runs SET baseline_g_co2=? WHERE id=?",
                         (baseline_g_co2, run_id))


def set_run_status(run_id: int, status: str, path: Optional[Path] = None) -> None:
    with connect(path) as conn:
        conn.execute("UPDATE runs SET status=? WHERE id=?", (status, run_id))


def log_event(kind: str, job_name: Optional[str] = None, detail: str = "",
              path: Optional[Path] = None) -> int:
    with connect(path) as conn:
        cur = conn.execute(
            "INSERT INTO events (job_name, created_at, kind, detail) VALUES (?,?,?,?)",
            (job_name, _now(), kind, detail),
        )
        return int(cur.lastrowid)


def recent_events(limit: int = 25, path: Optional[Path] = None) -> List[dict]:
    with connect(path) as conn:
        rows = conn.execute(
            "SELECT * FROM events ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def recent_runs(limit: int = 25, path: Optional[Path] = None) -> List[dict]:
    with connect(path) as conn:
        rows = conn.execute(
            "SELECT * FROM runs ORDER BY id DESC LIMIT ?", (limit,)
        ).fetchall()
    return [dict(r) for r in rows]


def totals(path: Optional[Path] = None) -> Dict[str, Any]:
    """Headline numbers for the dashboard and the `report` command."""
    with connect(path) as conn:
        row = conn.execute(
            """SELECT COUNT(*) AS runs,
                      COALESCE(SUM(g_co2),0) AS g_actual,
                      COALESCE(SUM(baseline_g_co2),0) AS g_baseline,
                      COALESCE(SUM(energy_kwh),0) AS energy_kwh,
                      COALESCE(SUM(CASE WHEN urgency='urgent' THEN delay_minutes ELSE 0 END),0)
                          AS urgent_delay_minutes
               FROM runs WHERE status IN ('done','running','paused')"""
        ).fetchone()
        pending = conn.execute(
            "SELECT COUNT(*) AS n FROM decisions WHERE status='scheduled' AND run_now=0"
        ).fetchone()["n"]

    g_actual = float(row["g_actual"])
    g_baseline = float(row["g_baseline"])
    g_saved = max(0.0, g_baseline - g_actual)
    pct = (g_saved / g_baseline * 100.0) if g_baseline > 0 else 0.0
    return {
        "runs": int(row["runs"]),
        "energy_kwh": round(float(row["energy_kwh"]), 6),
        "g_actual": round(g_actual, 2),
        "g_baseline": round(g_baseline, 2),
        "g_saved": round(g_saved, 2),
        "pct_saved": round(pct, 1),
        "urgent_delay_minutes": round(float(row["urgent_delay_minutes"]), 2),
        "scheduled_pending": int(pending),
    }


#: Decisions that have been made but not yet turned into a completed run.
PLANNED_STATUSES = ("scheduled", "run_now", "due_local")


def planned_totals(job_names: Optional[List[str]] = None, pue: float = 1.0,
                   path: Optional[Path] = None) -> Dict[str, Any]:
    """Expected savings from each job's latest decision that has not run yet.

    These are forecasts, not measurements, and are reported separately from
    `totals()`: a saving only counts as verified once the job actually runs.
    Only the latest decision per job counts, so pressing Decide twice does not
    double the figure.  Grams are electricity only (scaled by `pue`); embodied
    carbon is the same whenever a job runs, so it cannot change the saving.
    """
    rows = [r for name, r in latest_decisions(path).items()
            if r["status"] in PLANNED_STATUSES
            and (job_names is None or name in job_names)]
    g_baseline = sum(float(r["expected_g_now"]) for r in rows) * pue
    g_planned = sum(float(r["expected_g_best"]) for r in rows) * pue
    g_saved = max(0.0, g_baseline - g_planned)
    shifted = sum(1 for r in rows if not r["run_now"])
    return {
        "jobs": len(rows),
        "shifted": shifted,
        "run_now": len(rows) - shifted,
        "g_baseline": round(g_baseline, 2),
        "g_planned": round(g_planned, 2),
        "g_saved": round(g_saved, 2),
        "pct_saved": round(g_saved / g_baseline * 100.0, 1) if g_baseline > 0 else 0.0,
    }


def cancel_decisions(job_name: Optional[str] = None, path: Optional[Path] = None) -> int:
    """Undo pending decisions (all jobs, or one).  Returns how many were undone.

    Cancelled decisions are never dispatched (the runner only picks up
    'scheduled') and drop out of planned savings.  Completed runs are untouched.
    """
    placeholders = ",".join("?" for _ in PLANNED_STATUSES)
    sql = f"UPDATE decisions SET status='cancelled' WHERE status IN ({placeholders})"
    params: list = list(PLANNED_STATUSES)
    if job_name is not None:
        sql += " AND job_name=?"
        params.append(job_name)
    with connect(path) as conn:
        return conn.execute(sql, params).rowcount
