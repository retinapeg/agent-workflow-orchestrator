# Reference

Configuration, checks and scoring, provider adapters, the audit layout and the security boundary.
For what the tool does and how to run it, see the [README](../README.md).

## Configuration

Start from [team.example.toml](../team.example.toml). The central pieces are:

```toml
[engineers.codex]
kind = "codex_cli"
model = "gpt-6-astra"

[engineers.claude]
kind = "claude_cli"
max_cost_usd = "5.00"

[[checks]]
id = "tests"
category = "test"
command = ["python3", "-m", "pytest", "-q"]
required = true
weight = "60"
```

Commands are argument arrays. The coordinator always uses direct process execution (`shell=False`),
so task text, agent IDs, branches, and command arguments are never interpolated into a shell.

Important run controls:

- `artifact_root` must be outside the source repository. Runs are private (`0700`) by default.
- `require_clean_source = true` prevents accidental omission of uncommitted work.
- `protected_paths` disqualifies edits to trusted tests, workflow policy, or other coordinator-owned
  paths.
- `allowed_paths` contains trusted configuration globs. When it is set, every candidate change
  must match it.
- `untracked_artifact_excludes` keeps common interpreter caches, tool caches, local environments, and
  dependency trees out of candidate commits when a source repository lacks its own ignore rules.
  These Git-ignore patterns apply only inside the private clone and cannot hide edits to tracked files
  or files an agent explicitly force-adds.
- `trusted_overlay` points to coordinator-owned acceptance files. They are copied and hashed once at
  run start; every fresh validation checkout receives that same frozen copy. Pre-existing candidate
  symlinks and `.git` targets are rejected before any overlay file is replaced.
- Provider and check environment pass-through lists are deliberately separate. The default provider
  list preserves the non-secret POSIX identity variables `USER` and `LOGNAME`, which macOS credential
  stores may need to locate a saved CLI login. If you replace the allowlist, retain those names on
  POSIX systems. API keys are not passed to candidate test processes by default.
- Time, prompt, output, diff, file-count, API-context, operation-count, response-byte, and token
  limits are centralized in `[limits]`.

The effective configuration is frozen into each audit run. Configuration values under names that
look like keys, tokens, secrets, passwords, or auth data are redacted from that snapshot.
Unknown configuration keys, wrong scalar types (including quoted booleans), and unsupported mode
names fail before any provider is invoked, so misspelled safety controls cannot silently become no-ops.
Task text, repository content, model responses, and command output are retained within their byte
limits and may themselves contain sensitive material; the harness does not claim general secret
scrubbing.

## Deterministic evaluation and scoring

Required failures are hard gates. A candidate is ineligible if any of these is true:

- its provider implementation/revision phase did not complete;
- its branch, ancestry, worktree identity, or immutable freeze failed validation;
- it changed a protected path or escaped an allowed path scope;
- a required test, lint, type, build, security, or task-specific check failed or timed out;
- a required benchmark was missing, malformed, non-finite, outside its gate, or failed to execute;
- a required internal mode check failed.

An ineligible candidate cannot be rescued by a benchmark, a model review, or the judge.

For eligible candidates, each passing check earns its effective mode weight. Benchmarks contribute a
clamped 0–1 normalized fraction between configured `worst` and `best` values. Arithmetic uses
`Decimal` and produces an integer score from 0 to 10,000 basis points. The stable ordering is:

1. eligible before ineligible;
2. higher deterministic score;
3. fewer changed lines when `prefer_smaller_diff = true`;
4. engineer ID, ascending, as the final reproducible tie-break.

This scoring function is deterministic for recorded evidence. Model output and runtime benchmarks
themselves are not inherently deterministic; use fixed seeds, controlled fixtures, and stable hosts
when reproducibility matters.

### Checks

Checks run one at a time from clean candidate commits. A successful exit status is a pass. Output is
captured with explicit byte caps, and truncation is recorded. Normal completion, timeouts, and Ctrl-C
clean up the owned process group, not only its parent. Direct SDK calls have the explicitly documented
cancellation limitation in [Provider contracts and limits](PROVIDER_LIMITS.md).

