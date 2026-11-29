#!/bin/sh
# Tonight's unattended work, in priority order. Each step runs even if an earlier one fails.
#   caffeinate -i sh examples/queue/tonight.sh
# Everything is logged to ~/tonight.log. Nothing is pushed or merged anywhere.
here=$(cd "$(dirname "$0")" && pwd)
work="$HOME/team-work"
log="$HOME/tonight.log"
mkdir -p "$work"
say() { printf '\n==== %s  %s\n' "$(date '+%H:%M')" "$1" | tee -a "$log"; }

for repo in dronewatch agent_reliability_lab; do
  [ -d "$work/$repo/.git" ] || git clone -q "https://github.com/retinapeg/$repo" "$work/$repo" >>"$log" 2>&1
done

say "1/3 DroneWatch 3D replay (team queue)"
team queue "$here/tonight.toml" 2>&1 | tee -a "$log"

say "2/3 Agent Reliability Lab: Codex coder, Claude reviewer, 12 tasks x 3"
( cd "$work/agent_reliability_lab" &&
  PYTHONPATH=src python3 -m agent_reliability run --config configs/cross_review_v2_codex.json --label full &&
  PYTHONPATH=src python3 -m agent_reliability analyze ) 2>&1 | tee -a "$log"

say "3/3 Fisher-zeros benchmark, three swarm shapes"
[ -f "$HOME/fisher.json" ] || team bench generate "$HOME/fisher.json" --family fisher --count 20 --seed 1 >>"$log" 2>&1
team bench run "$HOME/fisher.json" --shape 1 --shape 1,3 --shape 1,3,9 \
  --models codex:gpt-6.2-astra --max-calls 500 --out "$HOME/results-fisher/" 2>&1 | tee -a "$log"

say "done"
