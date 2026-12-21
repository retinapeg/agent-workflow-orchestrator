"""No real client, account, API or user run is used by these tests."""

from __future__ import annotations

import json
import os
import subprocess
import time
from pathlib import Path
from typing import Any

import pytest

from agent_arena import cli, runs
from agent_arena.errors import ArenaError
from agent_arena.evals import fixtures, live, plans, store, trial, worker
from agent_arena.evals.isolation import Boundary, EnvironmentFailure, Runner, environment, profile
from agent_arena.process import ProcessResult, ProcessRunner

from .test_evals import MAC, SUBSCRIPTIONS, batch

pytestmark = pytest.mark.usefixtures("offline_cli")
API = dict.fromkeys(live.CLIENTS, "api")
KEYS = {"claude": "canary-anthropic-key", "codex": "canary-openai-key"}
MIXED = {**SUBSCRIPTIONS, "codex": "api"}


@pytest.fixture(autouse=True)
def guard_inputs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    home = tmp_path / "account"
    for path in [home / ".codex/auth.json", home / "Library/Keychains/login.keychain-db"]:
        path.parent.mkdir(parents=True)
        path.write_text("private fixture")
    monkeypatch.setenv("HOME", str(home))
    for name, var in live.KEYS.items():
        monkeypatch.setenv(var, KEYS[name])
    monkeypatch.setenv("CODEX_API_KEY", "ignore-ambient-overrides")
    monkeypatch.setattr(
        live.http.client, "HTTPSConnection", lambda *a, **kw: pytest.fail("unexpected HTTPS")
    )