### Benchmarks

A benchmark command must emit a final line shaped like:

```text
ARENA_METRIC {"latency_ms": 12.34}
```

The configured metric must be numeric and finite. Booleans, `NaN`, infinity, missing keys, malformed
JSON, failed repetitions, and missing output fail closed. The measured aggregate is the median.

### Optional judge

Set:

```toml
[judge]
enabled = true
engineer = "codex"
score_band_basis_points = 100
```

The judge sees blinded labels, frozen diffs, and coordinator evidence. It may choose only an eligible
candidate no more than the configured score band below the deterministic leader. Invalid JSON, an
unknown choice, timeout, provider failure, or a choice outside that set falls back to the deterministic
winner and records the reason. A score band of zero makes the judge a true tie-breaker.

## Provider adapters

### Codex CLI (recommended)

The adapter uses non-interactive `codex exec`, JSONL audit output, an explicit model, an explicit
approval policy, `workspace-write` only for implementation/revision, and `read-only` for review and
judging. It does not use the deprecated `--full-auto` compatibility flag. Saved CLI authentication is
reused. `team doctor` first runs the local, non-model `codex login status` command with bounded output
and the same sanitized environment used for agent phases; authentication output is not copied into
the doctor result. Current Codex documentation documents the status command in
[Authentication](https://learn.chatgpt.com/docs/auth) and describes the JSONL event stream,
structured output schemas, sandbox settings, automation authentication, and session behaviour in
[Non-interactive mode](https://learn.chatgpt.com/docs/non-interactive-mode).

`doctor` reports the exact resolved executable. If an older standalone CLI is earlier on `PATH` and
the selected model requires a newer build, select the intended binary explicitly:

```toml
[engineers.codex.options]
executable = "/absolute/path/to/codex"
```

The same `options.executable` override is available under a `claude_cli` engineer. This is an
executable choice, separate from the per-run `--codex-model` and `--claude-model` choices.

Codex CLI does not expose a documented hard per-invocation dollar limit. The harness enforces the
parent timeout and records token usage when emitted; it does not mislabel an observed token count as
a guaranteed cost cap.

### Claude Code CLI (recommended)

The adapter uses print mode with JSON output, `--safe-mode`, `--restricted`, an empty strict MCP
configuration, and file tools only (`Read`, `Glob`, `Grep`, `Edit`, and `Write`) for implementation.
Review/judge phases remove write tools. `team doctor` runs the local, non-model `claude auth status`
command in that same sanitized environment, requires a successful status with `loggedIn: true`, and
does not retain the command's account-bearing JSON. Candidate tests remain coordinator-owned rather
than giving the engineer Bash access. `--max-budget-usd` is set when configured, and a parent timeout
remains in force. See Anthropic's
[Claude Code CLI reference](https://code.claude.com/docs/en/cli-reference) and
[headless/SDK guidance](https://code.claude.com/docs/en/headless).

### Direct OpenAI and Anthropic APIs

Install the optional clients:

```bash
python -m pip install -e ".[api]"
```

Then adapt [configs/api.example.toml](../configs/api.example.toml). API mode deliberately does not let a
text model execute arbitrary shell commands. It sends a bounded UTF-8 repository snapshot and accepts
only validated whole-file `write` or `delete` operations. Absolute paths, traversal, `.git`, duplicate
targets, symlinks, special files, excessive operations, and oversized payloads are rejected before
mutation. Multi-file application is backed up and rolled back on an application error.

This is intentionally a small-repository fallback. Files beyond the context/file budgets are listed
as omitted. Use the coding CLIs for large repositories where iterative exploration matters.

### Gemini or another provider

Orchestration is based on a provider-neutral `Provider.run(AgentRequest) -> AgentResult` contract and
supports any number of configured engineers. A native Gemini adapter can be added without changing
worktree creation, cross-review scheduling, evaluation, scoring, or integration. The existing
`generic_cli` kind can be used earlier with an argv-array command that accepts the prompt on standard
input, but its sandbox and budget guarantees belong to that external CLI and must be assessed before
use.

### Offline scripted provider

The deterministic `scripted` provider exercises the complete lifecycle without credentials or paid
calls. It uses the same path validator as API mode; it is not a shortcut around orchestration.

```bash
PYTHONPATH=src python3 examples/offline/run_demo.py
```

The demo creates a disposable Git repository, runs the full Codex-labelled versus Claude-labelled
implementation/review/revision/evaluation loop, selects the correct candidate, verifies the audit,
and prints the retained run directory. `tests/test_offline_demo.py` runs it end to end so it cannot
silently drift from the orchestrator's gates.

## Audit layout

Every run retains:

```text
run.json                         current terminal state and timestamps
effective-config.json            selected mode plus redacted effective config
inputs/trusted-overlay/          one frozen acceptance overlay, when configured
spec.md                          exact task text
acceptance.json                  checks, weights, overlay manifest and hashes
repository.json                  source identity, branch, baseline/tree and redacted remotes
common-inputs.json               proof of equal task/acceptance/tree inputs
workspaces.json                  coordinator-observed branch/worktree allocation before agents run
events.jsonl                     append-only ordered lifecycle events
engineers/<id>/initial/          prompt, response, raw logs, usage, candidate patch/commit
engineers/<id>/reviews/...       reciprocal structured attacks
engineers/<id>/revisions/...     every bounded revision round
evaluations/<id>/<generation>/   fresh-checkout command evidence and benchmark samples
deterministic-scores.json         exact eligibility and arithmetic
judge/                           optional blinded prompt/result/fallback evidence
decision.json                    deterministic order and final selection
winner.patch                     selected baseline-relative binary patch
winner.bundle                    portable Git bundle for the selected lineage
winner.json                      selected immutable commit/tree and patch hash
salvage.md                       losing patches, tests and review locations for human reuse
report.md                        concise human-readable result
manifest.json                    SHA-256 and size of every retained audit artifact
private/                         private clone/worktrees, excluded from the hash manifest
```

Use `team verify /path/to/run` before integration. See [Audit Format](AUDIT_FORMAT.md) for the
field-level contract.

`workspaces.json` is written by the coordinator before it invokes any implementation provider. The
same record is produced for CLI, direct API, generic CLI, and deterministic scripted providers; it
does not depend on an agent self-reporting where it worked.

Prompts and diffs can contain proprietary source material. Treat the audit directory as sensitive.
The hash manifest detects accidental or later artifact changes when the manifest remains trustworthy;
it is not a tamper-proof record against a process running as the same OS user.

## Safe integration

`team integrate` first verifies the full manifest, run state, winner patch hash, exact source path,
clean source status, and unchanged source `HEAD` as recorded at run start. The selected `--base-ref`
may intentionally differ from that source `HEAD`. It cross-checks the eligible decision and winner
records, validates the new branch name, refuses an existing destination, creates a new worktree from
the recorded baseline, applies the recorded binary patch, commits it, and requires the resulting tree
SHA to equal the frozen winner tree. A valid winner identical to baseline produces an explicit empty
integration commit and a receipt marked `no_changes=true`.

If anything fails after branch creation, only the newly created integration worktree/branch is rolled
back. The source branch is never reset. A successful receipt records that nothing was pushed and the
original branch was not merged. If the source has advanced, the command stops: rerun evaluation on
the new base instead of accepting an untested three-way merge.

## Security boundary

This version is a trusted-local workflow harness, not a hostile-code sandbox. A private clone and
separate worktrees strongly reduce accidental collisions and eliminate the source repository as a Git
remote, but processes running as the same OS user can still discover sibling directories, source
files, credentials, and Git metadata. Running candidate checks also executes candidate code.

For unknown or adversarial repositories, wrap each provider and each evaluation command in a real
container, VM, or OS sandbox with only the intended checkout mounted writable, a read-only acceptance
overlay, no host credentials, restricted network access, and separate resource limits. The detailed
boundary is in [Threat Model](THREAT_MODEL.md).
