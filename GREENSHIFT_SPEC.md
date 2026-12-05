# GreenShift — Build Spec & Action Plan

> **Purpose of this file:** a complete, self-contained spec you can drop into a repo and hand to Claude Code (or any developer) to implement the hackathon MVP step by step. Put it at the repo root as `SPEC.md`, and copy the "CLAUDE.md" section at the bottom into a `CLAUDE.md` file so Claude Code follows the rules on every turn.

---

## 0. TL;DR

**GreenShift** is a developer-first tool that runs flexible computing jobs (nightly builds, backups, AI training) **when the power grid is cleanest**, **never delays urgent work**, and **proves how much CO₂ it saved**.

The MVP has 6 parts:

1. **Carbon data client:** gets current and forecast grid carbon intensity (gCO₂/kWh).
2. **Scheduler:** picks the cleanest time window before each job's deadline.
3. **Estimator:** estimates energy (kWh) and CO₂ (g) for each job run.
4. **Pausable trainer:** a small ML training job that saves checkpoints, pauses during carbon spikes and resumes later.
5. **GitHub integration:** (a) starts workflows at the chosen time via `workflow_dispatch`; (b) a bot that opens a PR moving a nightly cron to a cleaner hour.
6. **Dashboard:** forecast chart, scheduled jobs, savings vs. baseline, and a "simulate carbon spike" button.

---

## 1. Problem statement (final)

**Title:** GreenShift: carbon-aware compute for AI and CI workloads, from measurement to action

**SDGs:** 13.2 (climate action), 9.4 (cleaner, more efficient industry and infrastructure), 12.6 (sustainability reporting by companies)

**Problem:**
Data centers used about 1.5% of global electricity in 2024 (~415 TWh). The IEA expects that to more than double to ~945 TWh by 2030, with AI servers driving almost half of the increase. The electricity grid is cleaner at some hours than others, and much computing work (model training, fine-tuning, evaluations, nightly builds, backups) is flexible about *when* it runs. Developers have no practical way to use that flexibility:

- Existing tools only **measure** (Eco CI, cloud dashboards) or **delay** jobs blindly (Jord, Capybara, Carbon Guard).
- No support for **deadlines**, so urgent work could get delayed.
- No support for **long AI jobs** that need to pause and resume.
- No **honest proof** of savings: numbers are estimates with no baseline and no error range.

**Solution (5 steps):**

1. **Measure:** energy and CO₂ for each job (operational plus optional embodied), using the GSF SCI (Software Carbon Intensity) method, with average and marginal figures where available and a clear uncertainty range.
2. **Reduce:** flag waste first (runs where nothing changed, missing caches).
3. **Shift with deadlines:** each job is tagged `urgent` / `deadline` / `flexible`. Urgent jobs run immediately. Others run in the cleanest forecast window before their deadline. Long AI training checkpoints, pauses during spikes, and resumes later.
4. **Act through pull requests:** a bot opens PRs that move scheduled workflows to historically cleaner hours, with the expected saving.
5. **Verify:** report savings against a "run immediately" baseline, as a README badge and on the dashboard.

**Success metrics:** gCO₂ per run vs. baseline; % of flexible compute shifted; **zero** added delay on urgent jobs; how many bot PRs are accepted.

---

## 2. Scope

### In scope (MVP, must work live)
- Carbon data from the **UK Carbon Intensity API** (free, no key, 48h regional forecast). This is the default.
- Optional adapters: **WattTime** (free plan = `CAISO_NORTH` only) and **Electricity Maps** (free tier = latest + history only, one zone, non-commercial).
- A **simulated** data source (deterministic daily curve + injectable spikes) for offline demos and tests.
- Deadline-aware scheduler.
- CO₂ estimator + savings ledger (SQLite).
- Pausable numpy training job with checkpoints.
- GitHub `workflow_dispatch` trigger.
- PR bot that rewrites a workflow's `cron:` line.
- Flask dashboard with Chart.js.
- CLI to run everything.

### Out of scope (put on the "future work" slide)
- Kubernetes / KEDA integration, choosing between cloud regions, multiple CI platforms, exact hardware power metering, mobile app, accounts and login, production hosting.

---

## 3. Key design decisions (why)