@pytest.fixture
def options(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    stamp = {**plans.harness(), "revision": "f" * 40, "dirty": False}
    monkeypatch.setattr(plans, "harness", lambda: stamp)
    monkeypatch.setattr(plans, "prices", lambda _: fixtures.PRICES)
    return {
        **plans.DEFAULTS,
        **fixtures.MODELS,
        "effort": "medium",
        "repeats": 1,
        "billing": SUBSCRIPTIONS,
    }


def test_legacy_failed_panel_is_frozen_until_a_real_debit(
    tmp_path: Path, options: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(store, "_proof", lambda *a: None)
    original = plans.prepare(options, "live", 0)
    original.pop("billing")
    original.pop("previous_plan")
    failed = batch(tmp_path, original)
    failed.save(state="environment", reason="Login unavailable.")
    old = (failed.folder / store.RECORD).read_bytes()
    assert store._rotation(tmp_path, "live") == 0
    other = {**options, "billing": MIXED}
    first = store.preview_live(tmp_path, other)
    for key, value in (("tasks", 3), ("repeats", 2), ("rounds", 2)):
        with pytest.raises(ArenaError, match="unstarted panel"):
            store.preview_live(
                tmp_path, {**other, key: value, "interval_minutes": 1, "idle_seconds": 30}
            )
    new = first["plan"]
    assert new["previous_plan"] == plans.digest(original)
    assert new["id"] != original["id"]
    assert new["rotation"] == original["rotation"] == 0
    assert new["panel"] == original["panel"]
    assert new["billing"] == MIXED
    assert [p["key"] for p in new["panel"]] == ["export-batches", "cursor-page"]
    assert new["size"] == 6
    assert (failed.folder / store.RECORD).read_bytes() == old
    concurrent = store.preview_live(tmp_path, other)
    retry = batch(tmp_path, new)
    retry.save(state="running", trials=[{"status": "running", "dispatches": []}])
    assert store._rotation(tmp_path, "live") == 0
    with pytest.raises(ArenaError, match="rotation changed"):
        store.approve_live(tmp_path, concurrent["plan"]["id"], concurrent["approval"])
    retry.save(state="environment", trials=[{"status": "environment", "dispatches": []}])
    assert store.preview_live(tmp_path, options)["plan"]["panel"] == original["panel"]
    retry.save(
        state="environment", trials=[{"status": "environment", "dispatches": [{"pending": True}]}]
    )
    assert store._rotation(tmp_path, "live") == 1
    assert store.preview_live(tmp_path, options)["plan"]["panel"][1]["key"] == "credit-rounding"
    assert (failed.folder / store.RECORD).read_bytes() == old


def test_changed_task_cannot_reuse_a_frozen_failure(options: dict[str, Any]) -> None:
    prior = plans.prepare(options, "live", 0)
    prior["panel"][0]["digest"] = "wrong"
    with pytest.raises(ArenaError, match="reproduced exactly"):
        plans.prepare(options, "live", 0, prior)


def test_billing_is_explicit_hash_bound_and_never_copied_to_worker_env(
    tmp_path: Path, options: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    for bad in (None, {"claude": "api"}, {"claude": "auto", "codex": "api"}, "api"):
        with pytest.raises(ArenaError, match="billing"):
            plans.prepare({**options, "billing": bad}, "live", 0)
    with pytest.raises(ArenaError):
        plans.prepare({**plans.DEFAULTS, "billing": API}, "offline", 0)
    monkeypatch.setattr(store, "_proof", lambda *a: None)
    preview = store.preview_live(tmp_path, {**options, "billing": MIXED})
    plan = preview["plan"]
    key = plan["id"]
    path = tmp_path / "_evals" / "proposals" / key
    assert all(token not in json.dumps(preview) for token in KEYS.values())
    path.write_text(json.dumps({**plan, "billing": SUBSCRIPTIONS}))
    with pytest.raises(ArenaError, match="approval"):
        store.approve_live(tmp_path, key, preview["approval"])
    legacy = {k: v for k, v in plan.items() if k != "billing"}
    path.write_text(json.dumps(legacy))
    with pytest.raises(ArenaError, match="billing"):
        store.approve_live(tmp_path, key, plans.digest(legacy))
    path.write_text(json.dumps(plan))
    seen = []

    def spawn(argv: list[str], **opts: Any) -> None:
        assert all(k not in opts["env"] for k in (*live.KEYS.values(), "CODEX_API_KEY"))
        assert all(token not in repr((argv, opts)) for token in KEYS.values())
        seen.append(json.loads(os.read(opts["stdin"], 4096)))

    monkeypatch.setattr(store.subprocess, "Popen", spawn)
    assert store.approve_live(tmp_path, key, preview["approval"]) == key
    assert seen == [{"codex": KEYS["codex"]}]
    written = store._path(tmp_path, "live", key) / store.RECORD
    assert all(token not in written.read_text() for token in KEYS.values())


def test_explicit_cli_modes_no_fallback_and_no_key_in_errors(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    for args in (
        [],
        ["--codex-billing", "api"],
        ["--billing", "subscription", "--claude-billing", "api"],
        ["--billing", "subscription", "--billing", "api"],
        ["--codex-billing", "api", "--codex-billing", "subscription", "--claude-billing", "api"],
    ):
        assert cli.main(["eval", "preflight", *args]) == 2
    assert "billing" in capsys.readouterr().err
    monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    assert live.selected_keys(API) == {}
    assert cli.main(["eval", "preflight", "--billing", "api"]) == 1
    output = capsys.readouterr().out
    assert all(v in output for v in live.KEYS.values())
    assert "ignore-ambient" not in output
    assert json.loads(output)["inference_calls"] == 0
    assert live.selected_keys(SUBSCRIPTIONS) == {}


def test_both_results_are_safe_on_failed_login(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    calls = []

    def client_status(self: ProcessRunner, argv: list[str], **kw: Any) -> ProcessResult:
        calls.append(Path(argv[3]).name)
        assert "CODEX_API_KEY" not in kw["env"]
        assert not any(name in kw["env"] for name in live.KEYS.values())
        assert argv[2].endswith("(deny network*)")
        assert all(k not in str(argv) for k in KEYS.values())
        return ProcessResult(
            tuple(argv), "", 1, False, 0.1, KEYS["claude"], KEYS["codex"], 1, 1, False, False
        )

    monkeypatch.setattr(ProcessRunner, "run", client_status)
    monkeypatch.setattr(live, "profile", lambda *a, **kw: "")
    assert (
        cli.main(
            ["eval", "preflight", "--claude-billing", "subscription", "--codex-billing", "api"]
        )
        == 1
    )
    captured = capsys.readouterr()
    assert all(key not in captured.out + captured.err for key in KEYS.values())
    assert calls == ["claude", "codex"]
    result = json.loads(captured.out)
    assert result["providers"]["claude"]["billing"] == "subscription"
    assert result["providers"]["codex"]["billing"] == "api"
    assert not result["ok"] and result["inference_calls"] == 0


@pytest.mark.parametrize(
    ("expires", "ok"),
    [
        (None, True),
        ("2000-01-01T00:00:00Z", False),
        (946684800000, False),
        (4102444800000, True),
        pytest.param(10**400, False, id="out-of-range"),
        ("2100-01-01T00:00:00+00:00", True),
        ("invalid", False),
    ],
)
def test_reported_max_sign_in_must_still_be_current(expires: object, ok: bool) -> None:
    status = json.dumps(
        dict(
            loggedIn=True,
            apiProvider="firstParty",
            authMethod="claude.ai",
            subscriptionType="max",
            loginExpiresAt=expires,
        )
    )
    assert live._subscription_status("claude", status, "") is ok


@pytest.mark.parametrize("verified", [True, False, None])
def test_cold_claude_home_gets_one_offline_confirmation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, verified: bool | None
) -> None:
    calls = []

    def status(self: ProcessRunner, argv: list[str], **kw: Any) -> ProcessResult:
        calls.append(kw["cwd"])
        assert argv[-3:] == ["auth", "status", "--json"]
        assert argv[2].endswith("(deny network*)")
        assert kw["env"].get("CLAUDE_CODE_TMPDIR") == kw["env"]["TMPDIR"]
        assert not set(live.KEYS.values()).intersection(kw["env"])
        (kw["cwd"] / ".claude.json").write_text("{}")
        ok = bool(verified) and len(calls) == 2
        out = json.dumps(
            {
                "loggedIn": ok,
                "apiProvider": "firstParty",
                "authMethod": "claude.ai" if ok else "none",
                "subscriptionType": "max" if ok else None,
            }
        )
        return ProcessResult(
            tuple(argv), "", int(not ok), False, 0.1, out, "", len(out), 0, False, False
        )

    monkeypatch.setattr(ProcessRunner, "run", status)
    monkeypatch.setattr(live, "profile", lambda *a, **kw: "")
    client = live.Client("claude", "subscription", tmp_path / "cli", tmp_path, (), "")
    if verified is None:

        def cancelled() -> None:
            raise worker.Halt("Stopped during status")

        with pytest.raises(worker.Halt, match="Stopped during status"):
            client.check(cancelled)
        assert calls == [tmp_path]
        return
    if verified:
        assert "Max" in client.check()
    else:
        with pytest.raises(EnvironmentFailure, match="unverified"):
            client.check()
    assert calls == [tmp_path, tmp_path]


@pytest.mark.parametrize("code", [200, 301, 401, 403, 429, 503, 0])
def test_api_preflight_only_gets_fixed_first_party_metadata(
    monkeypatch: pytest.MonkeyPatch, code: int
) -> None:
    requests = []

    class Connection:
        def __init__(self, host: str, timeout: int):
            self.host = host
            self.status = code
            assert 0 < timeout <= 10

        def request(self, method: str, path: str, headers: dict[str, str]) -> None:
            requests.append((method, self.host, path))
            if self.host == "api.anthropic.com":
                assert headers["x-api-key"] == KEYS["claude"]
                assert "Authorization" not in headers
            else:
                assert headers == {"Authorization": "Bearer " + KEYS["codex"]}
            if code == 0:
                raise OSError(KEYS["codex"])

        def getresponse(self) -> Connection:
            return self

        def read(self, n: int) -> bytes:
            assert n <= 1_000_000
            return json.dumps({"data": [], "sensitive": KEYS["claude"]}).encode()

        def close(self) -> None:
            pass

    monkeypatch.setattr(live.http.client, "HTTPSConnection", Connection)
    monkeypatch.setattr(live.Client, "check", lambda self, guard: "API key selected")
    result = live.preflight(API, live.selected_keys(API))
    assert requests == [
        ("GET", "api.anthropic.com", "/v1/models?limit=1"),
        ("GET", "api.openai.com", "/v1/models"),
    ]
    assert result["ok"] is (code == 200) and result["inference_calls"] == 0
    assert all(token not in json.dumps(result) for token in KEYS.values())


def test_preflight_honours_stop_during_status_before_metadata_or_next_client(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, options: dict[str, Any]
) -> None:
    plan = plans.prepare({**options, "billing": API}, "live", 0)
    job = batch(tmp_path, plan)
    job.keys = KEYS
    seen = []

    def stop(self: live.Client, guard: Any) -> str:
        seen.append(self.name)
        runs.request_stop(job.folder)
        return "API key selected"

    monkeypatch.setattr(live.Client, "check", stop)
    job.run()
    assert seen == ["claude"] and job.data["state"] == "stopped"
    assert not job.rows and job.data["interventions"] == 1


@MAC
def test_shell_cannot_use_keychain_or_read_private_client_state(tmp_path: Path) -> None:
    from agent_arena.coderun import SANDBOX_EXEC

    work, scratch = tmp_path / "work", tmp_path / "login"
    work.mkdir()
    scratch.mkdir()
    for state in (".codex", ".claude"):
        (scratch / state).mkdir()
        (scratch / state / "state").write_text("protected")
    keychain = Path.home() / "Library/Keychains/login.keychain-db"
    auth = Path.home() / ".codex/auth.json"
    (scratch / ".codex/auth.json").symlink_to(auth)
    link = scratch / "Library/Keychains/login.keychain-db"
    link.parent.mkdir(parents=True)
    link.symlink_to(keychain)
    rules = profile(work, scratch, live_reads=(Path("/bin/cat"), auth, keychain), write=True)

    def probe(*cmd: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [SANDBOX_EXEC, "-p", rules, *cmd],
            cwd=work,
            env=environment(scratch),
            capture_output=True,
            text=True,
            timeout=5,
        )

    assert probe("/bin/cat", str(scratch / ".codex/auth.json")).stdout == "private fixture"
    assert probe("/bin/cat", str(link)).returncode != 0
    for name in [
        ".codex/auth.json",
        ".codex/state",
        ".claude/state",
        "Library/Keychains/login.keychain-db",
    ]:
        assert probe("/usr/bin/head", str(scratch / name)).returncode != 0
        assert probe("/bin/sh", "-c", f'echo tamper > "$HOME/{name}"').returncode != 0
    assert probe("/bin/sh", "-c", "/usr/bin/security help").returncode != 0
    assert probe("/bin/sh", "-c", "echo ok > file").returncode == 0
    assert auth.read_text() == keychain.read_text() == "private fixture"


@MAC
def test_pre_dispatch_auth_failure_never_reserves_or_rotates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, options: dict[str, Any]
) -> None:
    job = batch(tmp_path, plans.prepare(options, "live", 0))
    seen = []

    def check(self: live.Client, guard: Any) -> str:
        seen.append(self.name)
        if len(seen) == 3:
            raise EnvironmentFailure("Expired local sign-in.")
        return "Login confirmed."

    monkeypatch.setattr(live.Client, "check", check)
    job.run()
    assert seen == ["claude", "codex", "claude"]
    assert job.data["state"] == "environment" and "Expired local" in job.data["reason"]
    assert len(job.rows) == 1 and job.rows[0]["dispatches"] == []
    assert store._rotation(tmp_path, "live") == 0
    assert all(token not in (job.folder / store.RECORD).read_text() for token in KEYS.values())


def _runner(tmp_path: Path, provider: str) -> tuple[Runner, Path]:
    from agent_arena.evals import suite

    repo = tmp_path / "synthetic"
    repo.mkdir()

    def login(name: str, home: Path) -> tuple[live.Client, str]:
        path = Path("/bin/false")
        return live.Client(name, "api", path, home, (path,), KEYS[provider]), "verified"

    boundary = Boundary(
        suite.task("cursor-page", 42), repo, time.monotonic() + 30, 0, lambda: None, live=login
    )
    return Runner(bounds=boundary), repo


def test_expiry_while_reserving_blocks_launch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner, repo = _runner(tmp_path, "codex")
    runner.bounds.before_launch = lambda: setattr(runner.bounds, "deadline", 0)
    monkeypatch.setattr("agent_arena.evals.isolation.profile", lambda *a, **kw: "")
    monkeypatch.setattr("agent_arena.flow.Tracked.run", lambda *a, **kw: pytest.fail("late launch"))
    with pytest.raises(ArenaError, match="deadline"):
        runner.run(["codex", "workspace-write"], cwd=repo, timeout_seconds=4)
    assert runner.bounds.timeout


@pytest.mark.parametrize("provider", live.CLIENTS)
@pytest.mark.parametrize("echo", [False, True])
def test_api_credential_channel_and_bounded_output_before_event_logs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, provider: str, echo: bool
) -> None:
    import tomllib

    runner, repo = _runner(tmp_path, provider)
    key = KEYS[provider]
    debits = []
    output = []
    runner.bounds.before_launch = lambda: debits.append(1)
    monkeypatch.setattr("agent_arena.evals.isolation.profile", lambda *a, **kw: "")

    def start(self: Any, argv: list[str], **opts: Any) -> ProcessResult:
        assert debits == [1]
        assert "on_output" not in opts
        assert all(v not in repr(argv) for v in KEYS.values())
        env = opts["env"]
        assert "OPENAI_API_KEY" not in env and "ANTHROPIC_API_KEY" not in env
        if provider == "claude":
            assert "CODEX_API_KEY" not in env
            assert env["CLAUDE_CODE_SUBPROCESS_ENV_SCRUB"] == "1"
            assert env["CLAUDE_CODE_PROVIDER_MANAGED_BY_HOST"] == "1"
            fd = int(env["CLAUDE_CODE_API_KEY_FILE_DESCRIPTOR"])
            assert opts["pass_fds"] == (fd,)
            assert os.read(fd, 512).decode() == key
        else:
            assert env["CODEX_API_KEY"] == key
            assert not opts["pass_fds"]
            config = tomllib.loads("\n".join(a for a in argv if "=" in a))
            assert config["forced_login_method"] == "api"
            shell = config["shell_environment_policy"]
            assert shell["inherit"] == "none"
            assert not any(k.endswith("_KEY") for k in shell["set"])
            assert (
                shell["set"]["HOME"] == env["HOME"]
                and not (Path(env["CODEX_HOME"]) / "auth.json").exists()
            )
        message = key if echo else "ok"
        return ProcessResult(
            tuple(argv), str(repo), 0, False, 0.1, message, "", len(message), 0, False, False
        )

    monkeypatch.setattr("agent_arena.flow.Tracked.run", start)

    def call() -> ProcessResult:
        return runner.run(
            [provider, "--tools", "Write", "workspace-write"],
            cwd=repo,
            timeout_seconds=5,
            on_output=lambda channel, chunk: output.append(chunk),
        )

    if echo:
        with pytest.raises(EnvironmentFailure, match="withheld") as exc:
            call()
        assert key not in str(exc.value) and not output
    else:
        assert call().stdout == "ok" and b"".join(output) == b"ok"
    assert debits == [1]


@MAC
def test_stage_propagates_budget_halt_after_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, options: dict[str, Any]
) -> None:
    from decimal import Decimal
    from functools import partial

    from agent_arena.evals import suite

    plan = plans.prepare(options, "live", 0)
    entry = plan["panel"][1]
    monkeypatch.setattr(live.Client, "check", lambda self, guard: "ok")

    def reject(event: dict[str, Any]) -> None:
        assert event["kind"] == "agent_started"
        raise worker.Halt("Dispatch limit reached.")

    login = partial(live.authenticate, expected=plan["executables"], billing=SUBSCRIPTIONS, keys={})
    b = Boundary(
        suite.task(entry["key"], entry["seed"]),
        tmp_path / "repo",
        time.monotonic() + 45,
        0,
        lambda: None,
        live=login,
    )
    with pytest.raises(worker.Halt, match="Dispatch limit"):
        trial.execute(b, plan, "orchestrator", entry["base"], fixtures.PRICES, Decimal(1), reject)
