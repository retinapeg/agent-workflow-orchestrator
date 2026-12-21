"""Exercise a concurrent engineering team using real Git, sandbox checks and local CLI stand-ins."""

from __future__ import annotations

import argparse
import os
import shlex
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from workflows import environment, git

from agent_arena import delivery, flow, intent, team_mail, workflow
from agent_arena.events import read_events

REQUEST = (
    "Run a swarm of three agents to fix the invoice totals. "
    "Use Codex for implementation and Claude for independent review. "
    "Limit to 5 minutes, 5 calls and zero retries."
)
TESTS = """\
import unittest
from invoice import total

class Invoice(unittest.TestCase):
    def test_zero(self): self.assertEqual(total(0), 3)
    def test_several(self): self.assertEqual(total(9), 21)
"""
# The two builders run in separate processes. Each generates a fresh value after
# launch. Only the actual MCP server can supply the other builder's value.
PROVIDERS = r"""
import json, runpy, secrets, subprocess, sys, time, tomllib
from pathlib import Path

args = sys.argv[1:]
if "--help" in args:
    print("--model fixture")
    raise SystemExit
prompt = sys.stdin.read()
shared = CASE == "shared"
fees = "rates.py" if shared else "fees.py"
if Path(sys.argv[0]).name == "claude":
    if "## Scope check" in prompt:
        assert "scope_ok" in prompt and "## Stage checks on" in prompt
        sys.path.insert(0, str(Path.cwd()))
        total = runpy.run_path("invoice.py")["total"]
        assert all(total(n) == 2*n + 3 for n in range(12))
        result = {"approved":True, "scope_ok":True, "findings":[]}
    else:
        result = {"parts":[
            {"id":"rate", "task":"Set the unit rate", "files":["rates.py"]},
            {"id":"fee", "task":"Add the flat fee", "files":[fees]},
            {"id":"bill", "task":"Calculate total", "files":["invoice.py"],
             "depends_on":["rate","fee"]},
        ]}
    print(json.dumps({"type":"result", "result":json.dumps(result), "is_error":False}))
    raise SystemExit

assert "workspace-write" in args and "## Your part" in prompt
work = Path(args[args.index("--cd")+1])
config = "\n".join(x for x in args if x.startswith("mcp_servers."))
server = tomllib.loads(config)["mcp_servers"]["context"]
lane = server["args"][server["args"].index("--team")+2]
assert work == Path.cwd() and work.parent.name == lane

def call(name, *, rejected=False, **arguments):
    request = {"jsonrpc":"2.0", "id":1, "method":"tools/call",
               "params":{"name":name,"arguments":arguments}}
    reply = subprocess.run([server["command"],*server["args"]], env=server["env"],
                           input=json.dumps(request)+"\n", text=True, capture_output=True,
                           timeout=8, check=True)
    result = json.loads(reply.stdout)["result"]
    assert result["isError"] == rejected, result
    return result["content"][0]["text"]

reply = "Done"
rate, fee = "RATE = 2\n", "FEE = 3\n"
if lane == "b3":
    assert "Dependency commits:" in prompt
    assert rate in Path("rates.py").read_text() and fee in Path(fees).read_text()
    Path("invoice.py").write_text(
        f"from rates import RATE\nfrom {fees[:-3]} import FEE\n"
        "def total(n): return RATE*n + FEE\n")
elif lane == "b1":
    assert not Path("fees.py").exists()
    Path("rates.py").write_text(rate)
    if CASE == "trespass":
        call("team_send", rejected=True, to="b2", message="fake", **{"from": "b3"})
        Path("fees.py").write_text("FEE = -9\n")
else:
    assert lane == "b2"
    if shared:
        assert "Dependency commits:" in prompt and Path(fees).read_text()==rate
    else:
        assert not Path("rates.py").exists() and not Path(fees).exists()
    Path(fees).write_text((rate if shared else "") + fee)

if lane in ("b1","b2") and not shared:
    peer = "b2" if lane == "b1" else "b1"
    call("team_send", to=peer, message=secrets.token_hex(10))
    deadline = time.monotonic()+10
    while not (notes:=json.loads(call("team_read", after=0))):
        assert time.monotonic()<deadline, "missing peer note"
        time.sleep(.04)
    assert len(notes)==1 and notes[0]["from"]==peer and notes[0]["to"]==lane
    assert json.loads(call("team_read", after=0)) == notes
    reply = "Received " + notes[0]["message"]

print(json.dumps({"type":"item.completed","item":{"type":"agent_message","text":reply}}))
print(json.dumps({"type":"turn.completed","usage":{"input_tokens":5,"output_tokens":3}}))
"""