| Decision | Reason |
|---|---|
| Default data source = UK Carbon Intensity API | Free, no API key, 48h forecast, 13+ regions. Removes the biggest demo risk |
| Pluggable `CarbonSource` interface | Swap in Electricity Maps/WattTime later without touching the scheduler |
| Scheduler is plain math, not an LLM | Deterministic, explainable, testable. Don't add AI just for show |
| Delay = "don't start until the chosen time" | GitHub can't natively delay one run. A `sleep` step wastes runner minutes and energy |
| Pause/resume runs **outside** GitHub Actions | A running Actions job can't pause. A local Python process can checkpoint and stop cleanly |
| Report estimates with a range | GitHub doesn't expose runner location or grid intensity, so CO₂ per run is an estimate. Be honest |
| One signal type per decision, labeled | Average (UK API, Electricity Maps) and marginal (WattTime) can disagree. Always store `signal_type` |
| Python 3.11+, minimal deps | `requests`, `flask`, `numpy`, `pyyaml`, `pytest`. All common; no heavy installs |

---

## 4. Architecture

```
                   ┌──────────────────────────┐
                   │  Carbon sources          │
                   │  UK API | WattTime |     │
                   │  ElectricityMaps | Sim   │
                   └────────────┬─────────────┘
                                │ forecast: list[(time, gCO2/kWh)]
                                ▼
 .greenshift.yml ──► ┌──────────────────────┐      ┌──────────────────┐
 (job definitions)   │  Scheduler           │─────►│  Ledger (SQLite) │
                     │  pick cleanest window│      │  runs, savings   │
                     └──────┬───────────────┘      └────────┬─────────┘
                            │ decision                      │
          ┌─────────────────┼───────────────────┐           │
          ▼                 ▼                   ▼           ▼
 ┌────────────────┐ ┌──────────────────┐ ┌────────────┐ ┌──────────────┐
 │ GitHub         │ │ Pausable trainer │ │ PR bot     │ │ Dashboard    │
 │ dispatcher     │ │ (checkpoints,    │ │ (cron      │ │ Flask +      │
 │ workflow_      │ │  carbon watcher) │ │  rewrite)  │ │ Chart.js     │
 │ dispatch       │ └──────────────────┘ └────────────┘ └──────────────┘
 └────────────────┘
```

Runtime: one Python process (`greenshift serve`) runs the dashboard and a background loop that checks every minute for scheduled jobs that are due and dispatches them.

---

## 5. Repository layout

```
greenshift/
├── SPEC.md                      # this file
├── CLAUDE.md                    # rules for Claude Code (section 14)
├── README.md
├── pyproject.toml               # or requirements.txt
├── .env.example
├── .greenshift.yml              # example job config
├── greenshift/
│   ├── __init__.py
│   ├── config.py                # load .env + .greenshift.yml
│   ├── models.py                # dataclasses: ForecastPoint, Job, Decision, RunRecord
│   ├── carbon/
│   │   ├── __init__.py          # get_source(name) factory
│   │   ├── base.py              # CarbonSource ABC
│   │   ├── uk.py                # UK Carbon Intensity API
│   │   ├── watttime.py          # WattTime v3
│   │   ├── electricitymaps.py   # Electricity Maps v3
│   │   └── simulated.py         # offline curve + spikes
│   ├── scheduler.py             # cleanest-window logic
│   ├── estimator.py             # kWh + gCO2 + SCI
│   ├── ledger.py                # SQLite persistence
│   ├── github/
│   │   ├── __init__.py
│   │   ├── client.py            # thin REST wrapper (requests)
│   │   ├── dispatcher.py        # workflow_dispatch at chosen time
│   │   └── pr_bot.py            # cron rewrite → PR
│   ├── trainer/
│   │   ├── __init__.py
│   │   ├── model.py             # tiny numpy logistic regression / MLP
│   │   └── pausable.py          # checkpoint + carbon watcher loop
│   ├── runner.py                # background loop: due jobs → dispatch
│   ├── dashboard/
│   │   ├── app.py               # Flask routes + JSON API
│   │   ├── templates/index.html
│   │   └── static/app.js        # Chart.js from cdn.jsdelivr.net
│   └── cli.py                   # `greenshift ...` commands
├── demo_repo_workflows/         # workflows to copy into a demo GitHub repo
│   ├── nightly-tests.yml
│   └── greenshift-report.yml
├── scripts/
│   └── demo.sh                  # scripted end-to-end demo
└── tests/
    ├── test_scheduler.py
    ├── test_estimator.py
    ├── test_sources.py          # uses recorded JSON fixtures, no network
    ├── test_pr_bot.py
    ├── test_trainer.py
    └── fixtures/
        ├── uk_fw48h.json
        ├── watttime_forecast.json
        └── em_history.json
```

---

## 6. Data models (`greenshift/models.py`)

