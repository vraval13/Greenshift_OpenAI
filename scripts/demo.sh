#!/usr/bin/env bash
# GreenShift scripted demo (section 9 of the spec).
# Runs entirely offline against the simulated grid: safe for a bad-Wi-Fi venue.
set -euo pipefail
cd "$(dirname "$0")/.."

GS="${GS:-.venv/bin/greenshift}"
[ -x "$GS" ] || GS="python -m greenshift.cli"
export CARBON_SOURCE="${CARBON_SOURCE:-sim}"
export GREENSHIFT_DEMO_MODE=1

hr(){ printf '\n\033[1;32m== %s\033[0m\n\n' "$1"; }
pause(){ [ -n "${NONSTOP:-}" ] || read -rp $'\n[enter to continue] ' _; }

hr "1/6  The grid is not equally clean all day"
$GS forecast --hours 12 --window 40
pause

hr "2/6  Urgent work is never delayed"
$GS decide pr-checks
pause

hr "3/6  Flexible work moves to the cleanest window"
$GS schedule nightly-tests
pause

hr "4/6  The runner dispatches jobs when their time arrives"
$GS run-due
pause

hr "5/6  A long AI job checkpoints, pauses on a spike and resumes"
$GS spike --clear >/dev/null
$GS train --epochs 6 --epoch-seconds 1 --poll-seconds 2 --max-wait 30 --fresh &
TRAIN_PID=$!
sleep 4
echo ">>> injecting a 600 gCO2/kWh spike..."
$GS spike --minutes 0.3 --g 600
wait $TRAIN_PID
pause

hr "6/6  Proof: savings against a run-immediately baseline"
$GS report --events

hr "Dashboard"
echo "Start it with:  $GS serve"
echo "Then open:      http://127.0.0.1:8050"
