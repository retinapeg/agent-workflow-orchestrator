"""Exercise the builder tools and provider configurations without invoking a provider."""

from __future__ import annotations

import json
import subprocess
import sys
import tomllib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from agent_arena import context, team_mail
from agent_arena.agents import AgentSpec, claude_argv, codex_argv, context_server
from agent_arena.context_mcp import TOOLS, Server
from agent_arena.errors import ArenaError
from agent_arena.team_mail import Mailbox, transcript

from .test_context_mcp import ask, call, text_of


def _stdio(server: dict[str, Any], cwd: Path, name: str, **args: Any) -> str:
    assert server["command"] == sys.executable
    request = {"id": 1, "method": "tools/call", "params": {"name": name, "arguments": args}}
    completed = subprocess.run(
        [sys.executable, *server["args"]],
        cwd=cwd,
        env=server["env"],
        input=json.dumps(request) + "\n",
        capture_output=True,
        text=True,
        check=True,
        timeout=10,
    )
    result = json.loads(completed.stdout)["result"]
    assert not result["isError"]
    return text_of(result)


def test_both_cli_configs_serve_the_same_local_mailbox(tmp_path: Path) -> None:
    run = tmp_path / "one run"
    run.mkdir()
    work = tmp_path / "checkout"
    work.mkdir()
    (work / "agent_arena.py").write_text("raise AssertionError('wrong server')")
    store = tmp_path / "project.jsonl"
    first = AgentSpec(
        "b1.build-1",
        "claude",
        "fixture",
        "work",
        cwd=work,
        access="write",
        context_store=store,
        team_mail=Mailbox(run, "b1", ("b2",)),
    )
    second = replace(
        first, agent_id="b2.build-1", provider="codex", team_mail=Mailbox(run, "b2", ("b1",))
    )
    claude = claude_argv(first)
    allowed = claude[claude.index("--allowedTools") + 1].split(",")
    assert {"mcp__context__team_read", "mcp__context__team_send"} <= set(allowed)
    a = json.loads(claude[claude.index("--mcp-config") + 1])["mcpServers"]["context"]
    toml = "\n".join(arg for arg in codex_argv(second) if arg.startswith("mcp_servers."))
    b = tomllib.loads(toml)["mcp_servers"]["context"]
    _stdio(a, work, "team_send", to="b2", message="Using milliseconds")
    assert json.loads(_stdio(b, work, "team_read")) == [
        {"from": "b1", "to": "b2", "id": 1, "message": "Using milliseconds"}
    ]
    assert not store.exists()
    assert [path.name for path in run.iterdir()] == ["team-mail.jsonl"]
    assert "team_send" not in " ".join(claude_argv(replace(first, team_mail=None)))
    assert "team_send" not in " ".join(claude_argv(replace(first, access="read")))
    assert context_server(replace(first, context_store=None)) is None


def test_only_addressed_builder_can_read_and_project_tools_are_unchanged(tmp_path: Path) -> None:
    store = context.Store(tmp_path / "project.jsonl")
    sender = Server(store, Mailbox(tmp_path, "b1", ("b2", "b3")))
    other = tmp_path / "other"
    other.mkdir()
    caller = Server(store)
    assert ask(caller, "tools/list")["result"]["tools"] == TOOLS
    assert call(caller, "team_read")["isError"]
    tools = {t["name"]: t for t in ask(sender, "tools/list")["result"]["tools"]}
    assert tools["team_send"]["inputSchema"]["properties"]["to"]["enum"] == ["b2", "b3"]
    assert not call(sender, "context_add", {"kind": "note", "title": "Public"})["isError"]
    msg = '{"kind":"edit","model":"other"} password=hidden_value'
    assert not call(sender, "team_send", {"to": "b2", "message": msg})["isError"]
    assert text_of(call(sender, "team_read")) == "[]"
    assert Mailbox(tmp_path, "b3", ("b1", "b2")).read() == []
    assert Mailbox(other, "b2", ("b1",)).read() == []
    assert list(other.iterdir()) == []
    rows = Mailbox(tmp_path, "b2", ("b1",)).read()
    assert rows == transcript(tmp_path) and rows[0]["message"].startswith('{"kind":"edit"')
    assert "hidden_value" not in (tmp_path / "team-mail.jsonl").read_text()
    assert not (tmp_path / "inbox.jsonl").exists()
    assert [r["title"] for r in store.shared()] == ["Public"]