```python
from dataclasses import dataclass, field
from datetime import datetime
from enum import Enum

class Urgency(str, Enum):
    URGENT = "urgent"      # run now, never delay
    DEADLINE = "deadline"  # must finish before `deadline`
    FLEXIBLE = "flexible"  # anytime within `max_delay_hours` (default 24)

class SignalType(str, Enum):
    AVERAGE = "average"    # UK API, Electricity Maps
    MARGINAL = "marginal"  # WattTime MOER

@dataclass
class ForecastPoint:
    start: datetime        # timezone-aware UTC
    end: datetime
    g_per_kwh: float
    is_forecast: bool = True

@dataclass
class Job:
    name: str
    urgency: Urgency
    duration_minutes: int
    avg_power_watts: float          # estimated draw of the machine while running
    deadline: datetime | None = None
    max_delay_hours: int = 24
    pausable: bool = False
    target: dict = field(default_factory=dict)   # e.g. {"type": "github", "repo": "o/r", "workflow": "nightly-tests.yml", "ref": "main"}
    region: str | None = None       # source-specific region id

@dataclass
class Decision:
    job_name: str
    run_now: bool
    start_at: datetime
    expected_g_now: float           # gCO2 if started immediately (baseline)
    expected_g_best: float          # gCO2 at chosen start
    saving_pct: float
    reason: str                     # human-readable explanation, shown in UI/PR
    signal_type: SignalType

@dataclass
class RunRecord:
    job_name: str
    started_at: datetime
    ended_at: datetime | None
    energy_kwh: float
    g_co2: float
    baseline_g_co2: float
    g_co2_low: float                # uncertainty range
    g_co2_high: float
    status: str                     # scheduled | running | paused | done | failed
```

All datetimes are **timezone-aware UTC** internally. Convert to local time only in the UI.

---

## 7. Module specs

### 7.1 Carbon sources (`greenshift/carbon/`)

**Interface (`base.py`):**
```python
class CarbonSource(ABC):
    name: str
    signal_type: SignalType
    @abstractmethod
    def current(self, region: str | None = None) -> ForecastPoint: ...
    @abstractmethod
    def forecast(self, hours: int = 48, region: str | None = None) -> list[ForecastPoint]: ...
    def history(self, hours: int = 168, region: str | None = None) -> list[ForecastPoint]:
        raise NotImplementedError
```

**`uk.py`: UK Carbon Intensity API (default, no key)**
- Base URL: `https://api.carbonintensity.org.uk`
- National forecast: `GET /intensity/{from}/fw48h` where `{from}` = ISO8601 UTC like `2026-12-05T14:00Z`
  - Response: `{"data":[{"from":"...Z","to":"...Z","intensity":{"forecast":int,"actual":int|null,"index":"low"}}]}`
- Regional forecast: `GET /regional/intensity/{from}/fw48h/regionid/{id}` (id 1–17; e.g. 13 = London, 16 = Scotland, 17 = Wales)
  - Response: `{"data":{"regionid":13,"data":[{"from","to","intensity":{"forecast","index"},"generationmix":[...]}]}}`
- History: `GET /intensity/{from}/{to}` (national; regional data is forecast-only)
- 30-minute slots. `signal_type = AVERAGE`.
- Timeout 10s, 2 retries, cache responses for 5 minutes in memory.

**`watttime.py`: WattTime v3 (optional)**
- Login: `GET https://api.watttime.org/login` with HTTP basic auth (`WATTTIME_USER`, `WATTTIME_PASSWORD`) → `{"token": "..."}` (valid ~30 min; refresh on 401).
- Forecast: `GET https://api.watttime.org/v3/forecast?region=CAISO_NORTH&signal_type=co2_moer` with `Authorization: Bearer <token>` → `{"data":[{"point_time":"...","value":float}], "meta":{"units":"lbs_co2_per_mwh",...}}`
- **Convert lbs/MWh → g/kWh: multiply by 0.4536.**
- 5-minute points; aggregate into 30-min buckets for consistency.
- Free plan: **`CAISO_NORTH` only.** `signal_type = MARGINAL`.

**`electricitymaps.py`: Electricity Maps v3 (optional)**
- Base: `https://api.electricitymap.org/v3`, header `auth-token: <ELECTRICITYMAPS_TOKEN>`
- Free tier: `/carbon-intensity/latest?zone=XX`, `/carbon-intensity/history?zone=XX` (past 24h). **No forecast on free tier.**
- `forecast()` on free tier → build a **naive forecast**: for each future hour, use the value at the same hour from the last 24h of history (label `is_forecast=True`, reason "naive same-hour-yesterday forecast").
- `signal_type = AVERAGE`.

**`simulated.py`: offline/demo**
- Deterministic daily curve: `g = 250 + 120*sin(2π*(hour-14)/24) + noise(seed)`, cleanest ~2–4 am, dirtiest ~6–8 pm.
- `inject_spike(start, minutes, g_per_kwh)` adds a temporary high value (used by the dashboard "Simulate spike" button and the trainer demo).
- Spikes stored in a small JSON file (`.greenshift/spikes.json`) so the trainer process and dashboard see the same state.

