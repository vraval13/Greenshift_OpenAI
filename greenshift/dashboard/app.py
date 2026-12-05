"""Flask dashboard + JSON API.

One screen that tells the whole story: what the grid is doing, what we decided
to do about it, and what it saved -- with the uncertainty on display rather
than hidden.
"""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, Optional

from flask import Flask, jsonify, render_template, request

from .. import ledger
from ..carbon import get_source
from ..carbon.simulated import SimulatedSource, inject_spike
from ..config import Config, load_config
from ..estimator import with_uncertainty
from ..github.dispatcher import schedule
from ..models import Urgency
from ..scheduler import cleanest_window, decide
from ..trainer.pausable import read_status

log = logging.getLogger("greenshift.dashboard")


def create_app(config: Optional[Config] = None) -> Flask:
    app = Flask(__name__)
    cfg = config or load_config()
    state: Dict[str, Any] = {"source": None}

    def source():
        """Lazily resolve the source once; falls back to sim inside get_source."""
        if state["source"] is None:
            state["source"] = get_source(cfg.source, region=cfg.region)
        return state["source"]

    # ------------------------------------------------------------------ page
    @app.get("/")
    def index():
        return render_template("index.html")

    # ------------------------------------------------------------------- API
    @app.get("/api/forecast")
    def api_forecast():
        src = source()
        try:
            points = src.forecast(hours=48, region=cfg.region)
            current = src.current(region=cfg.region)
        except Exception as exc:  # noqa: BLE001 - the demo must not 500
            log.error("Forecast failed (%s); using sim", exc)
            src = SimulatedSource()
            state["source"] = src
            points = src.forecast(hours=48)
            current = src.current()

        # Shade the window the longest flexible job would pick.
        longest = max((j.duration_minutes for j in cfg.jobs), default=60)
        best_start, best_avg = cleanest_window(points, longest,
                                               now=datetime.now(timezone.utc))
        return jsonify({
            "source": src.name,
            "signal_type": src.signal_type.value,
            "region": cfg.region,
            "current": current.to_dict(),
            "points": [p.to_dict() for p in points],
            "best_window": {
                "start": best_start.isoformat() if best_start else None,
                "end": ((best_start + timedelta(minutes=longest)).isoformat()
                        if best_start else None),
                "duration_minutes": longest,
                "avg_g_per_kwh": round(best_avg, 1) if best_avg else None,
            },
        })

    @app.get("/api/jobs")
    def api_jobs():
        latest = ledger.latest_decisions()
        out = []
        for job in cfg.jobs:
            row = latest.get(job.name)
            if row and row["status"] == "cancelled":
                row = None  # undecided: show the job as not decided
            out.append({
                **job.to_dict(),
                "decision": {
                    "run_now": bool(row["run_now"]),
                    "start_at": row["start_at"],
                    "saving_pct": round(float(row["saving_pct"]), 1),
                    "reason": row["reason"],
                    "signal_type": row["signal_type"],
                    "status": row["status"],
                    "expected_g_best": round(float(row["expected_g_best"]), 1),
                } if row else None,
            })
        return jsonify({"jobs": out, "min_saving_pct": cfg.min_saving_pct})

    @app.post("/api/decide/<job_name>")
    def api_decide(job_name: str):
        try:
            job = cfg.job(job_name)
        except KeyError as exc:
            return jsonify({"error": str(exc)}), 404
        src = source()
        points = src.forecast(hours=48, region=cfg.region or job.region)
        decision = decide(job, points, datetime.now(timezone.utc),
                          min_saving_pct=cfg.min_saving_pct)
        decision.signal_type = src.signal_type
        # schedule() records the decision AND logs it, so the event log shows it.
        decision_id = schedule(job, decision)
        payload = decision.to_dict()
        payload["decision_id"] = decision_id
        return jsonify(payload)

    @app.post("/api/undecide")
    @app.post("/api/undecide/<job_name>")
    def api_undecide(job_name: Optional[str] = None):
        if job_name is not None and job_name not in cfg.job_names:
            return jsonify({"error": f"No job named {job_name!r}"}), 404
        n = ledger.cancel_decisions(job_name)
        ledger.log_event("undecided", job_name,
                         f"{n} decision{'s' if n != 1 else ''} undone")
        return jsonify({"undone": n})

    @app.post("/api/spike")
    def api_spike():
        body = request.get_json(silent=True) or {}
        minutes = float(body.get("minutes", 1))
        g = float(body.get("g_per_kwh", 600))
        spike = inject_spike(minutes=minutes, g_per_kwh=g)
        ledger.log_event("spike_injected", None, f"{g:.0f} g/kWh for {minutes} min")
        # Spikes only affect the simulated grid. Never imply we changed the
        # real one -- that would be the dishonest version of this demo.
        on_sim = isinstance(source(), SimulatedSource)
        note = (f"Injected {g:.0f} gCO₂/kWh for {minutes:g} min into the simulated "
                "grid. A running trainer pauses within one epoch, then resumes."
                if on_sim else
                f"Injected {g:.0f} gCO₂/kWh into the simulated grid, but this "
                "dashboard is reading a live source, so the chart will not move. "
                "Set CARBON_SOURCE=sim to demo the spike.")
        return jsonify({"spike": spike, "applies_to_active_source": on_sim, "note": note})

    @app.get("/api/ledger")
    def api_ledger():
        t = ledger.totals()
        low, high = with_uncertainty(t["g_saved"])
        p = ledger.planned_totals(cfg.job_names, pue=cfg.pue)
        p_low, p_high = with_uncertainty(p["g_saved"])
        return jsonify({
            "totals": {**t, "g_saved_low": round(low, 2), "g_saved_high": round(high, 2)},
            "planned": {**p, "g_saved_low": round(p_low, 2),
                        "g_saved_high": round(p_high, 2)},
            "runs": ledger.recent_runs(15),
            "events": ledger.recent_events(25),
        })

    @app.get("/api/trainer")
    def api_trainer():
        return jsonify(read_status() or {"status": "idle"})

    @app.get("/badge.svg")
    def badge():
        t = ledger.totals()
        p = ledger.planned_totals(cfg.job_names, pue=cfg.pue)
        # Planned and verified side by side: the planned figure moves as soon
        # as jobs are scheduled; the verified one only once they have run.
        label = "CO₂ saved"
        value = f"{p['pct_saved']:.0f}% planned | {t['pct_saved']:.0f}% verified"
        colour = "#4c1" if max(p["pct_saved"], t["pct_saved"]) >= 15 else "#dfb317"
        lw, vw = 70, 8 + 7 * len(value)
        svg = f"""<svg xmlns="http://www.w3.org/2000/svg" width="{lw + vw}" height="20" role="img">
  <linearGradient id="s" x2="0" y2="100%"><stop offset="0" stop-color="#bbb" stop-opacity=".1"/><stop offset="1" stop-opacity=".1"/></linearGradient>
  <rect width="{lw}" height="20" fill="#555"/>
  <rect x="{lw}" width="{vw}" height="20" fill="{colour}"/>
  <rect width="{lw + vw}" height="20" fill="url(#s)"/>
  <g fill="#fff" text-anchor="middle" font-family="Verdana,sans-serif" font-size="11">
    <text x="{lw / 2}" y="14">{label}</text>
    <text x="{lw + vw / 2}" y="14">{value}</text>
  </g>
</svg>"""
        return svg, 200, {"Content-Type": "image/svg+xml", "Cache-Control": "no-cache"}

    return app
