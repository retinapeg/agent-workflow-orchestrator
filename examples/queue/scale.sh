#!/bin/sh
# The scale test: the same hard Fisher-zeros questions answered by 1 agent, 31 agents and
# 111 agents, to see what the extra agents buy. About 1,900 Codex calls, a few hours.
#
#   caffeinate -i sh examples/queue/scale.sh
#
# It waits for any benchmark already running to finish first, so the two never overlap.
# Rerun the same command to resume after a stop. Results: ~/results-scale/
questions="$HOME/fisher-hard.json"
out="$HOME/results-scale"

while pgrep -f "bench run" >/dev/null 2>&1; do
  printf '%s  waiting for the running benchmark to finish\n' "$(date '+%H:%M')"
  sleep 120
done

[ -f "$questions" ] || team bench generate "$questions" --family fisher --sizes 40-60 --count 12 --seed 7 || exit 1
team bench run "$questions" --shape 1 --shape 1,5,25 --shape 1,10,100 \
  --models codex:gpt-6.2-astra --parallel 4 --max-calls 4000 --out "$out/" --quiet
team bench report "$out/"
