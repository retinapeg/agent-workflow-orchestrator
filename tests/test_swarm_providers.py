from __future__ import annotations

import hashlib
import json
import stat
import sys

import pytest

from agent_arena.process import ProcessRunner
from agent_arena.providers import swarm_cli

ANSWER = {"answer": "42", "proposals": [], "evidence": ["calculated"]}
PROMPT = json.dumps({"round": 0, "role": "solver", "objective": "6 times 7"})


def fake_cli(tmp_path, monkeypatch, name, auth, response, *, code=0, stderr="", roles=("solver",)):
    monkeypatch.setenv(f"ARENA_{name.upper()}_OVERAGE_DISABLED", "1")
    executable = tmp_path / name
    script = f"""#!{sys.executable}
import json, os, pathlib, sys
if "--version" in sys.argv:
    print("cli 1.2.3")
elif "status" in sys.argv:
    print({auth!r})
else:
    assert "USER_API_KEY" not in os.environ and "ANTHROPIC_API_KEY" not in os.environ
    assert "OPENAI_API_KEY" not in os.environ and "GOOGLE_APPLICATION_CREDENTIALS" not in os.environ
    assert not pathlib.Path("hidden-score").exists()
    assert json.load(sys.stdin)["role"] in {roles!r}
    if {name!r} == 'claude':
        assert "" == sys.argv[sys.argv.index("--tools") + 1]
        flags = ("--safe-mode", "--restricted", "--strict-mcp-config")
        assert all(flag in sys.argv for flag in flags)
    if {name!r} == 'codex':
        assert 'forced_login_method="chatgpt"' in sys.argv
        assert 'default_permissions="swarm_text"' in sys.argv
        schema = pathlib.Path(sys.argv[sys.argv.index("--output-schema") + 1])
        assert json.loads(schema.read_text())["additionalProperties"] is False
    print({response!r})
    print({stderr!r}, file=sys.stderr)
    sys.exit({code})
"""
    executable.write_text(script)
    executable.chmod(0o700)
    monkeypatch.setenv("PATH", str(tmp_path))
    for key in (
        "USER_API_KEY",
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "GOOGLE_APPLICATION_CREDENTIALS",
    ):
        monkeypatch.setenv(key, "unrelated-secret")


def run(name, tmp_path, **kwargs):
    return swarm_cli.run_task(
        name,
        None,
        PROMPT,
        workspace=tmp_path,
        timeout_seconds=3,
        runner=kwargs.get("runner", ProcessRunner()),
        trace_dir=kwargs.get("trace_dir"),
    )


CLAUDE_AUTH = json.dumps(
    {
        "loggedIn": True,
        "authMethod": "claude.ai",
        "apiProvider": "firstParty",
        "subscriptionType": "max",
        "email": "private@example.test",
    }
)


def test_claude_subscription_result(tmp_path, monkeypatch):
    (tmp_path / "hidden-score").write_text("private")
    response = {
        "type": "result",
        "subtype": "success",
        "is_error": False,
        "structured_output": ANSWER,
        "modelUsage": {"claude-test": {}},
        "usage": {
            "input_tokens": 2,
            "output_tokens": 5,
            "cache_read_input_tokens": 10,
            "cache_creation_input_tokens": 3,
        },
        "total_cost_usd": 0.001,
    }
    fake_cli(tmp_path, monkeypatch, "claude", CLAUDE_AUTH, json.dumps(response))
    data = run("claude", tmp_path)
    assert data["status"] == "completed" and json.loads(data["text"]) == ANSWER
    assert data["model"] == "claude-test" and data["usage"]["total_tokens"] == 20
    assert data["usage"]["cached_input_tokens"] == 10 and data["usage"]["cache_write_tokens"] == 3
    assert data["cli_reported_cost_usd"] == 0.001 and data["cash_cost_usd"] is None
    assert "private@example" not in json.dumps(swarm_cli.probe("claude"))


def codex_events(answer):
    return "\n".join(
        json.dumps(ev)
        for ev in [
            {
                "type": "item.completed",
                "item": {"type": "agent_message", "text": json.dumps(answer)},
            },
            {"type": "turn.completed", "usage": {"input_tokens": 10, "output_tokens": 1}},
        ]
    )


def test_codex_result(tmp_path, monkeypatch):
    fake_cli(tmp_path, monkeypatch, "codex", "Logged in using ChatGPT", codex_events(ANSWER))
    data = run("codex", tmp_path)
    assert data["usage"]["total_tokens"] == 11 and json.loads(data["text"]) == ANSWER
    assert data["model"] is None