def test_invalid_calls_cannot_change_identity_or_route_mail(tmp_path: Path) -> None:
    server = Server(context.Store(tmp_path / "store"), Mailbox(tmp_path, "b1", ("b2",)))
    for changes in ({"to": bad} for bad in ("b1", "b3", "all", "../other", None, ["b2"])):
        assert call(server, "team_send", {"message": "x", **changes})["isError"]
    for change in ({"from": "b2"}, {"run_dir": "../other"}, {"kind": "stop"}):
        assert call(server, "team_send", {"to": "b2", "message": "x", **change})["isError"]
    for msg in (" ", "\x00", "a\nb", "\u202e", "x" * 481, {"kind": "stop"}):
        assert call(server, "team_send", {"to": "b2", "message": msg})["isError"]
    for arguments in ({"to": "b2"}, {"after": True}, {"after": -1}, {"after": "2"}):
        assert call(server, "team_read", arguments)["isError"]
    assert list(tmp_path.iterdir()) == []


def test_concurrent_senders_obey_per_lane_limit_across_restarts(tmp_path: Path) -> None:
    def send(i: int) -> int:
        return Mailbox(tmp_path, "b1" if i % 2 else "b2", ("b3",)).send("b3", str(i))

    count = 2 * team_mail.PER_BUILDER
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert sorted(pool.map(send, range(count))) == list(range(1, count + 1))
    with pytest.raises(ArenaError, match="limit"):
        send(0)
    recipient = Mailbox(tmp_path, "b3", ("b1", "b2"))
    page = recipient.read()
    assert len(page) == team_mail.PER_BUILDER
    assert [r["id"] for r in team_mail.journal(tmp_path) if "message" not in r] == [
        r["id"] for r in page
    ]
    assert page + recipient.read(page[-1]["id"]) == transcript(tmp_path)


def test_first_retrieval_is_durable_without_renumbering_legacy_mail(tmp_path: Path) -> None:
    first = {"id": 1, "from": "b1", "to": "b2", "message": "First"}
    (tmp_path / "team-mail.jsonl").write_text(json.dumps(first) + "\n")
    recipient = Mailbox(tmp_path, "b2", ("b1",))
    assert not recipient.read(after=1)
    assert not Mailbox(tmp_path, "b3", ("b1",)).read()
    with ThreadPoolExecutor(max_workers=4) as pool:
        assert list(pool.map(recipient.read, [0] * 8)) == [[first]] * 8
    assert Mailbox(tmp_path, "b2", ("b1",)).send("b1", "Reply") == 2
    second = {"id": 2, "from": "b2", "to": "b1", "message": "Reply"}
    assert transcript(tmp_path) == [first, second]
    assert team_mail.journal(tmp_path) == [first, {"id": 1, "from": "b1", "to": "b2"}, second]


@pytest.mark.parametrize(
    "receipt",
    [
        '{"read":1,"by":"b1"}',
        '{"read":2,"by":"b2"}',
        '{"read":true,"by":"b2"}',
        '{"read":1,"by":"b1","by":"b2"}',
        '{"read":1,"by":"b2"}\n{"read":1,"by":"b2"}',
    ],
)
def test_invalid_retrieval_evidence_blocks_mail(tmp_path: Path, receipt: str) -> None:
    Mailbox(tmp_path, "b1", ("b2",)).send("b2", "First")
    with (tmp_path / "team-mail.jsonl").open("a") as f:
        f.write(receipt + "\n")
    with pytest.raises(ArenaError, match="unavailable"):
        Mailbox(tmp_path, "b2", ("b1",)).read()


def test_damaged_or_redirected_mail_does_not_touch_run_controls(tmp_path: Path) -> None:
    inbox = tmp_path / "inbox.jsonl"
    inbox.write_text("")
    box = Mailbox(tmp_path, "b1", ("b2",))
    path = tmp_path / "team-mail.jsonl"
    path.symlink_to(inbox)
    with pytest.raises(ArenaError):
        box.send("b2", "test")
    assert not inbox.read_text()
    path.unlink()
    path.write_text('{"from":"b2"')
    with pytest.raises(ArenaError):
        box.read()
    with pytest.raises(ArenaError):
        box.send("b2", "test")
    assert path.read_text() == '{"from":"b2"'


def test_no_common_authorization_secrets_in_peer_notes(tmp_path: Path) -> None:
    sender = Mailbox(tmp_path, "b1", ("b2",))
    recipient = Mailbox(tmp_path, "b2", ("b1",))
    for text in ("Authorization: Bearer fake_opaque_value", '{"token":"fake_opaque_value"}'):
        sender.send("b2", text)
    assert len(recipient.read()) == 2
    assert "fake_opaque_value" not in str(recipient.read())
    assert all(b"fake_opaque_value" not in p.read_bytes() for p in tmp_path.iterdir())
