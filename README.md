# 🌱 GreenShift

**Carbon-aware compute for AI and CI workloads — from measurement to action.**

GreenShift runs flexible computing jobs (nightly builds, backups, model training)
**when the power grid is cleanest**, **never delays urgent work**, and **proves how
much CO₂ it saved** against a run-immediately baseline.

> SDG 13.2 (climate action) · 9.4 (efficient infrastructure) · 12.6 (corporate sustainability reporting)

---

## Why

Data centres used ~1.5% of global electricity in 2024 (~415 TWh); the IEA expects
~945 TWh by 2030, with AI servers driving almost half of the growth. The grid is
cleaner at some hours than others, and a lot of compute — training, evals, nightly
tests, backups — does not care *when* it runs.

Existing tools either only **measure** (Eco CI, cloud dashboards) or **delay blindly**
with no deadlines, no support for long pausable AI jobs, and no honest baseline.
GreenShift closes the loop:

| Step | What it does |
|---|---|
| **Measure** | energy + CO₂ per run via the GSF **SCI** method, with a ±30% band and a labelled average/marginal signal |
| **Shift with deadlines** | `urgent` runs now, `deadline`/`flexible` run in the cleanest forecast window that still finishes in time |
| **Pause & resume** | long training checkpoints, pauses during a carbon spike, resumes after — never missing its deadline |
| **Act** | a bot opens a PR moving a workflow's `cron:` to the historically cleanest hour |
| **Verify** | savings vs. a run-immediately baseline, in a ledger, on the dashboard and in a badge |

Two hard invariants are enforced with assertions, not hope:
**urgent jobs are never delayed**, and **no job is ever scheduled past its deadline**.

---

## Quick start

```bash
python3.11 -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env          # optional: only needed for GitHub features

# Works immediately with no API key (UK Carbon Intensity API):
greenshift forecast --hours 12

# Fully offline (simulated grid) — good for flaky Wi-Fi:
export CARBON_SOURCE=sim
greenshift decide nightly-tests
greenshift serve             # dashboard on http://127.0.0.1:8050
```

Run the whole story end to end:

```bash
NONSTOP=1 ./scripts/demo.sh
```

Or explore one piece at a time with the worked examples in
[examples/](examples/README.md): scheduler scenarios, CO₂ estimates,
pause/resume, the PR bot and a simulated week of savings.

---

## Commands

| Command | What it does |
|---|---|
| `greenshift forecast [--source uk] [--hours 24] [--window 40]` | forecast table + cleanest window |
| `greenshift decide <job>` | print the decision and the reason |
| `greenshift schedule <job>` | decide and persist (the runner dispatches it) |
| `greenshift run-due` | one pass of the runner loop |
| `greenshift train --epochs 30 [--fresh]` | pausable, checkpointing trainer |
| `greenshift spike --minutes 1 --g 600 [--clear]` | inject a simulated carbon spike |
| `greenshift propose-pr --workflow .github/workflows/nightly-tests.yml` | open the cron-moving PR |
| `greenshift report [--events]` | ledger totals |
| `greenshift serve [--port 8050]` | dashboard + background runner loop |

---

## Carbon data sources

| Source | Key? | Forecast | Signal | Notes |
|---|---|---|---|---|
| `uk` **(default)** | no | 48h, 13+ regions | average | UK Carbon Intensity API — no credential to expire mid-demo |
| `watttime` | yes | yes | **marginal** | free plan is `CAISO_NORTH` only; lbs/MWh converted ×0.4536 |
| `electricitymaps` | yes | *naive* | average | free tier has no forecast; a same-hour-yesterday forecast is built and labelled as such |
| `sim` | no | deterministic | average | offline curve (cleanest ~2–4am) + injectable spikes |

**Any live source that fails falls back to `sim` with a warning — it never crashes.**
Average and marginal signals can disagree, so `signal_type` is stored and displayed
with every number.

---

## Configuration

Jobs live in [.greenshift.yml](.greenshift.yml); secrets only ever come from the
environment ([.env.example](.env.example)), so the job config is safe to commit.