@pytest.mark.parametrize(
    ("name", "auth"),
    [
        ("claude", '{"loggedIn":true,"authMethod":"api_key"}'),
        ("codex", "Logged in using an API key"),
        ("gemini", "cached"),
    ],
)
def test_no_paid_fallback(tmp_path, monkeypatch, name, auth):
    fake_cli(tmp_path, monkeypatch, name, auth, "must not run")
    data = run(name, tmp_path)
    assert data["status"] == "failed" and data["error"].startswith("subscription_")
    assert data["usage"]["total_tokens"] is None


@pytest.mark.parametrize(
    "output",
    [
        codex_events({"answer": "42", "proposals": [], "evidence": [], "command": "no"}),
        codex_events({"answer": 42, "proposals": [], "evidence": []}),
        codex_events(ANSWER).splitlines()[0],
        '{"type":"item.started","item":{"type":"command_execution"}}\n' + codex_events(ANSWER),
    ],
)
def test_invalid_or_tool_using_reply_fails(tmp_path, monkeypatch, output):
    fake_cli(tmp_path, monkeypatch, "codex", "Logged in using ChatGPT", output)
    data = run("codex", tmp_path)
    assert data["status"] == "failed" and data["error"] == "invalid_response"


def test_rate_limit_is_classified(tmp_path, monkeypatch):
    fake_cli(tmp_path, monkeypatch, "codex", "Logged in using ChatGPT", "", code=1, stderr="429")
    assert run("codex", tmp_path)["error"] == "rate_limited"


def test_offline_refinement_and_cancellation(tmp_path):
    data = swarm_cli.run_task(
        "offline",
        None,
        '{"round":1}',
        runner=ProcessRunner(),
        workspace=tmp_path,
        timeout_seconds=1,
    )
    assert json.loads(data["text"])["answer"] == "42" and data["usage"]["input_tokens"] is None
    runner = ProcessRunner()
    runner.cancel_all()
    assert run("offline", tmp_path, runner=runner)["error"] == "cancelled"


