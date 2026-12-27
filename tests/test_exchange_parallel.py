"""Offline exchange across separate MCP processes serving the same project."""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from io import StringIO
from pathlib import Path
from threading import Barrier

import pytest

from agent_arena import context, context_mcp, team_mail
from agent_arena.agents import AgentSpec, context_server
from agent_arena.errors import ArenaError
from agent_arena.team_mail import Mailbox

from .test_context_mcp import call
from .test_team_mail import _stdio


def test_parallel_runs_share_project_records_but_never_peer_mail(tmp_path: Path) -> None:
    store = context.Store(tmp_path / "project.jsonl")
    runs = [tmp_path / "first", tmp_path / "second"]
    for run in runs:
        run.mkdir()
    boxes = [Mailbox(run, a, (b,)) for run in runs for a, b in (("b1", "b2"), ("b2", "b1"))]
    ready = Barrier(len(boxes), timeout=15)

    def exchange(box: Mailbox) -> None:
        run, lane = box.run_dir.name, box.lane
        (peer,) = box.peers
        work = tmp_path / f"{run}-{lane}"
        work.mkdir()
        server = context_server(
            AgentSpec(
                lane,
                "claude" if lane == "b1" else "codex",
                "fixture",
                "work",
                access="write",
                cwd=work,
                context_store=store.path,
                context_tags=(("TEAM_RUN", run), ("TEAM_STEP", lane)),
                team_mail=box,
            )
        )
        assert server is not None
        ready.wait()
        _stdio(server, work, "team_send", to=peer, message=f"only {run} {lane}")
        _stdio(server, work, "context_add", kind="note", title=f"shared {run} {lane}")
        ready.wait()
        for _ in range(2):
            (note,) = json.loads(_stdio(server, work, "team_read"))
            assert note["from"] == peer and note["to"] == lane
            assert note["message"] == f"only {run} {peer}"

    with ThreadPoolExecutor(max_workers=len(boxes)) as pool:
        list(pool.map(exchange, boxes))
    for run in runs:
        rows = team_mail.journal(run)
        assert [row["id"] for row in rows if "message" in row] == [1, 2]
        assert sorted(row["id"] for row in rows if "message" not in row) == [1, 2]
    assert sorted(
        (r["title"], r["source"]["run"], r["source"]["step"]) for r in store.shared()
    ) == sorted((f"shared {b.run_dir.name} {b.lane}", b.run_dir.name, b.lane) for b in boxes)


def test_a_redirected_run_cannot_send_or_mark_another_runs_mail_read(tmp_path: Path) -> None:
    run = tmp_path / "run"
    run.mkdir()
    Mailbox(run, "b1", ("b2",)).send("b2", "For this run")
    before = team_mail.journal(run)
    alias = tmp_path / "other"
    alias.symlink_to(run, target_is_directory=True)
    redirected = Mailbox(alias, "b2", ("b1",))
    with pytest.raises(ArenaError):
        redirected.read()
    with pytest.raises(ArenaError):
        redirected.send("b1", "Wrong run")
    assert team_mail.journal(run) == before


def test_ambiguous_requests_neither_route_mail_nor_create_receipts(tmp_path: Path) -> None:
    Mailbox(tmp_path, "b2", ("b1",)).send("b1", "Pending")
    before = team_mail.journal(tmp_path)
    requests = StringIO(
        '{"id":1,"method":"tools/call","params":{"name":"team_send",'
        '"arguments":{"to":"b2","to":"b3","message":"Ambiguous"}}}\n'
        '{"id":2,"method":"tools/call","params":{"name":"team_read",'
        '"arguments":{"after":1,"after":0}}}\n'
        '{"id":3,"method":"ping"}\n'
    )
    output = StringIO()
    box = Mailbox(tmp_path, "b1", ("b2", "b3"))
    context_mcp.serve(tmp_path / "store", requests, output, mailbox=box)
    first, second, ping = map(json.loads, output.getvalue().splitlines())
    assert first["error"]["code"] == second["error"]["code"] == -32700
    assert ping["id"] == 3 and ping["result"] == {}
    assert team_mail.journal(tmp_path) == before


def test_context_line_separators_do_not_hide_peer_records_or_break_retries(tmp_path: Path) -> None:
    store = context.Store(tmp_path / "store")
    body = "line\u2028paragraph\u2029next\u0085end"
    first = store.add("note", "Pasted text", body)
    second = store.add("note", "Another builder")
    assert store.shared() == [first, second]
    assert store.add("note", "Another builder") == second
    assert store.shared() == [first, second]


@pytest.mark.parametrize("tail", [b'{"title":"unfinished', b'{"title":"\xe2\x80'])
def test_incomplete_record_cannot_swallow_a_successful_write(tmp_path: Path, tail: bytes) -> None:
    store = context.Store(tmp_path / "store")
    first = store.add("note", "An earlier entry")
    with store.path.open("ab") as file:
        file.write(tail)
    before = store.path.read_bytes()
    result = call(context_mcp.Server(store), "context_add", {"kind": "note", "title": "New"})
    assert result["isError"]
    assert store.shared() == [first] and store.path.read_bytes() == before
