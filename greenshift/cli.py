"""`greenshift` command line interface."""

from __future__ import annotations

import argparse
import logging
import sys
from datetime import datetime, timezone
from typing import List, Optional

from . import ledger
from .carbon import get_source
from .carbon.simulated import clear_spikes, inject_spike
from .config import load_config
from .estimator import format_with_range
from .models import Urgency
from .scheduler import cleanest_window, decide


def _setup_logging(verbose: bool = False) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(levelname)s %(name)s: %(message)s",
    )


def _fmt(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


# --------------------------------------------------------------------- commands

def cmd_forecast(args: argparse.Namespace) -> int:
    cfg = load_config()
    source = get_source(args.source or cfg.source, region=cfg.region)
    points = source.forecast(hours=args.hours, region=cfg.region)
    if not points:
        print("No forecast data available.")
        return 1

    current = source.current(region=cfg.region)
    print(f"Source: {source.name}  ({source.signal_type.value} signal)"
          f"{'  region ' + str(cfg.region) if cfg.region else ''}")
    print(f"Now:    {current.g_per_kwh:.0f} gCO2/kWh\n")
    print(f"{'Start (UTC)':<18}{'gCO2/kWh':>10}   ")
    print("-" * 46)
    for p in points[: args.hours * 2]:
        bar = "#" * int(p.g_per_kwh / 15)
        print(f"{p.start.strftime('%m-%d %H:%M'):<18}{p.g_per_kwh:>10.0f}   {bar}")

    best_start, best_avg = cleanest_window(points, args.window,
                                           now=datetime.now(timezone.utc))
    if best_start:
        print(f"\nCleanest {args.window}-min window: {_fmt(best_start)} "
              f"at {best_avg:.0f} gCO2/kWh "
              f"({(1 - best_avg / current.g_per_kwh) * 100:.0f}% below now)")
    return 0


def cmd_decide(args: argparse.Namespace) -> int:
    cfg = load_config()
    job = cfg.job(args.job)
    source = get_source(args.source or cfg.source, region=cfg.region)
    points = source.forecast(hours=48, region=cfg.region or job.region)
    decision = decide(job, points, datetime.now(timezone.utc),
                      min_saving_pct=cfg.min_saving_pct)
    decision.signal_type = source.signal_type

    print(f"Job:        {job.name}  ({job.urgency.value}, {job.duration_minutes} min, "
          f"{job.avg_power_watts:.0f} W)")
    if job.deadline:
        print(f"Deadline:   {_fmt(job.deadline)}")
    print(f"Source:     {source.name} ({source.signal_type.value} signal)")
    print(f"Decision:   {'RUN NOW' if decision.run_now else 'SCHEDULE ' + _fmt(decision.start_at)}")
    print(f"Reason:     {decision.reason}")
    print(f"Baseline:   {format_with_range(decision.expected_g_now)} (start immediately)")
    print(f"Chosen:     {format_with_range(decision.expected_g_best)}")
    print(f"Saving:     {decision.saving_pct:.0f}%")
    if args.save:
        from .github.dispatcher import schedule

        schedule(job, decision)
        print("Saved to ledger.")
    return 0


def cmd_schedule(args: argparse.Namespace) -> int:
    args.save = True
    return cmd_decide(args)


def cmd_run_due(args: argparse.Namespace) -> int:
    from .runner import run_due

    cfg = load_config()
    names = run_due(cfg)
    print(f"Dispatched {len(names)} job(s): {', '.join(names) if names else '(none due)'}")
    return 0


def cmd_train(args: argparse.Namespace) -> int:
    from .trainer.pausable import DEFAULT_CHECKPOINT, train

    cfg = load_config()
    source = get_source(args.source or "sim", region=cfg.region)
    job = None
    decision = None
    try:
        job = cfg.job(args.job)
    except KeyError:
        pass
    if job is not None:
        points = source.forecast(hours=48, region=cfg.region)
        decision = decide(job, points, datetime.now(timezone.utc),
                          min_saving_pct=cfg.min_saving_pct)

    if args.fresh:
        from pathlib import Path

        Path(args.checkpoint).unlink(missing_ok=True)

    print(f"Training {args.epochs} epochs (source={source.name}); "
          f"checkpoint={args.checkpoint}")
    result = train(
        total_epochs=args.epochs,
        checkpoint_path=args.checkpoint,
        source=source,
        job=job,
        decision=decision,
        epoch_seconds=args.epoch_seconds,
        pause_poll_seconds=args.poll_seconds,
        max_wait_seconds=args.max_wait,
    )
    print(f"\nDone. accuracy={result['accuracy']:.3f} "
          f"pauses={result['pauses']} "
          f"energy={result['energy_kwh']*1000:.3f} Wh "
          f"CO2={format_with_range(result['g_co2'])} "
          f"(without pausing: {format_with_range(result['baseline_g_co2'])})")
    if result["resumed_from"]:
        print(f"Resumed from epoch {result['resumed_from']}.")
    return 0


def cmd_spike(args: argparse.Namespace) -> int:
    if args.clear:
        clear_spikes()
        print("Cleared all simulated spikes.")
        return 0
    spike = inject_spike(minutes=args.minutes, g_per_kwh=args.g)
    ledger.log_event("spike_injected", None, f"{args.g:.0f} g/kWh for {args.minutes} min")
    print(f"Injected {args.g:.0f} gCO2/kWh from {spike['start']} to {spike['end']} "
          f"(simulated source only).")
    return 0


def cmd_propose_pr(args: argparse.Namespace) -> int:
    from .github.pr_bot import propose

    cfg = load_config()
    source = get_source(args.source or cfg.source, region=cfg.region)
    repo = args.repo
    if not repo:
        import os

        repo = os.environ.get("GITHUB_REPO", "")
    if not repo:
        print("No repo given. Use --repo owner/name or set GITHUB_REPO.", file=sys.stderr)
        return 2

    url = propose(
        repo=repo,
        workflow_path=args.workflow,
        source=source,
        duration_minutes=args.duration,
        avg_power_watts=args.watts,
        min_saving_pct=cfg.min_saving_pct,
        base=args.base,
        dry_run=args.dry_run,
    )
    if url:
        print(f"Opened PR: {url}")
        return 0
    print("No PR opened (saving below threshold, no cron line, or dry run).")
    return 0


def cmd_report(args: argparse.Namespace) -> int:
    t = ledger.totals()
    print("GreenShift savings ledger")
    print("-" * 42)
    print(f"Runs recorded:        {t['runs']}")
    print(f"Energy:               {t['energy_kwh']*1000:.2f} Wh")
    print(f"Actual CO2:           {format_with_range(t['g_actual'])}")
    print(f"Baseline CO2:         {format_with_range(t['g_baseline'])}")
    print(f"CO2 saved:            {format_with_range(t['g_saved'])}")
    print(f"Saved vs baseline:    {t['pct_saved']:.1f}%")
    print(f"Urgent jobs delayed:  {t['urgent_delay_minutes']:.0f} min   <- hard invariant")
    print(f"Pending scheduled:    {t['scheduled_pending']}")
    if args.events:
        print("\nRecent events:")
        for e in ledger.recent_events(20):
            print(f"  {e['created_at'][:19]}  {e['kind']:<24} "
                  f"{e['job_name'] or '':<16} {e['detail'] or ''}")
    return 0


def cmd_serve(args: argparse.Namespace) -> int:
    from .dashboard.app import create_app
    from .runner import serve_runner

    cfg = load_config()
    ledger.init_db()
    app = create_app(cfg)
    if not args.no_runner:
        serve_runner(cfg, interval=15.0 if cfg.demo_mode else 60.0)
    print(f"GreenShift dashboard on http://127.0.0.1:{args.port}  "
          f"(source={cfg.source}, demo_mode={cfg.demo_mode})")
    app.run(host=args.host, port=args.port, debug=False, use_reloader=False)
    return 0


# ----------------------------------------------------------------------- parser

def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="greenshift",
        description="Carbon-aware compute: run flexible jobs when the grid is cleanest.",
    )
    p.add_argument("-v", "--verbose", action="store_true")
    sub = p.add_subparsers(dest="command", required=True)

    f = sub.add_parser("forecast", help="print the forecast and the cleanest window")
    f.add_argument("--source")
    f.add_argument("--hours", type=int, default=24)
    f.add_argument("--window", type=int, default=60, help="window length in minutes")
    f.set_defaults(func=cmd_forecast)

    d = sub.add_parser("decide", help="decide when a job should run")
    d.add_argument("job")
    d.add_argument("--source")
    d.add_argument("--save", action="store_true", help="persist the decision")
    d.set_defaults(func=cmd_decide)

    s = sub.add_parser("schedule", help="decide and save to the ledger")
    s.add_argument("job")
    s.add_argument("--source")
    s.set_defaults(func=cmd_schedule)

    r = sub.add_parser("run-due", help="dispatch any scheduled job that is due")
    r.set_defaults(func=cmd_run_due)

    t = sub.add_parser("train", help="run the pausable training job")
    t.add_argument("--epochs", type=int, default=30)
    t.add_argument("--source", default="sim")
    t.add_argument("--job", default="model-training")
    t.add_argument("--checkpoint", default=".greenshift/checkpoint.npz")
    t.add_argument("--epoch-seconds", type=float, default=1.0,
                   help="artificial per-epoch delay so the demo is visible")
    t.add_argument("--poll-seconds", type=float, default=5.0)
    t.add_argument("--max-wait", type=float, default=600.0,
                   help="cap on a single pause, in seconds")
    t.add_argument("--fresh", action="store_true", help="delete any existing checkpoint")
    t.set_defaults(func=cmd_train)

    sp = sub.add_parser("spike", help="inject a simulated carbon spike")
    sp.add_argument("--minutes", type=float, default=1.0)
    sp.add_argument("--g", type=float, default=600.0)
    sp.add_argument("--clear", action="store_true")
    sp.set_defaults(func=cmd_spike)

    pr = sub.add_parser("propose-pr", help="open a PR moving a workflow's cron")
    pr.add_argument("--workflow", default=".github/workflows/nightly-tests.yml")
    pr.add_argument("--repo")
    pr.add_argument("--base", default="main")
    pr.add_argument("--source")
    pr.add_argument("--duration", type=int, default=40)
    pr.add_argument("--watts", type=float, default=25.0)
    pr.add_argument("--dry-run", action="store_true")
    pr.set_defaults(func=cmd_propose_pr)

    rep = sub.add_parser("report", help="print ledger totals")
    rep.add_argument("--events", action="store_true")
    rep.set_defaults(func=cmd_report)

    sv = sub.add_parser("serve", help="dashboard + background runner loop")
    sv.add_argument("--port", type=int, default=8050)  # 5000 is taken by macOS AirPlay
    sv.add_argument("--host", default="127.0.0.1")
    sv.add_argument("--no-runner", action="store_true")
    sv.set_defaults(func=cmd_serve)

    return p


def main(argv: Optional[List[str]] = None) -> int:
    args = build_parser().parse_args(argv)
    _setup_logging(args.verbose)
    try:
        return int(args.func(args) or 0)
    except KeyError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("\ninterrupted")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