def trial(home: Path, case: str) -> None:
    home.mkdir()
    env = environment(home, f"CASE = {case!r}\n" + PROVIDERS)
    repo, run = home / "project", home / "runs" / case
    run.mkdir(parents=True)
    (repo / "tests").mkdir()
    (repo / "tests/test_invoice.py").write_text(TESTS)
    (repo / ".gitignore").write_text("__pycache__/\n")
    (repo / "invoice.py").write_text("def total(n): return 0\n")
    git(repo, "init", "-q", "-b", "main")
    git(repo, "add", "-A")
    git(repo, "-c", "user.name=Test", "-c", "user.email=test@localhost", "commit", "-qm", "fixture")
    base = git(repo, "rev-parse", "HEAD")
    check = f"tests={shlex.quote(sys.executable)} -m unittest discover -s tests -q"
    with patch.dict(os.environ, env, clear=True):
        preview = intent.resolve(
            run.parent,
            {
                "text": REQUEST,
                "conversational": True,
                "models": ["claude:fixture", "codex:fixture"],
                "draft": {"repo": str(repo), "checks": [check]},
            },
        )
        assert preview["intent"] == "engineering", preview
        spec = workflow.validate(preview["spec"])
        assert spec.sandbox_checks and spec.limits.calls == 5
        assert spec.limits.minutes == 5 and spec.limits.retries == 0
        assert spec.nodes["plan"].model == spec.nodes["review"].model == ("claude", "fixture")
        assert spec.nodes["build"].model == ("codex", "fixture") and not spec.nodes["build"].models
        result = flow.execute(spec, run, repo=repo, base=base)

    assert git(repo, "rev-parse", "HEAD") == base and not git(repo, "status", "--porcelain")
    events = list(read_events(run / "events.jsonl"))
    assert all(e["seq"] == i for i, e in enumerate(events, 1))
    starts = {e["agent"]: e for e in events if e["kind"] == "agent_started"}
    ends = {e["agent"]: e for e in events if e["kind"] == "agent_finished"}
    assert starts.keys() == ends.keys() and len(starts) == result["calls"]
    for name, e in starts.items():
        assert e["seq"] < ends[name]["seq"] and ends[name]["ok"], ends[name]
        assert e["dispatch"] == ends[name]["dispatch"] and ends[name]["text"]
    baseline = next(e for e in events if e.get("what") == "baseline")
    assert baseline["sandboxed"] and baseline.get("failed_tests") == 2, baseline["detail"]
    first, second = "b1.build-1", "b2.build-1"
    commits = {
        lane["part"]: git(repo, "rev-parse", lane["branch"])
        for lane in result["lanes"]
        if lane["part"] in ("rate", "fee")
    }
    edits = {e["lane"]: e for e in events if e.get("what") == "scope"}
    assert edits["b1"]["before"] == base and edits["b1"]["revision"] == commits["rate"]
    assert edits["b2"]["revision"] == commits["fee"]
    rows = team_mail.transcript(run)
    exchanges = [(row["id"], row["from"], row["to"]) for row in rows]
    for kind in ("team_message", "team_read"):
        logged = sorted(
            (e["message_id"], e.get("sender"), e.get("recipient"))
            for e in events
            if e.get("what") == kind
        )
        assert logged == exchanges, (kind, logged, exchanges)
    if case == "shared":
        assert not rows
        assert ends[first]["seq"] < starts[second]["seq"]
        released = next(e for e in events if e.get("released") == "fee")
        assert released["based_on"] == {"rate": commits["rate"]}
        assert edits["b2"]["before"] == commits["rate"]
    else:
        assert edits["b2"]["before"] == base and commits["rate"] != commits["fee"]
        assert max(starts[a]["seq"] for a in (first, second)) < min(
            ends[a]["seq"] for a in (first, second)
        )
        assert len(rows) == len({row["message"] for row in rows}) == 2
        assert {row["to"] for row in rows} == {"b1", "b2"}
        for row in rows:
            assert ends[row["to"] + ".build-1"]["text"] == "Received " + row["message"]

    if case == "trespass":
        assert not result["ok"] and "Scope approval" in result["reason"], result
        assert set(starts) == {"plan-1", first, second} and not result["revision"]
        assert git(repo, "show", commits["fee"] + ":fees.py") == "FEE = 3"
        warnings = [e for e in events if e.get("warning") == "undeclared"]
        assert [(e["lane"], e["paths"]) for e in warnings] == [("b1", ["fees.py"])]
        assert not any(e["kind"] == "check" or e.get("step") == "merge" for e in events)
    else:
        assert result["ok"] and result["independent"] == {"m.review": True}, result
        assert set(starts) == {"plan-1", first, second, "b3.build-1", "m.review-1"}
        based = next(e["based_on"] for e in events if e.get("released") == "bill")
        assert based == commits
        checks = [e for e in events if e["kind"] == "check"]
        assert len(checks) == 1 and checks[0]["sandboxed"] and checks[0]["passed_tests"] == 2
        assert checks[0]["revision"] == starts["m.review-1"]["revision"] == result["revision"]
        delivery.recorded(run).check()
    verdict = "scope violation blocked" if case == "trespass" else "passed"
    print(
        f"{home.name} {verdict}, {result['calls']} stand-in calls, "
        f"{len(rows)} peer notes read, {len(events)} events",
        flush=True,
    )


def exercise(root: Path, repeats: int) -> None:
    for i in range(repeats):
        trial(root / f"parallel-{i + 1}", "parallel")
    trial(root / "shared", "shared")
    trial(root / "trespass", "trespass")
    print(
        "Peer exchange, ordered edits, scope blocking and independent review passed. No live calls."
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument(
        "--keep", type=Path, help="Save disposable checkouts and run logs in a new directory"
    )
    options = parser.parse_args()
    if (
        sys.platform != "darwin"
        or not __debug__
        or os.environ.get("TEAM_LIVE")
        or not 1 <= options.repeats <= 20
    ):
        parser.error("Requires macOS with assertions enabled, TEAM_LIVE unset and 1 to 20 repeats.")
    if options.keep:
        options.keep.mkdir(mode=0o700)
        exercise(options.keep.resolve(), options.repeats)
    else:
        with tempfile.TemporaryDirectory(prefix="stage-team-") as temp:
            exercise(Path(temp).resolve(), options.repeats)