**Factory (`__init__.py`):** `get_source(name: str) -> CarbonSource` reads `CARBON_SOURCE` env var (`uk` default, `watttime`, `electricitymaps`, `sim`). If the chosen live source fails, **fall back to `sim`** and log a warning (never crash the demo).

### 7.2 Scheduler (`greenshift/scheduler.py`)

```python
def decide(job: Job, forecast: list[ForecastPoint], now: datetime,
           min_saving_pct: float = 15.0) -> Decision: ...
```

**Algorithm:**
1. If `job.urgency == URGENT` → `run_now=True`, reason `"Urgent job: runs immediately."`
2. Latest allowed start:
   - DEADLINE: `latest = job.deadline - duration`
   - FLEXIBLE: `latest = now + max_delay_hours - duration`
   - If `latest <= now` → run now, reason `"No slack before deadline."`
3. Candidate starts: every 30 minutes from `now` to `latest` (snap to slot boundaries).
4. For each candidate, compute **time-weighted average** intensity over `[start, start+duration]` using forecast slots (partial overlaps weighted by minutes covered).
5. `best` = candidate with the lowest average. Ties → earliest.
6. `energy_kwh = avg_power_watts/1000 * duration_h`; `g_now = energy * avg(now)`, `g_best = energy * avg(best)`.
7. `saving_pct = (g_now - g_best) / g_now * 100`.
8. If `saving_pct < min_saving_pct` → run now (reason: `"Only X% saving; not worth waiting."`), else schedule at `best` (reason: `"Cleanest window 02:00–04:00 UTC (avg 255 g/kWh vs 410 now): −38% CO₂."`).
9. If forecast doesn't cover the whole window → only consider candidates fully covered; if none, run now.

**Pause rule for pausable jobs (`should_pause`):**
```python
def should_pause(current_g: float, window_avg_g: float, time_left_before_latest: timedelta,
                 spike_factor: float = 1.3) -> bool:
    # pause if current intensity is ≥30% above the planned window average
    # AND there is still slack before the deadline
```
`should_resume`: current intensity ≤ planned window average × 1.05, **or** we've hit the latest possible resume time (deadline − remaining work). **Never miss a deadline.**

### 7.3 Estimator (`greenshift/estimator.py`)

```python
def energy_kwh(duration_s: float, avg_power_watts: float, pue: float = 1.2) -> float
def operational_g(energy_kwh: float, g_per_kwh: float) -> float
def embodied_g(duration_s: float, embodied_kg_total: float = 1200.0,
               lifetime_years: float = 4.0, share: float = 1.0) -> float
def sci(operational: float, embodied: float, functional_units: int = 1) -> float  # gCO2 per run
def with_uncertainty(g: float, pct: float = 0.30) -> tuple[float, float]  # (low, high)
```
- Defaults for a GitHub-hosted Linux runner (2 vCPU VM): `avg_power_watts ≈ 25` (make configurable; document it as an assumption).
- **SCI** = `(E × I + M) / R` where E = energy, I = carbon intensity, M = embodied share, R = functional unit (1 run).
- Always return a ±30% range and show it in the UI as "≈ 12 g (8–16 g)".

### 7.4 Ledger (`greenshift/ledger.py`)
- SQLite file `.greenshift/ledger.db`.
- Tables: `decisions`, `runs`, `events` (pause/resume/spike).
- Functions: `record_decision`, `start_run`, `finish_run`, `log_event`, `totals()` → `{runs, g_saved, pct_saved, urgent_delay_minutes}`.
- `urgent_delay_minutes` must always be 0; show it on the dashboard as proof.

### 7.5 GitHub client (`greenshift/github/client.py`)
- Uses `requests`, header `Authorization: Bearer <GITHUB_TOKEN>`, `Accept: application/vnd.github+json`, `X-GitHub-Api-Version: 2022-11-28`.
- Token: fine-grained PAT on the demo repo with **Actions: read & write**, **Contents: read & write**, **Pull requests: read & write**.
- Methods:
  - `dispatch_workflow(repo, workflow_file, ref="main", inputs=None)` → `POST /repos/{owner}/{repo}/actions/workflows/{workflow_file}/dispatches` with `{"ref": ref, "inputs": {...}}` (expects 204)
  - `get_file(repo, path, ref)` → `GET /repos/{o}/{r}/contents/{path}?ref=` (base64 content + sha)
  - `create_branch(repo, new_branch, from_ref)` → `GET /git/ref/heads/{from}` then `POST /git/refs`
  - `update_file(repo, path, content, sha, branch, message)` → `PUT /contents/{path}`
  - `open_pr(repo, head, base, title, body)` → `POST /pulls`
  - `list_runs(repo, workflow_file)` → `GET /actions/workflows/{file}/runs` (to read durations for the estimator)