```yaml
source: uk
region: 13            # 13 = London
min_saving_pct: 15    # don't delay a job for less than this
pue: 1.2

jobs:
  - name: pr-checks            # blocks a developer -> never delayed
    urgency: urgent
    duration_minutes: 6
    avg_power_watts: 25
    target: {type: github, repo: you/greenshift-demo, workflow: pr-checks.yml, ref: main}

  - name: model-training       # long, pausable, has a deadline
    urgency: deadline
    deadline: "tomorrow 08:00" # ISO8601, "tomorrow HH:MM", "+6h" or "90m"
    duration_minutes: 120
    avg_power_watts: 300
    pausable: true
    target: {type: local, command: "greenshift train --epochs 30"}
```

### GitHub setup

Copy [demo_repo_workflows/](demo_repo_workflows/) into a demo repo (they include
`workflow_dispatch`), then create a fine-grained PAT with **Actions: read & write**,
**Contents: read & write**, **Pull requests: read & write** and set `GITHUB_TOKEN`
and `GITHUB_REPO`.

GreenShift dispatches at the chosen time from *outside* CI rather than sleeping
inside a workflow: a `sleep` step would hold a runner for hours and burn the very
energy we are trying to save.

---

## How the scheduler decides

1. `urgent` → run now, full stop.
2. Latest possible start = `deadline − duration` (or `now + max_delay_hours − duration`).
   No slack → run now.
3. Score every 30-minute candidate start by the **time-weighted average** intensity
   over the whole run (partial slots weighted by minutes covered).
4. Lowest average wins; ties go to the earliest start.
5. Saving below `min_saving_pct` → run now; waiting has costs too.
6. A window the forecast does not fully cover is never chosen — no guessing.

While a pausable job runs, it pauses if the live intensity is ≥30% above its
reference window average **and** slack remains, and resumes when the grid recovers
or when slack runs out. **Deadline pressure always wins over carbon.**

---

## Honesty about the numbers

Every CO₂ figure is an **estimate with a ±30% band**. GitHub does not expose runner
location or real power draw, so we document the assumptions instead of implying
precision we don't have:

- 2-vCPU Linux runner ≈ **25 W** (configurable per job), **PUE 1.2**
- SCI = `(E × I + M) / R`, R = 1 run
- Embodied carbon: 1200 kg amortised over 4 years. At `share=1.0` this *dominates*
  short CI runs — a real result, not a rounding error. Lower `share` for shared runners.
- Savings are measured against the emissions the same job would have had **starting
  immediately**, not against an idealised baseline.

Time-shifting gains are real but bounded ([Sukprasert et al.](https://arxiv.org/abs/2306.06502)),
which is why GreenShift also targets waste and long AI jobs rather than claiming
shifting alone solves this.

---

## Tests

```bash
pytest -q      # 190 tests, no network required
```

Acceptance criteria, each covered by tests:

| # | Criterion | Where |
|---|---|---|
| A1 | urgent jobs always `run_now` | `test_scheduler.py` |
| A2 | no decision ever ends past its deadline | `test_scheduler.py` |
| A3 | saving < `min_saving_pct` → run now | `test_scheduler.py` |
| A4 | chosen window has the lowest time-weighted average | `test_scheduler.py` |
| A5 | WattTime lbs/MWh → g/kWh (×0.4536) | `test_sources.py` |
| A6 | live-source failure falls back to `sim` | `test_sources.py` |
| A7 | trainer resumes from the last epoch; atomic checkpoints | `test_trainer.py` |
| A8 | PR bot changes only the cron hour, rest byte-identical | `test_pr_bot.py` |
| A9 | dashboard routes render and degrade gracefully | `test_config_dashboard.py` |
| A10 | `urgent_delay_minutes == 0` | `test_estimator.py` |

All HTTP is mocked and API fixtures live in `tests/fixtures/`, so the suite passes
with Wi-Fi off.

---

## Layout

```
greenshift/
├── models.py          # ForecastPoint, Job, Decision, RunRecord (tz-aware UTC)
├── config.py          # .env + .greenshift.yml
├── carbon/            # uk · watttime · electricitymaps · simulated + factory
├── scheduler.py       # cleanest-window logic, should_pause / should_resume
├── estimator.py       # kWh, SCI, uncertainty band
├── ledger.py          # SQLite: decisions, runs, events
├── github/            # client · dispatcher · pr_bot
├── trainer/           # numpy MLP + pausable checkpoint loop
├── runner.py          # background loop: due jobs -> dispatch
├── dashboard/         # Flask + Chart.js
└── cli.py
```

## Not in scope (yet)

Kubernetes/KEDA, cross-region placement, other CI platforms, hardware power
metering, accounts, production hosting.
# Greenshift_OpenAI
