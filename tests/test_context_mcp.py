"""The shared record, served to an agent as MCP tools."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from agent_arena import __version__, context
from agent_arena.context_mcp import NOT_FOUND, NOTHING, TOOLS, Server


def make(tmp_path: Path) -> tuple[Server, context.Store]:
    store = context.Store(tmp_path / "project.jsonl")
    return Server(store), store


def ask(server: Server, method: str, params: dict[str, Any] | None = None) -> dict[str, Any]:
    reply = server.handle({"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}})
    assert reply is not None
    return reply


def call(server: Server, name: str, arguments: dict[str, Any] | None = None) -> dict[str, Any]:
    reply = ask(server, "tools/call", {"name": name, "arguments": arguments or {}})
    assert reply["id"] == 1
    result: dict[str, Any] = reply["result"]
    return result


def text_of(result: dict[str, Any]) -> str:
    text: str = result["content"][0]["text"]
    return text


def test_initialize_echoes_a_supported_version_and_falls_back_for_an_unknown_one(
    tmp_path: Path,
) -> None:
    server, _ = make(tmp_path)
    known = ask(server, "initialize", {"protocolVersion": "2024-11-05"})["result"]
    assert known["protocolVersion"] == "2024-11-05"
    assert known["capabilities"] == {"tools": {}}
    assert known["serverInfo"] == {"name": "team-context", "version": __version__}
    odd = ask(server, "initialize", {"protocolVersion": "1999-01-01"})["result"]
    assert odd["protocolVersion"] == "2025-06-18"
    assert ask(server, "initialize")["result"]["protocolVersion"] == "2025-06-18"


def test_a_notification_gets_no_reply_and_ping_gets_an_empty_one(tmp_path: Path) -> None:
    server, _ = make(tmp_path)
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/initialized"}) is None
    assert server.handle({"jsonrpc": "2.0", "method": "notifications/cancelled"}) is None
    assert server.handle({"jsonrpc": "2.0", "method": "no/such/thing"}) is None
    assert ask(server, "ping")["result"] == {}


def test_the_tool_list_names_the_three_tools_and_what_each_needs(tmp_path: Path) -> None:
    server, _ = make(tmp_path)
    tools = ask(server, "tools/list")["result"]["tools"]
    assert tools == TOOLS
    needs = {tool["name"]: tool["inputSchema"] for tool in tools}
    assert set(needs) == {"context_search", "context_get", "context_add"}
    for schema in needs.values():
        assert schema["type"] == "object"
        assert set(schema["required"]) <= set(schema["properties"])
    assert needs["context_search"]["required"] == ["query"]
    assert needs["context_get"]["required"] == ["id"]
    assert needs["context_add"]["required"] == ["kind", "title"]
    assert all(tool["description"] for tool in tools)


def test_an_agent_can_search_read_and_add_to_the_shared_record(tmp_path: Path) -> None:
    server, _ = make(tmp_path)
    ask(server, "initialize", {"clientInfo": {"name": "claude-code"}})
    added = call(server, "context_add", {"kind": "decision", "title": "Use sqlite for the cache"})
    assert added["isError"] is False
    record_id = text_of(added).removeprefix("Recorded as ").removesuffix(".")
    found = text_of(call(server, "context_search", {"query": "sqlite cache"}))
    assert found.startswith("1 of 1 shared entries match.")
    assert record_id in found
    whole = json.loads(text_of(call(server, "context_get", {"id": record_id})))
    assert whole["title"] == "Use sqlite for the cache"


def test_search_counts_matches_and_respects_limit_and_kinds(tmp_path: Path) -> None:
    server, store = make(tmp_path)
    for number in range(5):
        store.add("decision", f"Cache choice number {number}")
    store.add("note", "Cache warm-up takes a minute")
    store.add("note", "Unrelated: logging format")
    everything = text_of(call(server, "context_search", {"query": "cache"}))
    assert everything.splitlines()[0] == "6 of 7 shared entries match."
    assert len(everything.splitlines()) == 7
    few = text_of(call(server, "context_search", {"query": "cache", "limit": 2})).splitlines()
    assert few[0] == "2 of 7 shared entries match."
    assert "warm-up" in few[-1]  # the newest matching entry comes last
    notes = text_of(call(server, "context_search", {"query": "cache", "kinds": ["note"]}))
    assert notes.splitlines()[0] == "1 of 7 shared entries match."
    assert "warm-up" in notes
    assert "number 0" not in notes


def test_search_never_shows_a_private_record_and_says_when_nothing_matches(
    tmp_path: Path,
) -> None:
    server, store = make(tmp_path)
    store.add("decision", "Public choice about wombats")
    store.add("decision", "Secret plan about wombats", scope="private")
    found = text_of(call(server, "context_search", {"query": "wombats"}))
    assert "Public choice" in found
    assert "Secret plan" not in found
    assert text_of(call(server, "context_search", {"query": "zebra", "kinds": ["note"]})) == NOTHING


def test_search_refuses_a_limit_out_of_range(tmp_path: Path) -> None:
    server, _ = make(tmp_path)
    for bad in (0, 21, "3", True):
        assert call(server, "context_search", {"query": "x", "limit": bad})["isError"] is True


def test_get_returns_the_whole_record(tmp_path: Path) -> None:
    server, store = make(tmp_path)
    record = store.add(
        "plan", "Move the cache", "First the reader, then the writer.", paths=["a.py"]
    )
    result = call(server, "context_get", {"id": record["id"]})
    assert result["isError"] is False
    assert json.loads(text_of(result)) == record
    assert "\n  " in text_of(result)  # indented


def test_a_private_record_and_an_unknown_id_give_the_same_answer(tmp_path: Path) -> None:
    server, store = make(tmp_path)
    private = store.add("note", "Keep this to myself", scope="private")
    for wanted in (private["id"], "cdoesnotexist"):
        result = call(server, "context_get", {"id": wanted})
        assert result["isError"] is True
        assert text_of(result) == NOT_FOUND


@pytest.mark.parametrize("first_scope", context.SCOPES)
@pytest.mark.parametrize("legacy", [False, True])
def test_same_text_in_two_scopes_keeps_separate_ids_and_paths(
    tmp_path: Path, first_scope: str, legacy: bool
) -> None:
    server, store = make(tmp_path)
    note = {"kind": "note", "title": "Use metres"}
    paths = [first_scope + ".py"]
    if legacy:
        # The old store assigned this ID in either scope.
        first = {**note, "id": "c2a5c2bb6a68", "scope": first_scope, "paths": paths}
        store.path.write_text(json.dumps(first) + "\n")
    else:
        first = store.add(**note, scope=first_scope, paths=paths)

    private = store.add(**note, scope="private", paths=["private.py"])
    added = call(server, "context_add", {**note, "paths": ["project.py"]})
    assert not added["isError"]
    project_id = text_of(added).removeprefix("Recorded as ").removesuffix(".")
    assert project_id != private["id"]
    assert text_of(call(server, "context_get", {"id": private["id"]})) == NOT_FOUND
    project = json.loads(text_of(call(server, "context_get", {"id": project_id})))
    assert project["paths"] == ["project.py"] and private["paths"] == ["private.py"]
    reopened = context.Store(store.path)
    assert reopened.add(**note, scope=first_scope) == first
    assert len(reopened.records()) == 2
    assert context.export_bundle(reopened)["records"] == [project]


def test_conflicting_scopes_cannot_publish_private_text(tmp_path: Path) -> None:
    server, store = make(tmp_path)
    earlier = store.add("note", "Earlier")
    with store.path.open("a") as handle:
        handle.write(
            '{"id":"ambiguous","kind":"note","title":"Confidential",'
            '"scope":"private","scope":"project"}\n'
        )
    later = store.add("note", "Later")
    assert text_of(call(server, "context_get", {"id": "ambiguous"})) == NOT_FOUND
    assert text_of(call(server, "context_search", {"query": "confidential"})) == NOTHING
    assert context.export_bundle(store)["records"] == [earlier, later]


def test_add_records_who_said_it_and_where_from(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("TEAM_RUN", "run-7")
    monkeypatch.setenv("TEAM_STEP", "review")
    server, store = make(tmp_path)
    ask(server, "initialize", {"clientInfo": {"name": "codex"}})
    result = call(
        server,
        "context_add",
        {"kind": "verification", "title": "Tests pass", "paths": ["x.py"], "revision": "abc123"},
    )
    record = store.get(text_of(result).removeprefix("Recorded as ").removesuffix("."))
    assert record is not None
    assert record["scope"] == "project"
    assert record["source"] == {"by": "codex", "run": "run-7", "step": "review", "via": "mcp"}
    assert record["paths"] == ["x.py"]
    assert record["revision"] == "abc123"


def test_add_without_a_client_name_says_an_agent_and_cannot_make_a_private_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("TEAM_RUN", raising=False)
    monkeypatch.delenv("TEAM_STEP", raising=False)
    server, store = make(tmp_path)
    call(server, "context_add", {"kind": "note", "title": "Hello", "scope": "private"})
    (record,) = store.records()
    assert record["scope"] == "project"
    assert record["source"] == {"by": "an agent", "via": "mcp"}


def test_add_does_not_store_a_secret(tmp_path: Path) -> None:
    server, store = make(tmp_path)
    call(
        server,
        "context_add",
        {"kind": "note", "title": "Setup", "body": "token = sk-ant-ABCDEFGHIJKLMNOP1234"},
    )
    (record,) = store.records()
    assert "ABCDEFGHIJKLMNOP1234" not in record["body"]
    assert context.REMOVED in record["body"]


def test_a_bad_kind_is_a_failed_call_not_an_exception(tmp_path: Path) -> None:
    server, store = make(tmp_path)
    result = call(server, "context_add", {"kind": "gossip", "title": "Hm"})
    assert result["isError"] is True
    assert "a record is one of" in text_of(result)
    assert store.records() == []


def test_an_unknown_method_is_an_error_with_the_requests_id(tmp_path: Path) -> None:
    server, _ = make(tmp_path)
    reply = server.handle({"jsonrpc": "2.0", "id": "abc", "method": "resources/list"})
    assert reply is not None
    assert reply["id"] == "abc"
    assert reply["error"]["code"] == -32601


def test_an_unknown_tool_and_a_missing_argument_are_failed_calls(tmp_path: Path) -> None:
    server, _ = make(tmp_path)
    assert call(server, "context_delete", {"id": "x"})["isError"] is True
    assert call(server, "context_search")["isError"] is True
    assert call(server, "context_get", {})["isError"] is True
    assert call(server, "context_add", {"kind": "note"})["isError"] is True
    assert call(server, "context_add", {"kind": "note", "title": "t", "paths": "a.py"})["isError"]
    reply = ask(server, "tools/call", {"name": "context_get", "arguments": "nope"})
    assert reply["result"]["isError"] is True


def test_a_real_process_answers_each_request_once_and_exits_cleanly(tmp_path: Path) -> None:
    path = tmp_path / "project.jsonl"
    context.Store(path).add("decision", "Prefer plain files over a database")
    src = str(Path(__file__).resolve().parents[1] / "src")
    lines = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "clientInfo": {"name": "tester"}},
        },
        {"jsonrpc": "2.0", "method": "notifications/initialized"},
        {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
        {
            "jsonrpc": "2.0",
            "id": 3,
            "method": "tools/call",
            "params": {"name": "context_search", "arguments": {"query": "plain files"}},
        },
    ]
    process = subprocess.Popen(
        [sys.executable, "-m", "agent_arena.context_mcp", "--store", str(path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "PYTHONPATH": src},
    )
    assert process.stdin is not None
    assert process.stdout is not None
    process.stdin.write("".join(json.dumps(line) + "\n" for line in lines) + "not json\n")
    process.stdin.close()
    output = process.stdout.read().splitlines()
    assert process.wait(timeout=30) == 0
    replies = [json.loads(line) for line in output]
    assert len(replies) == 4  # three requests and one bad line; none for the notification
    assert [reply["id"] for reply in replies] == [1, 2, 3, None]
    assert replies[0]["result"]["serverInfo"]["name"] == "team-context"
    assert len(replies[1]["result"]["tools"]) == 3
    assert "Prefer plain files" in replies[2]["result"]["content"][0]["text"]
    assert replies[3]["error"]["code"] == -32700


def test_superseded_records_are_hidden_from_direct_lookup(tmp_path: Path) -> None:
    server, store = make(tmp_path)
    old = store.add("decision", "Use the old path")
    store.add("decision", "Use the new path", supersedes=old["id"])
    assert text_of(call(server, "context_get", {"id": old["id"]})) == NOT_FOUND
