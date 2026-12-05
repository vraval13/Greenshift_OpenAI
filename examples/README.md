# GreenShift examples

Five small scripts, each showing one part of GreenShift working with real
numbers. They run offline, take seconds, and use a throwaway temp directory, so
they never touch your `.greenshift/` ledger or the dashboard.

```bash
source .venv/bin/activate
python examples/01_scheduler_scenarios.py
```

| Script | What it shows | Highlights |
|---|---|---|
| [01_scheduler_scenarios.py](01_scheduler_scenarios.py) | How `decide()` picks a start time | urgent runs now · flexible moves to 03:00 (-67%) · a deadline cuts off the deepest dip · tiny savings run now · no slack · no forecast = no guessing · 2,000 random cases with 0 broken rules |
| [02_carbon_estimates.py](02_carbon_estimates.py) | The SCI estimator on five workloads | CI run vs. 8-GPU training · embodied carbon is 77% of a small CI run · one weekly training job saves more than 100 repos of nightly tests |
| [03_pause_resume.py](03_pause_resume.py) | The pausable trainer (about 10 s) | pauses at epoch 4 on a 900 g/kWh spike, resumes at epoch 4 · restarts after a crash from its checkpoint · trains straight through when the deadline leaves no time |
| [04_pr_bot_preview.py](04_pr_bot_preview.py) | The PR bot, end to end, against a fake GitHub | hour-of-day analysis · the one-line cron diff · the full PR description · no second PR once fixed |
| [05_week_of_savings.py](05_week_of_savings.py) | A simulated week through the whole pipeline | 36 dispatched runs · 32% saved vs. running at once · urgent delay 0 min |

All five use the same example grid ([_common.py](_common.py)): an evening peak
around 330–340 g/kWh at 18:00 UTC, a trough around 110 g/kWh at 03:00, and a
midday solar dip. It is fixed, so the numbers are the same on every run and can
be quoted on a slide.

Run them all:

```bash
for f in examples/0*.py; do python "$f"; done
```

`tests/test_examples.py` runs every example in the test suite, so they stay in
step with the code.