### 7.6 Dispatcher (`greenshift/github/dispatcher.py`)
- `schedule(job, decision)` → writes to ledger with status `scheduled`.
- `runner.py` loop (every 60s): find scheduled jobs where `start_at <= now` → call `dispatch_workflow` → status `running`.
- Workflows must include `on: workflow_dispatch` (see `demo_repo_workflows/`).
- Pass `inputs: {"greenshift_decision": "<short reason>"}` so the run shows why it started then.

### 7.7 PR bot (`greenshift/github/pr_bot.py`)
**Goal:** move a scheduled workflow's cron to the historically cleanest hour.

```python
def find_cron_lines(yaml_text: str) -> list[str]                 # e.g. ["0 18 * * *"]
def best_hour_utc(history: list[ForecastPoint], duration_minutes: int) -> tuple[int, float, float]
    # returns (hour, avg_g_at_best, avg_g_at_current) using 7-day history averaged by hour-of-day
def rewrite_cron(yaml_text: str, old: str, new_hour: int) -> str  # keep minute/day fields, replace hour
def propose(repo: str, workflow_path: str, source: CarbonSource) -> str  # returns PR URL
```
- **GitHub cron is in UTC.** Say so in the PR body.
- Edit with text replacement on the exact `cron:` line (don't re-dump YAML; that would lose comments and formatting).
- PR title: `🌱 GreenShift: move nightly-tests to 02:00 UTC (−38% CO₂)`
- PR body includes: current vs. new hour, hourly average chart as a small markdown table, estimated saving per run and per month, data source and signal type, and the note "estimate ±30%".
- Skip (no PR) if the saving is < `min_saving_pct`.

### 7.8 Pausable trainer (`greenshift/trainer/`)
- `model.py`: tiny numpy logistic regression or 1-hidden-layer MLP on a synthetic dataset (`make_moons`-style, generated with numpy). Each epoch takes ~1–2 s (add `time.sleep` if needed) so the demo is visible.
- `pausable.py`:
  ```python
  def train(total_epochs: int, checkpoint_path: str, source: CarbonSource,
            job: Job, decision: Decision, poll_every_epochs: int = 1) -> None
  ```
  - On start: if a checkpoint exists, load weights + `epoch`, log "Resumed from epoch N".
  - After each epoch: save checkpoint (`np.savez` with weights, epoch, loss history) **atomically** (write temp file then `os.replace`).
  - Check carbon: if `should_pause(...)` → log event `paused`, set status `paused`, then wait (poll every 5s in demo mode) until `should_resume(...)` → log `resumed` and continue.
  - Log energy per epoch to the ledger using the estimator.
- CLI: `greenshift train --epochs 30 --source sim`
- Demo: start training → click "Simulate spike" on the dashboard → trainer pauses within one epoch → spike expires (e.g. 30 s) → trainer resumes from the saved epoch.

### 7.9 Dashboard (`greenshift/dashboard/`)
Flask app at `http://localhost:5000`.

**Routes:**
- `GET /`: page
- `GET /api/forecast`: next 48h points + current value + source name + signal type
- `GET /api/jobs`: jobs from `.greenshift.yml` with their latest decision
- `POST /api/decide/<job>`: run the scheduler now, return the decision
- `POST /api/spike`: body `{"minutes": 1, "g_per_kwh": 600}` → inject spike (sim source only)
- `GET /api/ledger`: totals + recent runs + events
- `GET /badge.svg`: shields-style SVG `CO₂/run ≈ 12 g | saved 38%`

**Page sections:**
1. Header: source name, signal type (average/marginal), current gCO₂/kWh with color (green < 150, amber < 300, red ≥ 300).
2. **Forecast line chart** (Chart.js via `https://cdn.jsdelivr.net/npm/chart.js`), with "now" marker and the chosen window shaded green.
3. **Jobs table:** name, urgency, deadline, decision (run now / scheduled at), saving %, reason.
4. **Trainer panel:** status (running/paused/done), epoch progress bar, event log; "Simulate carbon spike" button.
5. **Savings panel:** total runs, g CO₂ saved, % saved vs. baseline, **urgent jobs delayed: 0 min**.
6. Auto-refresh every 5 seconds (fetch JSON, no page reload).

### 7.10 Config (`.greenshift.yml`)
```yaml
source: uk            # uk | watttime | electricitymaps | sim
region: 13            # UK region id (13 = London); WattTime: CAISO_NORTH; EM: zone code e.g. DE
min_saving_pct: 15
pue: 1.2
jobs:
  - name: pr-checks
    urgency: urgent
    duration_minutes: 6
    avg_power_watts: 25
    target: {type: github, repo: YOUR_USER/greenshift-demo, workflow: pr-checks.yml, ref: main}
  - name: nightly-tests
    urgency: flexible
    max_delay_hours: 12
    duration_minutes: 40
    avg_power_watts: 25
    target: {type: github, repo: YOUR_USER/greenshift-demo, workflow: nightly-tests.yml, ref: main}
  - name: model-training
    urgency: deadline
    deadline: "tomorrow 08:00"     # parse relative ("tomorrow HH:MM") or ISO8601
    duration_minutes: 120
    avg_power_watts: 300
    pausable: true
    target: {type: local, command: "greenshift train --epochs 30"}
```

### 7.11 `.env.example`
```
CARBON_SOURCE=uk
GITHUB_TOKEN=
GITHUB_REPO=your-user/greenshift-demo
WATTTIME_USER=
WATTTIME_PASSWORD=
ELECTRICITYMAPS_TOKEN=
GREENSHIFT_DEMO_MODE=1   # faster polling, short spikes
```

### 7.12 CLI (`greenshift/cli.py`, via `argparse`, entry point in `pyproject.toml`)
| Command | What it does |
|---|---|
| `greenshift forecast [--source uk] [--hours 24]` | Print forecast table + cleanest window |
| `greenshift decide <job>` | Print decision with reason |
| `greenshift schedule <job>` | Decide and save to ledger (runner will dispatch) |
| `greenshift run-due` | One pass of the runner loop (dispatch due jobs) |
| `greenshift train --epochs N [--source sim]` | Pausable trainer |
| `greenshift spike --minutes 1 --g 600` | Inject a simulated spike |
| `greenshift propose-pr --workflow .github/workflows/nightly-tests.yml` | PR bot |
| `greenshift report` | Totals from ledger |
| `greenshift serve [--port 5000]` | Dashboard + background runner loop |

### 7.13 Demo repo workflows (`demo_repo_workflows/`)
`nightly-tests.yml`:
```yaml
name: nightly-tests
on:
  schedule:
    - cron: "0 18 * * *"     # 18:00 UTC: deliberately a dirty hour, so the PR bot has something to fix
  workflow_dispatch:
    inputs:
      greenshift_decision:
        description: "Why GreenShift started this run"
        required: false
jobs:
  test:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - name: Show GreenShift decision
        run: echo "GreenShift: ${{ inputs.greenshift_decision }}"
      - name: Fake test suite
        run: sleep 30 && echo "tests passed"
```
`greenshift-report.yml` (optional): on `workflow_run` completed → computes duration × assumed watts × current UK intensity and posts a job summary (`$GITHUB_STEP_SUMMARY`).

---

## 8. Action plan (timeline)

Times are for a team of 4 in a 24-hour hackathon. Squeeze proportionally for shorter events. **The critical path is Phases 1 → 2 → 6.**

### Phase 0: Setup (30 min, everyone)
- [ ] Create repo, add `SPEC.md` + `CLAUDE.md`, `pyproject.toml`, `.env.example`, folders.
- [ ] Create a separate public demo repo `greenshift-demo` with the two workflows; create a fine-grained PAT.
- [ ] `pip install requests flask numpy pyyaml pytest`.
- [ ] Save recorded API responses to `tests/fixtures/` (one real call each) so tests never need the network.

### Phase 1: Carbon data + scheduler (Person A, 3–4 h) ⭐ critical
- [ ] `models.py`, `carbon/base.py`, `carbon/simulated.py`, `carbon/uk.py`
- [ ] `scheduler.py` (`decide`, `should_pause`, `should_resume`)
- [ ] `cli.py forecast` and `decide`
- [ ] Tests: urgent never delayed; deadline never missed; low-saving runs now; partial-slot weighting; forecast gap handling.
- **Done when:** `greenshift decide nightly-tests` prints a sensible decision from live UK data and from `sim`.

### Phase 2: Estimator + ledger (Person A, 2 h)
- [ ] `estimator.py`, `ledger.py`, `greenshift report`
- **Done when:** decisions and runs persist; totals show g saved and "urgent delay 0 min".

### Phase 3: GitHub dispatcher + runner (Person B, 3–4 h)
- [ ] `github/client.py`, `dispatcher.py`, `runner.py`, `greenshift schedule` / `run-due`
- **Done when:** scheduling `nightly-tests` with a start time 2 minutes ahead triggers the workflow in the demo repo, and the run log shows the decision text.

### Phase 4: PR bot (Person B, 2–3 h)
- [ ] `pr_bot.py` + tests on cron parsing/rewriting (fixtures, no network)
- **Done when:** `greenshift propose-pr` opens a real PR in the demo repo moving `0 18 * * *` to the cleanest hour, with the saving table in the body.

### Phase 5: Pausable trainer (Person C, 3–4 h)
- [ ] `trainer/model.py`, `trainer/pausable.py`, `greenshift train`, `greenshift spike`
- [ ] Tests: checkpoint round-trip; resume continues at the right epoch; atomic save.
- **Done when:** training pauses within one epoch of a spike and resumes from the same epoch after the spike ends.

### Phase 6: Dashboard (Person D, 4–5 h) ⭐ critical for demo
- [ ] Flask routes, `index.html`, `app.js`, badge SVG, spike button, auto-refresh.
- **Done when:** the whole story is visible on one screen.

### Phase 7: Integration + demo hardening (everyone, last 4–6 h)
- [ ] `scripts/demo.sh` runs the full story.
- [ ] Every live source has a fallback to `sim` (test with Wi-Fi off).
- [ ] Rehearse the demo 3 times; record a backup video.
- [ ] Slides (section 11).

---

## 9. Demo script (3 minutes)

1. **(20s) Problem:** "Data centers will double their electricity use by 2030. The grid is cleaner at some hours, but developers can't act on it."
2. **(30s) Dashboard:** live UK forecast; the cleanest window is shaded. Point at the **signal type** label and the **±30%** range: "we're honest about uncertainty."
3. **(30s) Scheduling:** `pr-checks` (urgent) → runs now, 0 delay. `nightly-tests` (flexible) → scheduled for the clean window, −X%. Show the reason text.
4. **(30s) GitHub:** a scheduled job fires → the workflow run appears in the demo repo with the decision text in its log.
5. **(40s) Pause/resume:** training running → click **Simulate carbon spike** → status flips to *paused at epoch 7* → spike ends → *resumed from epoch 7*.
6. **(20s) PR bot:** open the PR: "Move nightly-tests to 02:00 UTC, −38% CO₂ per run." One click to merge.
7. **(10s) Proof:** savings panel: total g saved, % vs. baseline, **urgent delay: 0 min**.

---

## 10. Testing & acceptance criteria

Run `pytest -q`; all tests must pass **with no network** (fixtures + `sim`).

| # | Criterion |
|---|---|
| A1 | Urgent jobs always get `run_now=True` |
| A2 | No decision ever schedules a job whose end is after its deadline |
| A3 | If saving < `min_saving_pct`, the job runs now |
| A4 | The chosen window has the lowest time-weighted average among valid candidates |
| A5 | WattTime values are converted lbs/MWh → g/kWh (×0.4536) |
| A6 | Live source failure falls back to `sim` without crashing |
| A7 | Trainer resumes from the last saved epoch; checkpoint writes are atomic |
| A8 | PR bot changes only the hour field of the targeted cron line and keeps the rest of the file byte-identical |
| A9 | Dashboard loads and refreshes with no JS console errors |
| A10 | Ledger totals: `urgent_delay_minutes == 0` |

---

## 11. Pitch / slides outline (6 slides)

1. **Problem:** data-center electricity is doubling by 2030; the grid's carbon varies by hour; developers are blind to it.
2. **What exists:** Eco CI measures; Jord/Capybara/Carbon Guard delay blindly; Google shifts internally. Nobody closes the loop for developers.
3. **GreenShift:** measure → reduce → shift with deadlines → act via PR → verify.
4. **Live demo.**
5. **Honesty & impact:** savings vs. baseline, uncertainty range, average vs. marginal signal, embodied carbon. Mention the research finding that time-shifting gains are real but limited, which is why we also cut waste and target big AI jobs.
6. **Roadmap:** Electricity Maps (200+ zones), choosing between regions, Kubernetes/KEDA, self-hosted runner metering, org-wide carbon budgets.

---

## 12. Risks & mitigations

| Risk | Mitigation |
|---|---|
| Venue Wi-Fi fails / API down | `sim` fallback + recorded fixtures + backup video |
| Free-tier API limits | UK API default (no key); cache 5 min; WattTime only for CAISO_NORTH |
| GitHub token or permissions wrong on demo day | Test dispatch + PR the night before; keep a second token |
| Clean window is hours away during the demo | Demo mode: schedule "2 minutes from now" with the reason computed from the real forecast; explain this on stage |
| Judges question the accuracy of CO₂ numbers | Show the range, assumptions panel, SCI method, and signal type |
| Over-engineering | No LLM in the core path. Optional extra: an LLM writes the PR description from the computed numbers |

---

## 13. Step-by-step prompts for Claude Code

Paste these one at a time. After each, run the tests before moving on.

1. *"Read SPEC.md and CLAUDE.md. Create the repo skeleton from section 5, `pyproject.toml` with a `greenshift` console entry point, `.env.example`, and empty modules with docstrings. Don't implement logic yet."*
2. *"Implement section 6 (models) and 7.1 (carbon sources: base, simulated, uk, and the get_source factory with sim fallback). Add tests in tests/test_sources.py using fixtures; create realistic fixture JSON matching the response shapes in the spec."*
3. *"Implement section 7.2 scheduler (decide, should_pause, should_resume) exactly as specified, with tests covering acceptance criteria A1–A4. Add `greenshift forecast` and `greenshift decide` CLI commands."*
4. *"Implement 7.3 estimator and 7.4 ledger with tests, plus `greenshift report`."*
5. *"Implement 7.5 GitHub client, 7.6 dispatcher and runner loop, and `greenshift schedule` / `run-due`. Mock HTTP in tests with unittest.mock; no real network in tests."*
6. *"Implement 7.7 PR bot with tests for find_cron_lines, rewrite_cron (criterion A8) and best_hour_utc, plus `greenshift propose-pr`."*
7. *"Implement 7.8 pausable trainer with numpy only, atomic checkpoints, spike handling via the sim source, and tests for A7. Add `greenshift train` and `greenshift spike`."*
8. *"Implement 7.9 dashboard (Flask + Chart.js from cdn.jsdelivr.net) with all routes and page sections, plus `greenshift serve`, which also runs the runner loop in a background thread."*
9. *"Add optional adapters watttime.py and electricitymaps.py per 7.1, with tests for unit conversion (A5) and the naive forecast."*
10. *"Write README.md (setup, config, demo steps) and scripts/demo.sh for the section 9 demo. Run the full test suite and fix failures."*

---

## 14. CLAUDE.md (copy into a separate file at repo root)

```markdown
# CLAUDE.md — GreenShift

- SPEC.md is the source of truth. Follow its module names, function signatures and acceptance criteria.
- Python 3.11+. Dependencies limited to: requests, flask, numpy, pyyaml, pytest. Ask before adding any other.
- All datetimes are timezone-aware UTC internally. GitHub cron is UTC.
- Never let urgent jobs be delayed; never schedule past a deadline. These are hard invariants; add assertions.
- Tests must run offline: use fixtures in tests/fixtures and unittest.mock for HTTP.
- Every live data source must fall back to the simulated source on error; log a warning, never crash.
- Store and display signal_type (average vs marginal) and an uncertainty range with every CO₂ number.
- Don't print or commit secrets. Read tokens only from environment variables.
- Keep functions small and typed; add docstrings that explain the "why".
- After each change: run `pytest -q` and report results.
```

---

## 15. Glossary (plain language)

- **Carbon intensity (gCO₂/kWh):** how much CO₂ is released per unit of electricity right now. Lower = cleaner.
- **Average signal:** CO₂ of the whole grid mix (UK API, Electricity Maps). Used for carbon reporting.
- **Marginal signal (MOER):** CO₂ of the extra power plant that switches on when you add load (WattTime).
- **Forecast window:** the time range we can choose from (now → deadline).
- **Checkpoint:** a saved copy of training progress so a job can stop and continue later.
- **workflow_dispatch:** a GitHub Actions trigger that lets an API call start a workflow.
- **SCI:** Software Carbon Intensity, the Green Software Foundation's method for CO₂ per unit of work.
- **PUE:** Power Usage Effectiveness, the data-center overhead multiplier (cooling etc.), ~1.1–1.6.
- **Embodied carbon:** CO₂ from manufacturing the hardware, shared across its lifetime.

---

## 16. References

- UK Carbon Intensity API: https://carbonintensity.org.uk/ (API base: https://api.carbonintensity.org.uk)
- WattTime data plans: https://watttime.org/docs-dev/data-plans/ · API docs: https://docs.watttime.org
- Electricity Maps API docs: https://portal.electricitymaps.com/docs
- GSF Carbon Aware SDK: https://github.com/Green-Software-Foundation/carbon-aware-sdk
- Eco CI: https://github.com/green-coding-solutions/eco-ci-energy-estimation
- Jord (prior art): https://github.com/stebje/jord
- IEA Energy and AI (data-center demand): https://www.iea.org/reports/energy-and-ai/energy-demand-from-ai
- Limits of carbon-aware shifting (Sukprasert et al.): https://arxiv.org/abs/2306.06502
- Average vs. marginal signals (Electricity Maps): https://www.electricitymaps.com/blog/optimizing-electricity-consumption-with-a-marginal-signal-may-not-reduce-its-carbon-footprint
- GitHub REST: workflow dispatch: https://docs.github.com/en/rest/actions/workflows#create-a-workflow-dispatch-event
