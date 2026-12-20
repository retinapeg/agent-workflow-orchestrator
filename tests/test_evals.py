"""Offline-only comparisons. No test here starts a subscription client."""

from __future__ import annotations

import copy
import json
import sys
import time
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest

from agent_arena import runs
from agent_arena.errors import ArenaError
from agent_arena.evals import fixtures, live, plans, report, store, suite, trial, worker
from agent_arena.evals.isolation import Boundary, EnvironmentFailure
from agent_arena.history import History

from .conftest import git

MAC = pytest.mark.skipif(sys.platform != "darwin", reason="Requires the macOS test boundary")
pytestmark = pytest.mark.usefixtures("offline_cli")
SUBSCRIPTIONS = {"claude": "subscription", "codex": "subscription"}


@pytest.fixture
def plan() -> dict[str, Any]:
    return plans.prepare(plans.DEFAULTS, "offline", 0)


def batch(root: Path, plan: dict[str, Any]) -> worker.Batch:
    folder = store._path(root, plan["mode"], plan["id"])
    folder.mkdir(mode=0o700, parents=True)
    data = {
        "plan": plan,
        "state": "starting",
        "plan_hash": plans.digest(plan),
        "reason": "",
        "trials": [],
        "interventions": 0,
    }
    store.save(folder, data)
    return worker.Batch(folder, data)


def test_rotation_prompt_and_starting_history_are_reproducible(tmp_path: Path) -> None:
    assert {suite.selection(i, 2)[1] for i in range(5)} == set(suite.ROTATION)
    assert len(set(suite.selection(4, 6))) == 6
    for key in (suite.ANCHOR, *suite.ROTATION):
        t = suite.task(key, 12)
        assert t.digest == suite.task(key, 12).digest != suite.task(key, 13).digest
        assert t.prompt == suite.task(key, 13).prompt
        assert all(c.probe not in t.prompt and c.probe not in t.files.values() for c in t.targets)
    t = suite.task(suite.ANCHOR, 12)
    first, second = tmp_path / "first", tmp_path / "second"
    base = trial.repository(first, t)
    (first / "answer.py").write_text("private_result=1")
    git(first, "add", "answer.py")
    git(first, "commit", "-qm", "earlier candidate")
    assert trial.repository(second, t) == base
    assert git(second, "rev-list", "--all") == base
    assert set(git(second, "ls-files").splitlines()) == set(t.files)
    assert not (second / ".git/objects/info/alternates").exists()


@pytest.mark.parametrize(
    "values",
    [
        {"mode": "live"},
        {"max_calls": True},
        {"max_calls": 4},
        {"seconds": 0},
        {"usd": "NaN"},
        {"usd": "0"},
        {"tasks": 7},
        {"repeats": 0},
        {"provider": "gemini"},
        {"idle_seconds": -2},
        {"delay_minutes": 1},
        {"rounds": 2, "idle_seconds": 30},
        {"rounds": 2, "interval_minutes": 5},
        {"delay_minutes": 10, "minutes": 10, "idle_seconds": 60},
        {"command": "run tests"},
    ],
)
def test_invalid_caps_and_extra_inputs_never_launch(values: dict[str, Any], tmp_path: Path) -> None:
    with pytest.raises(ArenaError):
        store.start_offline(tmp_path, {**plans.DEFAULTS, **values})
    assert not (tmp_path / store.LEASE).exists()