def test_installed_codex_context_isolation(tmp_path, monkeypatch):
    """Capture a synthetic request at loopback. No real account, key or model call."""
    import http.server
    import shutil
    import threading

    executable = shutil.which("codex")
    if executable is None:
        pytest.skip("requires installed Codex CLI")
    cli_home = tmp_path / ".codex"
    cli_home.mkdir()
    (cli_home / "AGENTS.md").write_text("private-global-instructions-canary")
    monkeypatch.setenv("HOME", str(tmp_path))
    isolated = tmp_path / "empty-home"
    isolated.mkdir()
    cwd = tmp_path / "work"
    cwd.mkdir()
    env = swarm_cli._environment("codex", isolated)
    env["OPENAI_API_KEY"] = "public-fixture-only"
    requests = []

    class Capture(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            body = self.rfile.read(int(self.headers.get("Content-Length", 0)))
            if self.path.endswith("/responses"):
                requests.append(json.loads(body))
            self.send_response(400)
            self.end_headers()

    with http.server.HTTPServer(("127.0.0.1", 0), Capture) as endpoint:
        thread = threading.Thread(target=endpoint.serve_forever, daemon=True)
        thread.start()
        try:
            argv = swarm_cli._command("codex", executable, "gpt-6.1-sol", cwd)
            # Override *only* model transport/auth for this fixture.
            argv[-1:-1] = [
                "-c",
                'forced_login_method="api"',
                "-c",
                'model_provider="fixture"',
                "-c",
                'model_providers.fixture={name="local fixture",base_url='
                f'"http://127.0.0.1:{endpoint.server_port}/v1",env_key="OPENAI_API_KEY",'
                'wire_api="responses",supports_websockets=false,request_max_retries=0,'
                "stream_max_retries=0}",
                "--disable",
                "enable_request_compression",
            ]
            ProcessRunner().run(
                argv,
                cwd=cwd,
                env=env,
                stdin_text="Public transport fixture",
                timeout_seconds=20,
                max_output_bytes=4096,
            )
        finally:
            endpoint.shutdown()
            thread.join()
    assert requests
    for request in requests:
        assert "private-global-instructions-canary" not in json.dumps(request)
        assert not request.get("tools"), [
            tool.get("name", tool.get("type")) for tool in request["tools"]
        ]


@pytest.mark.parametrize(
    ("provider", "auth"), [("claude", CLAUDE_AUTH), ("codex", "Logged in using ChatGPT")]
)
def test_authenticated_provider_requires_local_overage_policy(
    tmp_path, monkeypatch, provider, auth
):
    fake_cli(tmp_path, monkeypatch, provider, auth, "must never run")
    monkeypatch.delenv(f"ARENA_{provider.upper()}_OVERAGE_DISABLED")
    status = swarm_cli.probe(provider)
    assert status["authentication"] == "subscription" and status["available"] is False
    assert run(provider, tmp_path)["error"] == "overage_unverified"


def test_structured_limit_event(tmp_path, monkeypatch):
    response = json.dumps({"type": "turn.failed", "error": {"message": "usage_limit_reached"}})
    fake_cli(tmp_path, monkeypatch, "codex", "Logged in using ChatGPT", response)
    assert run("codex", tmp_path)["error"] == "rate_limited"


def test_gemini_headless_protocol():
    # Field names from google-gemini/gemini-cli's JsonFormatter production tests.
    tokens = {
        "input": 8,
        "prompt": 10,
        "cached": 2,
        "candidates": 3,
        "thoughts": 5,
        "total": 18,
        "tool": 0,
    }
    data = {
        "response": json.dumps(ANSWER),
        "stats": {"models": {"gemini-test": {"tokens": tokens}}, "tools": {"totalCalls": 0}},
    }
    result = {}
    assert swarm_cli._parse("gemini", json.dumps(data), result) == ANSWER
    assert result == {
        "model": "gemini-test",
        "usage": {
            "input_tokens": 10,
            "output_tokens": 8,
            "total_tokens": 18,
            "cached_input_tokens": 2,
            "reasoning_tokens": 5,
        },
    }
    data["error"] = {"type": "TimeoutError", "code": "TIMEOUT", "message": "timed out"}
    with pytest.raises(ValueError):
        swarm_cli._parse("gemini", json.dumps(data), result)


def test_reject_undeclared_models_and_turns(tmp_path, monkeypatch):
    fake_cli(
        tmp_path,
        monkeypatch,
        "claude",
        CLAUDE_AUTH,
        json.dumps(
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "result": json.dumps(ANSWER),
                "modelUsage": {"a": {}, "b": {}},
            }
        ),
    )
    claude = run("claude", tmp_path)
    assert claude["error"] == "invalid_response" and claude["trace"]["events"] == ["result"]
    fake_cli(
        tmp_path,
        monkeypatch,
        "codex",
        "Logged in using ChatGPT",
        codex_events(ANSWER) + "\n" + codex_events(ANSWER),
    )
    codex = run("codex", tmp_path)
    assert codex["error"] == "invalid_response" and codex["usage"]["total_tokens"] is None
    assert len(codex["trace"]["stdout_capture_sha256"]) == 64
    assert ANSWER["answer"] not in codex["trace"]["events"]


def test_billed_failed_result_retains_usage(tmp_path, monkeypatch):
    response = {
        "type": "result",
        "subtype": "error",
        "is_error": True,
        "result": "partial",
        "usage": {
            "input_tokens": 2,
            "cache_read_input_tokens": 0,
            "cache_creation_input_tokens": 0,
            "output_tokens": 3,
        },
    }
    fake_cli(tmp_path, monkeypatch, "claude", CLAUDE_AUTH, json.dumps(response), code=1)
    result = run("claude", tmp_path)
    assert result["status"] == "failed" and result["text"] == ""
    assert result["usage"]["total_tokens"] == 5 and result["cash_cost_usd"] is None


def test_private_native_capture_on_failed_parse(tmp_path, monkeypatch):
    malformed = "public malformed answer\r\nwith π"
    fake_cli(
        tmp_path,
        monkeypatch,
        "claude",
        CLAUDE_AUTH,
        malformed,
        stderr="Bearer public-credential-fixture",
    )
    (tmp_path / "capture").mkdir(mode=0o700)
    dest = tmp_path / "capture" / "attempt"
    result = run("claude", tmp_path, trace_dir=dest)
    assert (
        result["error"] == "invalid_response" and result["trace"]["local_retention"] == "redacted"
    )
    manifest = json.loads((dest / "manifest.json").read_bytes())
    actual = (malformed + "\n").encode()
    assert (dest / "stdout").read_bytes() == actual
    assert (dest / "stderr").read_bytes() == b"Bearer [REDACTED]\n"
    record = manifest["streams"]["stdout"]
    assert record["state"] == "exact" and record["stream_complete"]
    assert (
        record["observed_sha256"] == record["stored_sha256"] == hashlib.sha256(actual).hexdigest()
    )
    assert record["observed_bytes"] == record["stored_bytes"] == len(actual)
    assert "private@example.test" not in (dest / "stdout").read_text()
    assert stat.S_IMODE(dest.stat().st_mode) == 0o700
    assert all(stat.S_IMODE(p.stat().st_mode) == 0o600 for p in dest.iterdir())
    assert run("claude", tmp_path, trace_dir=dest)["error"] == "trace_unavailable"
    assert (dest / "stdout").read_bytes() == actual


