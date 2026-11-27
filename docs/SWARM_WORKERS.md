# Private desktop workers

The Neo keeps the run database, graph, acceptance checks and result artifacts. A worker runs one scoped text task in a fresh process. It can use the CLIs already authenticated on its own Mac. Either laptop can run the coordinator. Start a given run on only one machine.

## Prepare the Air

1. Use the same repository revision and Python 3.11+ on both machines. The desktop worker runs with the base package. In a project-local virtual environment, install it with `.venv/bin/python -m pip install -e .`. Available memory is reported when the optional psutil module is installed. The Air's SSH session must resolve `agent-arena` to this installation. The executable lives in `.venv/bin` for a project-local install. A remote shell can have a different PATH from Terminal.
2. Use an existing private SSH destination for the Air and its independently verified host key. The transport requires a matching known key, noninteractive login and a working remote command. SSH agent, X11 and port forwarding are disabled for the job. Enrollment requires no web server or Tailscale Serve setting.
3. On the Air, from the checkout, exercise the worker's capability report without contacting a model. Check that the intended providers report an included authentication route.

```sh
echo '{"v":1,"op":"probe"}' | .venv/bin/agent-arena swarm worker-stdio
```

On the Neo, replace `research-air` with the verified private hostname or SSH alias. The enrollment command obtains a fresh worker report before saving its capacity.

```sh
.venv/bin/agent-arena swarm worker-add research-air --capacity 2
.venv/bin/agent-arena swarm workers
```

Each worker checks its own login and billing settings. An authenticated account can report `overage_unverified` when its included-usage limit has not been confirmed locally. Local admission flags do not cross SSH.

The report includes version, login class and readiness reason per provider, a three-slot limit, occupied slots, logical CPUs, available memory where the OS reports it, and free scratch-disk space. Temporary slot locks account for all worker processes sharing the same macOS user and temporary directory. The coordinator tracks dispatch failures, provider cooldowns and leases across machines.

## Job lifecycle

A dispatch carries an attempt ID, lease, provider, optional model, scoped prompt, timeout and absolute deadline. Each heartbeat and terminal response echoes the attempt ID, lease and SHA-256 digest of the complete request. The coordinator checks this binding before processing the response. A second result or a mismatched digest invalidates the response stream. The SSH command is constant. Prompts travel through standard input. Each provider uses a worker-local scratch directory and its own local login.

The worker validates a flat request envelope, a 48 KiB prompt limit, a 256 KiB message limit and a maximum task time of 600 seconds. It rejects recognized credential patterns in prompts and redacts recognized secrets from results. Limit the submitted objective and dependency artifacts to information appropriate for the chosen providers. A redactor cannot identify every kind of private information.

An operating-system lock holds each occupied slot. The kernel releases that lock if its guardian exits. Every two seconds, the guardian writes a heartbeat. The coordinator allows 25 seconds for startup and 10 seconds between heartbeats. A missed heartbeat cancels the owned transport and reserves the ambiguous lease until its deadline plus cleanup grace. A closed output pipe, hang-up, termination signal or task deadline triggers cancellation of its owned provider process group. Following sleep, a wall-clock check detects elapsed deadlines. During a network partition the worker can continue until its own deadline. A disconnected SSH client alone cannot confirm remote termination.

Only the coordinator can accept a result against the current lease. If a response was lost in transit, the provider may have consumed allowance. Preserve unknown usage and count any later invocation against the retry budget. There is no automatic coordinator failover or exactly-once inference guarantee.

### Local provider transcripts

To retain native inference output on a worker, create an owner-only directory on that machine and set `ARENA_SWARM_TRACE_DIR` to its absolute path in the worker environment. Use mode 0700 on the directory. Each attempt receives a separate directory. The coordinator accepts a bounded list of event types, byte counts, stream digests, truncation flags and an optional retention status. Transcript contents and file paths stay on the worker. A remote SSH worker must have its own local setting.

## Verification

```sh
.venv/bin/pytest -q tests/control/test_swarm_transport.py tests/control/test_swarm_runtime.py
```

The suite executes a real Python guardian and offline provider locally. It tests the exact SSH argument vector and wire exchange with a local stand-in, stale and duplicate responses, message validation, slot contention, expired work and interrupted guardians. Two process tests close the output channel or send the guardian SIGTERM and then check that the owned provider process has exited.

The SQLite integration suite also holds two real offline processes at a barrier, pauses dispatch, drains them and resumes the join. It exercises single-task cancellation, emergency stop, SIGINT, a hard coordinator crash and a silent worker. A separate local trial waited for the complete lease to expire after SIGKILL and verified the original sibling receipt after restart. [Recovery receipt](../experiments/desktop-offline/recovery.json)

To reproduce the elapsed-lease trial, run the following in the development environment. It kills its own test coordinator, waits about 68 seconds for the lease and runs only the offline provider.

```sh
.venv/bin/python - <<'PYTHON'
import json, runpy, tempfile
from pathlib import Path

trial = runpy.run_path("tests/control/test_swarm_runtime.py")["hard_crash_trial"]
with tempfile.TemporaryDirectory() as scratch:
    print(json.dumps(trial(Path(scratch), advance_lease=False), indent=2))
PYTHON
```

**Air status on 27 November 2026.** The Neo had no user SSH config file or supplied Air destination. Live two-machine dispatch, concurrent execution and sleep/reconnect recovery still require the Air. The tests above run on one host.