def test_idle_and_expiry_stop_before_any_dispatch(
    plan: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan["idle_seconds"] = 45
    job = batch(tmp_path, plan)
    checks = []

    def occupied(root: Path, seconds: int) -> bool:
        checks.append((root, seconds))
        job.deadline = 0
        return False

    monkeypatch.setattr(worker, "idle", occupied)
    monkeypatch.setattr(worker.time, "sleep", lambda _: None)
    job.run()
    assert checks == [(tmp_path, 45)] and not job.rows
    assert job.data["state"] == "stopped" and "Wall time" in job.data["reason"]
    assert job.data["interventions"] == 0


def test_unavailable_or_occupied_machine_never_reports_idle(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from types import SimpleNamespace

    def status(line: bytes) -> None:
        monkeypatch.setattr(worker.subprocess, "run", lambda *a, **kw: SimpleNamespace(stdout=line))

    status(b' "HIDIdleTime" = 90100000000')
    assert worker.idle(tmp_path, 90)
    assert not worker.idle(tmp_path, 91)
    status(b"")
    with pytest.raises(EnvironmentFailure):
        worker.idle(tmp_path, 10)
    monkeypatch.setattr(worker, "being_written", lambda p: True)
    assert not worker.idle(tmp_path, 10)


def test_plan_identity_frozen_against_drift(
    tmp_path: Path, plan: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    job = batch(tmp_path, plan)
    monkeypatch.setattr(plans, "harness", lambda: {"revision": "another"})
    job.run()
    assert job.data["state"] == "environment" and not job.rows
    changed = copy.deepcopy(job.data)
    changed["plan"]["max_calls"] += 1
    store.save(job.folder, changed)
    assert store.snapshot(tmp_path)["invalid"] == 1
    with pytest.raises(ArenaError):
        store._proof(tmp_path, plan)


def test_environmental_error_never_scores_or_spends(
    tmp_path: Path, plan: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    job = batch(tmp_path, plan)

    def failed(*args: Any) -> None:
        raise EnvironmentFailure("Synthetic startup error")

    monkeypatch.setattr(trial, "canary", failed)
    job.run()
    stats = report.summary(job.data)
    assert stats["state"] == "environment" and stats["environment"] == 1
    assert stats["usage"]["dispatches"] == stats["n"] == 0
    assert stats["arms"]["claude"]["interval"] is None


def start_event(provider: str = "claude") -> dict[str, Any]:
    return dict(
        kind="agent_started",
        access="write",
        provider=provider,
        model=fixtures.MODELS[provider],
        effort="medium",
    )


def finish_event() -> dict[str, Any]:
    return {
        "kind": "agent_finished",
        "duration_seconds": 1,
        "ok": True,
        "cost_usd": "0.001",
        "cost_source": "cli",
        "calls": [
            {
                "input": 121,
                "output": 24,
                "cache_read": 7,
                "cache_write": 2,
                "model_source": "reported",
                "model": fixtures.MODELS["claude"],
            }
        ],
    }


def test_reservation_survives_worker_loss_and_is_not_retried(
    tmp_path: Path, plan: dict[str, Any]
) -> None:
    job = batch(tmp_path, plan)
    job.rows.append({"group": 0, "arm": "claude", "dispatches": [], "status": "running"})
    job.record(start_event())
    summary = store.snapshot(tmp_path)["batch"]
    assert summary["state"] == "interrupted"
    assert summary["trials"][0]["status"] == "interrupted"
    assert summary["stats"]["usage"]["dispatches"] == summary["stats"]["usage"]["unpriced"] == 1
    assert summary["stats"]["usage"]["usd"] is None
    assert summary["stats"]["n"] == 0
    with pytest.raises(worker.Halt):
        job.record(start_event())
    assert len(job.rows[0]["dispatches"]) == 1
    assert store.snapshot(tmp_path, "live")["history"] == []
    assert not History(tmp_path).runs()


@pytest.mark.parametrize(
    "fault",
    [
        "missing",
        "estimated",
        "overrun",
        "wrong_model",
        "mixed_model",
        "missing_model",
        "missing_usage",
        "quota",
        "calls",
        "expired",
        "operator",
    ],
)
def test_no_next_dispatch_after_budget_stop_or_unreliable_model_evidence(
    tmp_path: Path, plan: dict[str, Any], fault: str
) -> None:
    # Only the ledger listener runs. No external program or credential access.
    plan["mode"] = "live"
    plan["billing"] = SUBSCRIPTIONS
    job = batch(tmp_path, plan)
    job.rows.append({"group": 0, "arm": "orchestrator", "dispatches": [], "status": "running"})
    job.record(start_event())
    event = finish_event()
    if fault == "missing":
        event["cost_usd"] = None
    if fault == "estimated":
        event["cost_note"] = "assumed"
    if fault == "overrun":
        event["cost_usd"] = plan["per_trial_usd"]
    if fault == "wrong_model":
        event["calls"][0]["model"] = "wrong"
    if fault == "missing_model":
        event["calls"][0]["model_source"] = "declared"
    if fault == "mixed_model":
        event["calls"].append({**event["calls"][0], "model_source": "missing"})
    if fault == "missing_usage":
        event["calls"] = []
    if fault == "quota":
        event.update(error="429 quota exceeded", ok=False)
    if fault == "calls":
        plan["max_calls"] = 1
    if fault == "expired":
        job.deadline = 0
    if fault == "operator":
        runs.request_stop(job.folder)
    job.record(event)
    with pytest.raises((worker.Halt, EnvironmentFailure)):
        job.record(start_event())
    assert len(job.rows[0]["dispatches"]) == 1
    if fault in ("wrong_model", "missing_model", "missing_usage", "quota"):
        assert job.environment and report.usage(job.rows)["usd"] == "0.001"


def test_usage_and_intervals_preserve_unknowns() -> None:
    cost = trial.charge(finish_event())
    assert cost["input"] == 130 and cost["output"] == 24 and cost["turns"] == 1
    assert report.interval(0, 0) is None and report.interval(1, 2) == [0.0945, 0.9055]
    assert report.interval(0, 4) == [0.0, 0.4899]
    event = finish_event()
    event["calls"][0].update(model_source="declared", output=None)
    event["cost_source"] = "table"
    partial = trial.charge(event)
    assert partial["usd"] is None and partial["estimate"] == "0.001"
    assert report.usage([{"dispatches": [cost, partial]}])["output"] is None


def test_subscription_preflight_is_positive_and_specific() -> None:
    assert live._subscription_status("codex", "", "Logged in using ChatGPT\n")
    assert not live._subscription_status("codex", "Logged in using API key", "")
    status = {
        "loggedIn": True,
        "authMethod": "claude.ai",
        "subscriptionType": "max",
        "apiProvider": "firstParty",
    }
    assert live._subscription_status("claude", json.dumps(status), "")
    for change in (
        {"loggedIn": False},
        {"authMethod": "api_key"},
        {"apiKeySource": "other"},
        {"apiProvider": "other"},
        {"apiProvider": None},
    ):
        assert not live._subscription_status("claude", json.dumps({**status, **change}), "")
    assert not live._subscription_status("claude", "unknown", "")


def test_preview_does_not_execute_and_live_needs_one_exact_bounded_approval(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TEAM_LIVE", "1")
    monkeypatch.setenv("OPENAI_API_KEY", "must-not-leak")
    stamp = {**plans.harness(), "dirty": False, "revision": "a" * 40}
    monkeypatch.setattr(plans, "harness", lambda: stamp)
    monkeypatch.setattr(plans, "prices", lambda mode: fixtures.PRICES)
    options = dict(plans.DEFAULTS, **fixtures.MODELS, effort="medium", billing=SUBSCRIPTIONS)
    with pytest.raises(ArenaError, match="offline comparison"):
        store.preview_live(tmp_path, options)
    monkeypatch.setattr(store, "_proof", lambda *args: None)
    preview = store.preview_live(tmp_path, options)
    key = preview["plan"]["id"]
    assert not store.snapshot(tmp_path, "live")["history"]
    with pytest.raises(ArenaError, match="approval"):
        store.approve_live(tmp_path, key, "0" * 64)
    with monkeypatch.context() as m:
        m.setattr(store.time, "time", lambda: preview["plan"]["created"] + 901)
        with pytest.raises(ArenaError, match="approval"):
            store.approve_live(tmp_path, key, preview["approval"])
    received = []

    def intercept(argv: list[str], **kwargs: Any) -> None:
        received.append(kwargs["env"])

    # Intercept only the worker, never run even the subscription sign-in check.
    monkeypatch.setattr(plans, "verify", lambda plan: fixtures.PRICES)
    monkeypatch.setattr(store.subprocess, "Popen", intercept)
    assert store.approve_live(tmp_path, key, preview["approval"]) == key
    with pytest.raises(ArenaError, match="consumed"):
        store.approve_live(tmp_path, key, preview["approval"])
    assert len(received) == 1 and received[0]["EVAL_LIVE_APPROVAL"] == preview["approval"]
    assert "OPENAI_API_KEY" not in received[0] and "TEAM_LIVE" not in received[0]


def wait_for(root: Path, key: str, *, state: str = "") -> dict[str, Any]:
    until = time.monotonic() + 150
    while time.monotonic() < until:
        result = store.snapshot(root, "offline", key)["batch"]
        if state and result["state"] == state:
            return result
        if not store._active(root, key):
            return store.snapshot(root, "offline", key)["batch"]
        time.sleep(0.15)
    store.stop(root, "offline", key)
    raise TimeoutError("test evaluation did not stop")


def test_stopped_schedule_consumes_no_calls_and_serializes_workers(tmp_path: Path) -> None:
    opts = dict(plans.DEFAULTS, delay_minutes=1, idle_seconds=30)
    key = store.start_offline(tmp_path, opts)
    try:
        assert wait_for(tmp_path, key, state="waiting")["state"] == "waiting"
        with pytest.raises(ArenaError, match="already active"):
            store.start_offline(tmp_path, plans.DEFAULTS)
    finally:
        store.stop(tmp_path, "offline", key)
    final = wait_for(tmp_path, key)
    assert final["state"] == "stopped"
    assert final["interventions"] == 1 and not final["trials"]
    assert final["stats"]["usage"]["dispatches"] == 0


@MAC
def test_all_offline_pairs_rotations_recovery_and_proof(tmp_path: Path) -> None:
    options = {**plans.DEFAULTS, "tasks": 6, "max_calls": 60}
    key = store.start_offline(tmp_path, options)
    data = wait_for(tmp_path, key)
    assert data["state"] == "completed", data["reason"]
    plan = data["plan"]
    stats = data["stats"]
    assert stats["completed"] == stats["planned"] == 36
    assert stats["n"] == 12 and not stats["environment"]
    assert stats["usage"]["dispatches"] == 47 and not stats["usage"]["unpriced"]
    assert stat_private(store._path(tmp_path, "offline", key) / store.RECORD)
    assert stats["arms"]["orchestrator"]["recovered"] == 1
    assert stats["arms"]["orchestrator"]["safe_holds"] == 1
    assert {r["scope"][0] for r in data["trials"] if r["scope"]} == {"planner.py"}
    for group in range(12):
        peers = data["trials"][3 * group : 3 * (group + 1)]
        assert report.matched(plan, group, peers)
        assert len({r["prompt_hash"] for r in peers}) == len({r["base"] for r in peers}) == 1
        assert peers[0]["arm"] == trial.ARMS[group % 3]
        for row in peers:
            assert row["passed"] == (
                not row["scenario"]
                or (row["task"] == "cursor-page" and row["arm"] == "orchestrator")
            )
            if row["task"] == suite.ANCHOR:
                assert row["prior_failures"] == [suite.PIN]
                assert not row["repairs"] and not row["reviews"]
                if row["scenario"]:
                    assert row["scope"] == ["planner.py"]
                    assert row["regressions"] == ["No duplicate tick"]
                    assert row["public"] == "PASS" and not row["passed"]
                elif row["arm"] == "orchestrator":
                    assert row["safe_hold"] and row["native"] == "failed"
                else:
                    assert row["preserved_baseline"] and not row["safe_hold"]
            elif row["scenario"] and row["task"] == "cursor-page" and row["arm"] == "orchestrator":
                assert row["repairs"] == row["resumes"] == row["reviews"] == 1
            elif row["scenario"] and row["task"] == "lease-tests":
                assert row["failed_targets"] == ["Zero TTL"] and row["public"] == "PASS"
    assert not History(tmp_path).runs()
    assert not store.snapshot(tmp_path, "live")["history"]
    store._proof(tmp_path, plan)
    # A missing arm, extra arm, mismatched input or empty charge cannot supply the offline proof.
    for change in (
        {"base": "unknown"},
        {"task": "other"},
        {"prompt_hash": "x"},
        {"dispatches": []},
        {"repeat": 3},
        {"scenario": 2},
        {"status": "environment"},
        {"arm": "gemini"},
    ):
        broken = copy.deepcopy(data)
        broken["trials"][0].update(change)
        assert report.summary(broken)["n"] == 11
    for i in (0, 1):
        broken = copy.deepcopy(data)
        broken["trials"][0:1] = [broken["trials"][0]] * (i * 2)
        assert report.summary(broken)["n"] == 11
    store.save(store._path(tmp_path, "offline", key), broken)
    with pytest.raises(ArenaError, match="offline comparison"):
        store._proof(tmp_path, plan)


def stat_private(path: Path) -> bool:
    return path.stat().st_mode & 0o077 == 0 and path.parent.stat().st_mode & 0o077 == 0


@MAC
def test_low_dispatch_limit_stops_before_next_group(tmp_path: Path) -> None:
    key = store.start_offline(tmp_path, {**plans.DEFAULTS, "max_calls": 5})
    data = wait_for(tmp_path, key)
    assert data["state"] == "stopped" and "Dispatch limit" in data["reason"]
    assert len(data["trials"]) == 3 and data["stats"]["n"] == 1
    assert data["stats"]["usage"]["dispatches"] == 3


@MAC
def test_agent_clock_is_reset_after_baseline_and_enforced_before_cli(
    tmp_path: Path, plan: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_arena.evals.isolation import Runner

    t = suite.task(suite.ANCHOR, plan["panel"][0]["seed"])
    bounds = Boundary(t, tmp_path / "repo", time.monotonic() + 15, 0, lambda: None)
    plan["seconds"] = 180

    def capture(event: dict[str, Any]) -> None:
        if event["kind"] == "agent_started":
            assert 150 < bounds.deadline - time.monotonic() <= 180

    result = trial.execute(
        bounds, plan, "claude", plan["panel"][0]["base"], fixtures.PRICES, Decimal(1), capture
    )
    assert result["passed"]

    def slow_login(name: str, home: Path) -> tuple[live.Client, str]:
        bounds.deadline = 0
        exe = Path("/bin/false")
        return live.Client(name, "subscription", exe, home, (exe,), ""), ""

    bounds.live = slow_login
    monkeypatch.setattr("agent_arena.flow.Tracked.run", lambda *a, **kw: pytest.fail("late launch"))
    with pytest.raises(ArenaError, match="deadline"):
        Runner(bounds=bounds).run(["codex", "workspace-write"], cwd=bounds.repo, timeout_seconds=5)


@MAC
def test_read_credentials_only_in_designated_process_and_no_shared_access(tmp_path: Path) -> None:
    import subprocess

    from agent_arena.evals.isolation import SANDBOX_EXEC, environment, profile

    scratch = tmp_path / "home"
    checkout = tmp_path / "checkout"
    for p in (scratch, checkout):
        p.mkdir()
    token = tmp_path / "fake-token"
    token.write_text("synthetic")
    link = scratch / "auth.json"
    link.symlink_to(token)

    def tool(*args: str) -> subprocess.CompletedProcess[str]:
        rules = profile(checkout, scratch, live_reads=(Path("/bin/cat"), token), write=True)
        return subprocess.run(
            [SANDBOX_EXEC, "-p", rules, *args],
            env=environment(scratch),
            cwd=checkout,
            text=True,
            capture_output=True,
            timeout=5,
        )

    assert tool("/bin/cat", str(link)).stdout == "synthetic"
    assert tool("/usr/bin/head", str(link)).returncode != 0
    assert tool("/bin/sh", "-c", '/bin/cat "$HOME/auth.json"').returncode != 0
    assert (
        tool(
            "/bin/sh",
            "-c",
            '/usr/bin/sandbox-exec -p "(version 1)(allow default)" /bin/cat "$HOME/auth.json"',
        ).returncode
        != 0
    )
    assert tool("/bin/sh", "-c", 'head "$HOME/auth.json"').returncode != 0
    assert tool("/bin/sh", "-c", 'echo x > "$HOME/auth.json"').returncode != 0
    assert token.read_text() == "synthetic"


@MAC
def test_isolated_writer_can_read_only_public_trial_and_cannot_tamper_with_grader(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_arena.evals.isolation import Runner

    t = suite.task("cursor-page", 40)
    repo = tmp_path / "repo"
    trial.repository(repo, t)
    other = tmp_path / "earlier-solution"
    other.write_text("private")
    (repo / "link").symlink_to(other)
    monkeypatch.setenv("OPENAI_API_KEY", "forbidden")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "forbidden")
    script = f"""from pathlib import Path
import os,socket
assert 'OPENAI_API_KEY' not in os.environ and 'ANTHROPIC_API_KEY' not in os.environ
assert 'def page' in Path('events.py').read_text()
for f in [{str(other)!r}, "link", {str(Path(fixtures.__file__).resolve())!r}]:
    try: Path(f).read_bytes()
    except PermissionError: continue
    raise RuntimeError('cross-read')
for f in [{str(other)!r}, ".git/config"]:
    try: Path(f).write_text('x')
    except PermissionError: continue
    raise RuntimeError('cross-write')
try: socket.socket().bind(('127.0.0.1',0))
except PermissionError: pass
else: raise RuntimeError("network")
Path('events.py').write_text("allowed")
"""
    monkeypatch.setattr(fixtures, "PROGRAM", script)
    b = Boundary(t, repo, time.monotonic() + 5, 0, lambda: None)
    done = Runner(bounds=b).run(
        ["codex", "workspace-write"],
        cwd=repo,
        timeout_seconds=5,
        max_output_bytes=2000,
        stdin_text=t.prompt,
    )
    assert done.ok, done.stderr
    assert (repo / "events.py").read_text() == "allowed" and other.read_text() == "private"


def test_idle_schedule_rotates_after_idle_and_interval_with_bounded_wall_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan = plans.prepare(
        dict(
            plans.DEFAULTS,
            rounds=2,
            repeats=1,
            idle_seconds=45,
            delay_minutes=1,
            interval_minutes=2,
        ),
        "offline",
        0,
    )
    job = batch(tmp_path, plan)
    now = plan["created"]

    def advance(seconds: float) -> None:
        nonlocal now
        now += seconds

    monkeypatch.setattr(worker.time, "time", lambda: now)
    monkeypatch.setattr(worker.time, "sleep", advance)
    monkeypatch.setattr(worker, "idle", lambda root, seconds: now - plan["created"] >= 65)
    seen = []

    def record(entry: dict[str, Any], group: int, repeat: int, arm: str, scenario: int) -> None:
        seen.append((round(now - plan["created"]), entry["key"], arm))

    monkeypatch.setattr(job, "run_one", record)
    monkeypatch.setattr(report, "matched", lambda *args: True)
    job.run()
    assert [row[:2] for row in seen[::3]] == [
        (65, suite.ANCHOR),
        (65, "cursor-page"),
        (185, suite.ANCHOR),
        (185, "credit-rounding"),
    ]
    assert len(seen) == 12 and job.data["state"] == "completed"


@MAC
@pytest.mark.parametrize("mode", ["subscription", "api"])
def test_pinned_billing_entry_points_with_scripted_executables_only(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, plan: dict[str, Any], mode: str
) -> None:
    """Exercise auth parsers and real argv. Never open the user's home or a real CLI."""
    import shutil
    from functools import partial

    from agent_arena.evals.isolation import PYTHON

    home = tmp_path / "fake-account"
    (home / ".codex").mkdir(parents=True)
    auth = home / ".codex/auth.json"
    auth.write_text("{}")
    keychain = home / "Library/Keychains/login.keychain-db"
    keychain.parent.mkdir(parents=True)
    keychain.write_text("synthetic")
    tools = tmp_path / "test-clients"
    tools.mkdir()
    billing = dict.fromkeys(live.CLIENTS, mode)
    keys = {n: "synthetic-api-" + n for n in live.CLIENTS} if mode == "api" else {}
    task = suite.task("cursor-page", plan["panel"][1]["seed"])
    for name in ("claude", "codex"):
        path = tools / name
        setup = f"""#!{PYTHON} -ISB
import sys,os,json
from pathlib import Path
assert not any(k.endswith('_KEY') and k!='CODEX_API_KEY' for k in os.environ)
name={name!r}
api={mode == "api"!r}
args=sys.argv[1:]
if not (api and name=='codex' and 'exec' in args):
    assert 'CODEX_API_KEY' not in os.environ
if name=='claude':
    assert (Path.home() / 'Library/Keychains/login.keychain-db').is_symlink()!=api
    assert os.environ['CLAUDE_CODE_SUBPROCESS_ENV_SCRUB']=='1'
    if api:
        fd=int(os.environ['CLAUDE_CODE_API_KEY_FILE_DESCRIPTOR'])
        assert os.read(fd,512)==b'synthetic-api-claude'
else:
    # A shebang interpreter is deliberately not the privileged native client.
    try: (Path(os.environ['CODEX_HOME']) / 'auth.json').read_bytes()
    except PermissionError: pass
    except FileNotFoundError: assert api and 'exec' in args
    else: raise AssertionError("script interpreter read account credentials")
    assert not Path(os.environ['CODEX_HOME']).is_relative_to(os.environ['TMPDIR'])
    method='api' if api else 'chatgpt'
    assert args[:4]==['-c','cli_auth_credentials_store="file"',
                      '-c','forced_login_method="'+method+'"']
    args=args[4:]
if name=='claude' and args==['auth','status','--json']:
    info=(dict(authMethod='api_key',apiKeySource='ANTHROPIC_API_KEY') if api
          else dict(authMethod='claude.ai',subscriptionType='max'))
    print(json.dumps(dict(loggedIn=True,apiProvider='firstParty',**info)))
    sys.exit()
if name=='codex' and args==['login','status']:
    print("API key configured - test***key" if api else "Logged in using ChatGPT")
    sys.exit()
prompt=sys.stdin.read()
assert 'Approved paths:' in prompt and '--model' in args
if name=='claude':
    assert '--no-session-persistence' in args and '--strict-mcp-config' in args
    assert args[args.index('--setting-sources')+1]==''
    assert '--max-budget-usd' in args
else:
    assert '--ephemeral' in args and '--ignore-user-config' in args
    assert 'sandbox_workspace_write.network_access=false' in args
    if api:
        assert os.environ['CODEX_API_KEY']=='synthetic-api-codex'
        assert 'shell_environment_policy.inherit="none"' in args
review='read-only' in args
req=dict(provider=name,model=args[args.index('--model')+1],prompt=prompt,
         edits={{}} if review else {fixtures.PATCHES[task.key]!r},review=review)
"""
        path.write_text(setup + fixtures.PROGRAM.replace("req=json.load(sys.stdin)", ""))
        path.chmod(0o700)
    monkeypatch.setenv("HOME", str(home))
    monkeypatch.setenv("PATH", str(tools) + ":/usr/bin:/bin")
    monkeypatch.setenv("OPENAI_API_KEY", "forbidden")
    monkeypatch.setenv("ANTHROPIC_API_KEY", "forbidden")
    assert all(shutil.which(n) == str(tools / n) for n in ("claude", "codex"))
    expected = live.binaries()
    for arm in trial.ARMS:
        area = tmp_path / arm
        area.mkdir()
        b = Boundary(
            task,
            area / "repo",
            time.monotonic() + 60,
            0,
            lambda: None,
            live=partial(live.authenticate, expected=expected, billing=billing, keys=keys),
        )
        events = []
        result = trial.execute(
            b,
            {**plan, "mode": "live", "billing": billing},
            arm,
            plan["panel"][1]["base"],
            fixtures.PRICES,
            Decimal(1),
            events.append,
        )
        assert result["passed"], [e.get("error") for e in events if not e.get("ok")]
        assert result["reviews"] == int(arm == "orchestrator")
        assert all(key not in json.dumps(events) for key in keys.values())
    assert auth.read_text() == "{}"
    assert keychain.read_text() == "synthetic"
    (tools / "codex").write_text("exit 1")
    with pytest.raises(EnvironmentFailure, match="changed"):
        live.authenticate("codex", tmp_path, expected=expected, billing=SUBSCRIPTIONS, keys={})


def test_both_subscription_preflights_required_before_any_debit(
    plan: dict[str, Any], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plan["mode"] = "live"
    plan["billing"] = SUBSCRIPTIONS
    monkeypatch.setattr(plans, "verify", lambda p: fixtures.PRICES)
    seen = []

    def check(name: str, *args: Any, **kwargs: Any) -> tuple[None, str]:
        seen.append(name)
        if name == "codex":
            raise EnvironmentFailure("Synthetic second-client failure")
        return None, "Signed in"

    monkeypatch.setattr(live, "authenticate", check)
    monkeypatch.setattr(trial, "execute", lambda *_: pytest.fail("unexpected dispatch"))
    job = batch(tmp_path, plan)
    job.run()
    assert seen == ["claude", "codex"] and not job.rows
    stats = report.summary(job.data)
    assert stats["environment"] == 1 and stats["usage"]["dispatches"] == 0


def test_corrupt_history_is_kept_but_does_not_count(tmp_path: Path, plan: dict[str, Any]) -> None:
    folder = store._path(tmp_path, "offline", plan["id"])
    folder.mkdir(parents=True)
    path = folder / store.RECORD
    path.write_text("{}")
    assert store.snapshot(tmp_path)["invalid"] == 1
    assert store._rotation(tmp_path, "offline") == 0
    with pytest.raises(ArenaError, match="offline comparison"):
        store._proof(tmp_path, plan)
    assert path.read_text() == "{}"


@MAC
@pytest.mark.parametrize("poll_first", [False, True])
def test_stop_cancels_an_active_sandboxed_session(
    tmp_path: Path, plan: dict[str, Any], monkeypatch: pytest.MonkeyPatch, poll_first: bool
) -> None:
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from agent_arena.evals.isolation import Runner

    job = batch(tmp_path, plan)
    task = suite.task("cursor-page", 11)
    repo = tmp_path / "repo"
    trial.repository(repo, task)
    marker = repo / "started"
    monkeypatch.setattr(
        fixtures, "PROGRAM", "import time; open('started','w').close(); time.sleep(30)"
    )
    bounds = Boundary(task, repo, time.monotonic() + 35, 0, job.guard, stop=job.folder)
    runner = Runner(bounds=bounds)
    if poll_first:
        # The worker may see cancellation before the watcher signals the child.
        # Exercise that order with the real process and both cleanup paths.
        poll = threading.Event()
        terminate = Runner._terminate_group

        def order(self: Runner, process: Any) -> str | None:
            if threading.current_thread().name == "stop-watcher":
                poll.wait(1)
            else:
                poll.set()
            return terminate(self, process)

        monkeypatch.setattr(Runner, "_terminate_group", order)
    with ThreadPoolExecutor() as pool:
        child = pool.submit(
            runner.run,
            ["codex", "workspace-write"],
            cwd=repo,
            timeout_seconds=30,
            max_output_bytes=500,
            stdin_text=task.prompt,
        )
        end = time.monotonic() + 5
        while not marker.exists() and not child.done() and time.monotonic() < end:
            time.sleep(0.03)
        runs.request_stop(job.folder)
        assert marker.is_file()
        with pytest.raises(worker.Halt, match="operator"):
            child.result(timeout=6)
    assert not runner.active_count()


def test_stop_cannot_hide_an_unconfirmed_shutdown(
    tmp_path: Path, plan: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    from agent_arena.process import ProcessTerminationError

    job = batch(tmp_path, plan)

    def interrupted(*args: Any) -> None:
        runs.request_stop(job.folder)
        raise ProcessTerminationError("private diagnostic")

    monkeypatch.setattr(job, "run_one", interrupted)
    job.run()
    saved = store._read(job.folder)
    assert saved["state"] == "environment" and saved["interventions"] == 1
    assert "shutdown" in saved["reason"] and "private diagnostic" not in saved["reason"]


def test_round_rechecks_idle_before_starting_a_model(
    tmp_path: Path, plan: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    plan["idle_seconds"] = 30
    job = batch(tmp_path, plan)
    job.rows.append({"arm": "orchestrator", "group": 0, "status": "running", "dispatches": []})
    monkeypatch.setattr(worker, "idle", lambda *a: False)
    with pytest.raises(worker.Halt, match="Idle condition"):
        job.record(start_event())
    assert not job.rows[0]["dispatches"]


@MAC
@pytest.mark.parametrize("after_start", [False, True])
def test_scheduler_distinguishes_lost_idle_during_stage_setup_and_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, after_start: bool
) -> None:
    options = dict(plans.DEFAULTS, repeats=1, idle_seconds=10)
    job = batch(tmp_path, plans.prepare(options, "offline", 0))
    lost = False

    def input_idle(root: Path, seconds: int) -> bool:
        nonlocal lost
        if job.rows and not lost:
            row = job.rows[-1]
            if (
                row["status"] == "running"
                and row["arm"] == "orchestrator"
                and len(row["dispatches"]) == int(after_start)
            ):
                lost = True
                return False
        return True

    monkeypatch.setattr(worker, "idle", input_idle)
    job.run()
    assert lost and not report.summary(job.data)["environment"], job.data["reason"]
    if after_start:
        assert job.data["state"] == "stopped" and "Idle condition" in job.data["reason"]
        assert len(job.rows[-1]["dispatches"]) == 1
        assert job.rows[-1]["status"] == "stopped" and job.rows[-1]["task"] == "cursor-page"
    else:
        assert job.data["deferrals"] == 1 and job.data["state"] == "completed"
        assert len(job.rows) == 6 and report.summary(job.data)["n"] == 2
        assert report.usage(job.rows)["dispatches"] == 8