@pytest.mark.parametrize(
    ("raw", "maximum", "state"),
    [
        (b"x" * 40, 12, "omitted_truncated"),
        (b"nonnative \xff", 70, "omitted_non_utf8"),
        (b'{"access_token": "synthetic-secret"}', 70, "omitted_sensitive"),
    ],
)
def test_exact_hash_retained_for_omitted_stream(tmp_path, raw, maximum, state):
    from agent_arena.providers.native_trace import NativeTrace

    dest = tmp_path / "attempt"
    capture = NativeTrace(dest, maximum)
    runner = ProcessRunner()
    proc = runner.run(
        [sys.executable, "-I", "-c", "import sys; sys.stdout.buffer.write(" + repr(raw) + ")"],
        cwd=tmp_path,
        timeout_seconds=3,
        max_output_bytes=maximum,
        on_output=capture.observe,
    )
    assert capture.finish(proc) == "partial"
    fields = json.loads((dest / "manifest.json").read_text())["streams"]["stdout"]
    assert fields["state"] == state and fields["observed_sha256"] == hashlib.sha256(raw).hexdigest()
    assert fields["stored_bytes"] is None and not (dest / "stdout").exists()


def test_reject_untrusted_trace_paths(tmp_path):
    root = tmp_path / "shared"
    root.mkdir()
    root.chmod(0o755)  # Construct the same public-directory fixture under a private umask.
    assert run("offline", tmp_path, trace_dir=root / "try")["error"] == "trace_unavailable"
    root.chmod(0o700)
    link = tmp_path / "link"
    link.symlink_to(root)
    assert run("offline", tmp_path, trace_dir=link / "try")["error"] == "trace_unavailable"
    assert not (root / "try").exists()


def test_heterogeneous_graph_through_terminal_with_only_fake_clis(tmp_path, monkeypatch, capsys):
    from agent_arena.cli import main
    from agent_arena.control.swarm import digest

    # The child environment has access to these two fixture executables only.
    # No installed native client, real credential home or account is reachable.
    monkeypatch.setenv("HOME", str(tmp_path))
    fake_cli(
        tmp_path,
        monkeypatch,
        "claude",
        CLAUDE_AUTH,
        json.dumps(
            {
                "type": "result",
                "subtype": "success",
                "is_error": False,
                "modelUsage": {"claude-fixture": {}},
                "result": json.dumps(ANSWER),
            }
        ),
        roles=("mathematical_reasoner", "critic"),
    )
    fake_cli(
        tmp_path,
        monkeypatch,
        "codex",
        "Logged in using ChatGPT",
        codex_events(ANSWER),
        roles=("independent_solver", "synthesiser"),
    )
    base = ["swarm", "--home", str(tmp_path / "ledger")]
    assert (
        main(
            [
                *base,
                "submit",
                "Multiply 6 by 7",
                "--agent",
                "claude:mathematical_reasoner",
                "--agent",
                "codex",
                "--critic",
                "claude",
                "--synthesiser",
                "codex",
                "--answer-sha256",
                digest("42"),
            ]
        )
        == 0
    )
    run = capsys.readouterr().out.strip()
    assert main([*base, "start", run]) == 0
    assert json.loads(capsys.readouterr().out)["answer"] == "42"
    assert main([*base, "export", run]) == 0
    export = json.loads(capsys.readouterr().out)
    assert export["graph"]["state"] == "verified"
    assert [a["provider"] for a in export["attempts"]] == ["claude", "codex", "claude", "codex"]
    inputs = [json.loads(a["prompt"])["inputs"] for a in export["attempts"]]
    assert [len(records) for records in inputs] == [0, 0, 2, 3]
    assert all(a["result"]["worker_confirmed"] for a in export["attempts"])
    assert "private@example" not in json.dumps(export)
