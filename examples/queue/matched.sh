#!/bin/sh
# The fair comparison for the scale run: the same 12 hard Fisher-zeros questions, answered by
# 37 and then 122 independent single agents with a plurality vote. Those are the call counts
# of the 1,5,25 and 1,10,100 swarms, so the report shows swarm against matched retries.
#
#   caffeinate -i sh examples/queue/matched.sh
#
# Results join the scale run's in ~/results-scale/. Rerun the same command to resume.
questions="$HOME/fisher-hard.json"
out="$HOME/results-scale"
[ -f "$questions" ] || { echo "missing $questions: run examples/queue/scale.sh first"; exit 1; }
team bench run "$questions" --shape 1 --retries 37 --retries 122 \
  --models codex:gpt-6.2-astra --parallel "${PARALLEL:-10}" --max-calls 4000 --out "$out/" --quiet
