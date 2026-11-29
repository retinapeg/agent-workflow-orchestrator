#!/bin/sh
# Tonight's unattended work, in priority order. Each step runs even if an earlier one fails,
# and the last lines say which steps passed and which failed.
#
#   caffeinate -i sh examples/queue/tonight.sh
#   caffeinate -i sh examples/queue/tonight.sh 'COMMAND'   # also run COMMAND before the benchmark
#   CODEX_ONLY=1 caffeinate -i sh examples/queue/tonight.sh  # use no Claude at all: no reviewer,
#                                                            # and the lab (which needs Claude) is skipped
#
# Steps run one after another, never at once, so they do not compete for the same allowance.
# Everything is logged to ~/tonight.log. Nothing is pushed or merged anywhere.
here=$(cd "$(dirname "$0")" && pwd)
work="$HOME/team-work"
log="$HOME/tonight.log"
extra="$1"
summary=""
mkdir -p "$work"

step() { # step NAME COMMAND...
  name="$1"; shift
  printf '\n==== %s  %s\n' "$(date '+%H:%M')" "$name" | tee -a "$log"
  if ( "$@" ) >>"$log" 2>&1; then result=PASSED; else result="FAILED (exit $?)"; fi
  printf '%s: %s\n' "$name" "$result" | tee -a "$log"
  summary="$summary
  $name: $result"
}

clone() {
  for repo in dronewatch agent_reliability_lab; do
    [ -d "$work/$repo/.git" ] || git clone -q "https://github.com/retinapeg/$repo" "$work/$repo" || return 1
  done
}
lab() {
  cd "$work/agent_reliability_lab" &&
    PYTHONPATH=src python3 -m agent_reliability run --config configs/cross_review_v2_codex.json --label full &&
    PYTHONPATH=src python3 -m agent_reliability analyze
}
fisher() {
  [ -f "$HOME/fisher.json" ] || team bench generate "$HOME/fisher.json" --family fisher --count 20 --seed 1 || return 1
  team bench run "$HOME/fisher.json" --shape 1 --shape 1,3 --shape 1,3,9 \
    --models codex:gpt-6.2-astra --max-calls 500 --out "$HOME/results-fisher/"
}

step "0 fetch repositories" clone
if [ -n "$CODEX_ONLY" ]; then
  step "1 DroneWatch 3D replay (no reviewer)" team queue "$here/tonight-codex-only.toml"
  summary="$summary
  2 Agent Reliability Lab: SKIPPED (needs Claude)"
else
  step "1 DroneWatch 3D replay" team queue "$here/tonight.toml"
  step "2 Agent Reliability Lab" lab
fi
[ -n "$extra" ] && step "3 extra: $extra" sh -c "$extra"
step "4 Fisher-zeros benchmark" fisher

printf '\n==== %s  finished. Results:%s\n' "$(date '+%H:%M')" "$summary" | tee -a "$log"
case "$summary" in *FAILED*) exit 1 ;; esac
