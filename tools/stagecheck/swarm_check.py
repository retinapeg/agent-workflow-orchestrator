"""Exercise Stage's request-to-delivery swarm path using two offline CLI doubles."""

from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError

from endurance import api
from workflows import app_server, environment

from agent_arena.events import read_events
from agent_arena.launch import INBOX
from agent_arena.version import implementation_stamp

# Both adapters receive their normal flags, prompts and streaming output formats.
# Only the verifier can accept the final result. Write no files in the working project.
FAKE = r"""
import json, sys, time
args = sys.argv[1:]
if "--help" in args:
    print("--model <model> e.g. 'haiku' or 'sonnet'")
    raise SystemExit
prompt = sys.stdin.read()
who = "codex" if "--cd" in args else "claude"
if "## The answer to check" in prompt:
    ok = prompt.rstrip().split("\n")[-1] == "FINAL ANSWER: 42"
    reply = json.dumps({"approved": ok, "findings": [] if ok else ["Wrong sum."]})
elif '"subtasks"' in prompt:
    reply = json.dumps({"subtasks":["Use tens and units.", "Use rounding."]})
elif "## Your team's reports" in prompt or "## Bounded peer challenges" in prompt:
    dissent = "---" if CASE == "missing dissent" else "None."
    agreement = "Only one worker finished." if CASE == "partial" else "Both sums agree."
    final = "FINAL ANSWER: " + ANSWER
    if CASE == "quote":
        final = "My answer is 43. A peer wrote\n`FINAL ANSWER: 42`"
    reply = ("## Evidence\n20 + 23 - 1.\n## Agreement\n" + agreement + "\n"
             "## Dissent\n" + dissent + "\n" + final)
else:
    challenge = "## Peers' frozen first reports" in prompt
    if DELAY and (who == DELAY) != challenge:
        # Sleep alone cannot enforce order when another CLI takes longer to start.
        from pathlib import Path
        time.sleep(0.25)
        ready = Path(__file__).parent / ("challenge.done" if challenge else "report.done")
        deadline = time.monotonic() + 15
        while not ready.exists():
            if time.monotonic() >= deadline:
                sys.exit("Peer did not finish in time.")
            time.sleep(0.01)
    if CASE == "partial" and who == "codex":
        sys.exit("Fixture worker failed.")
    reply = who + (" challenged the arithmetic." if challenge else " computed 20 + 23 - 1.")
    if CASE == "missing dissent" and challenge and who == "claude":
        reply = "I object that both methods use the same rounding step."
if "--cd" in args:
    print(json.dumps({"type":"item.completed","item":{"type":"agent_message","text":reply}}))
    print(json.dumps({"type":"turn.completed","usage":{"input_tokens":5,"output_tokens":3}}))
else:
    print(json.dumps({"type":"system","subtype":"init","model":"claude-fixture"}))
    print(json.dumps({"type":"result","result":reply,"is_error":False,"total_cost_usd":0}))
"""


def exercise(protocol: str, answer: str, order: str = "conversation", case: str = "sum") -> None:
    independent = protocol == "independent"
    prefix = "two independent researchers" if independent else "a swarm of two agents"
    calls = 6 if independent else 5
    text = f"Use {prefix} to calculate 19 + 23. No retries. Limit to {calls} calls."
    with tempfile.TemporaryDirectory(prefix="stage-swarm-check-") as scratch:
        folder = Path(scratch)
        delay = {"swarm first": "codex", "text first": "claude"}.get(order, "")
        env = environment(folder, f"ANSWER={answer!r}\nCASE={case!r}\nDELAY={delay!r}\n" + FAKE)
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2] / "src")
        with app_server(folder, env) as url:
            stamp = api(url, "version")
            assert stamp == implementation_stamp()
            # Stage preloads a default model and revision even in a brand-new conversation.
            blank = api(url, "propose", {"text": "", "repo": "", "team": "solo"})
            assert not blank["ready"] and blank["request"]["mode"] == "ask"
            # Selecting Advanced first opens a task-free template. Entering the
            # objective must apply exactly the same controls as preparing it last.
            models = ["codex:fixture", "claude:haiku"]
            template = {"name": "swarm", "models": models}
            empty = api(url, "workflows/prepare", template)
            initial = empty["spec"]
            request = text + " No Python. No repairs."
            edited = api(
                url,
                "intent",
                {
                    "text": request,
                    "conversational": False,
                    "models": models,
                    "draft": {"flow": {"mode": "swarm", "spec": initial, "models": models}},
                },
            )
            assert edited["intent"] == "modify" and edited["before_spec"] == initial
            prepared = api(url, "workflows/prepare", {**template, "text": request})
            assert edited["checked"]["revision"] == prepared["revision"]
            advanced = edited["spec"]
            team, verifier, _ = advanced["nodes"]
            assert team["workers"] == models and not team.get("code")
            assert team.get("protocol", "divide") == protocol and verifier["kind"] == "verify"
            assert len(advanced["edges"]) == 2 and advanced["limits"]["calls"] == calls
            decision = api(
                url,
                "intent",
                {
                    "text": text,
                    "conversational": True,
                    "room": {"kind": "draft"},
                    "draft": {"text": "", "flow": None, "proposal": blank},
                    "models": ["codex:fixture", "claude:haiku"],
                },
            )
            assert decision["intent"] == "create", decision
            checked = {
                "conversation": decision["checked"],
                "swarm first": edited["checked"],
                "text first": prepared,
            }[order]
            spec = checked["spec"]
            first, judge, deliver = spec["nodes"]
            assert first["kind"] == "swarm" and first.get("protocol", "divide") == protocol
            assert judge["kind"] == "verify" and deliver["kind"] == "deliver"
            assert spec["limits"]["calls"] == calls and "42" not in spec["task"]
            assert not list((folder / "runs").glob("*/events.jsonl"))
            launch = {
                "mode": "flow",
                "spec": spec,
                "text": spec["task"],
                "revision": checked["revision"],
                "repo": "",
            }
            if order == "swarm first" and case == "sum":
                try:
                    api(url, "start", {**launch, "revision": empty["revision"]})
                except HTTPError as exc:
                    assert exc.code == 400 and "changed" in json.load(exc)["error"].lower()
                else:
                    raise AssertionError("Stage accepted the stale template revision")
                assert not list((folder / "runs").glob("*/events.jsonl"))
            started = api(url, "start", launch)
            assert started["started"], started
            terminal = folder / "runs" / INBOX / started["log"]
            deadline = time.monotonic() + 25
            pending = {"report", "challenge"} if delay else set()
            while time.monotonic() < deadline:
                paths = list((folder / "runs").glob("*/state.json"))
                if paths:
                    # Release the slower stand-in only after the other reply is recorded.
                    if pending:
                        for event in read_events(paths[0].with_name("events.jsonl")):
                            agent = event["agent"]
                            if event["kind"] != "agent_finished" or not agent.startswith(
                                first["id"] + "-1."
                            ):
                                continue
                            phase = "challenge" if agent.endswith(":challenge") else "report"
                            if phase in pending:
                                (folder / "bin" / f"{phase}.done").touch()
                                pending.remove(phase)
                    state = json.loads(paths[0].read_text())
                    if state.get("ended") and "Watch:" in terminal.read_text():
                        break
                time.sleep(0.05)
            else:
                raise TimeoutError("Swarm did not finish")
            (path,) = paths
            run = path.parent
            events = list(read_events(run / "events.jsonl"))
            assert events[0]["implementation"] == stamp and events[0]["pid"] == started["pid"]
            launches = [e for e in events if e["kind"] == "agent_started"]
            omitted = case == "missing dissent"
            passed = answer == "42" and not omitted
            expected = "passed" if passed else "failed"
            end = events[-1]
            (summary,) = api(url, "runs")["runs"]
            assert summary["name"] == run.name and end["kind"] == "run_finished"
            assert state["ended"]["state"] == end["state"] == summary["outcome"] == expected, end
            assert summary["ok"] is end["ok"] is passed
            assert summary["final"] == end["final"] and summary["reason"] == end["reason"]
            assert terminal.read_text().strip().startswith(expected.upper() + " · ")
            assert started["exit"] in (None, 0 if passed else 1)
            chunk = api(url, f"events?run={run.name}")
            assert not chunk["more"] and chunk["events"] == events
            assert len(launches) == end["calls"] == summary["calls"] == calls - int(omitted)
            assert sorted(e["dispatch"] for e in launches) == list(range(1, len(launches) + 1))
            # Failed runs can retain an answer for diagnosis. The delivery step
            # itself must only be reached after an approving verifier.
            steps = [e["step"] for e in events if e["kind"] == "step_started"]
            expected_steps = [first["id"]]
            if not omitted:
                expected_steps.append(judge["id"])
                assert launches[-1]["step"] == judge["id"]
                assert end["gates"][judge["id"]] == ("pass" if passed else "fail")
            if passed:
                expected_steps.append(deliver["id"])
                assert end["final"] == answer
            else:
                assert end["stop"]["what"] in terminal.read_text()
            if omitted:
                assert "dissent" in end["reason"] and summary["checks"]["protocol"] == "FAIL"
                assert not chunk["has_answer"] and not (run / "final.txt").exists()
            else:
                for name in ("answer.md", "final.txt"):
                    file = api(url, f"file?run={run.name}&name={name}")
                    assert not file["truncated"] and file["text"] == (run / name).read_text()
                report = (run / "answer.md").read_text()
                assert report.strip() in launches[-1]["task"]
                final = "" if case == "quote" else answer
                assert (run / "final.txt").read_text() == final + "\n"
                if case == "quote":
                    assert "My answer is 43." in report and "`FINAL ANSWER: 42`" in report
                else:
                    assert report.strip().endswith(f"FINAL ANSWER: {answer}")
                if independent:
                    assert summary["checks"]["protocol"] == "PASS"
                    for heading in ("## Evidence", "## Agreement", "## Dissent"):
                        assert heading in report.splitlines()
            assert steps == expected_steps, steps
            assert {e["provider"] for e in launches} == {"claude", "codex"}
            assert not any("FINAL ANSWER: 42" in e["task"] for e in launches[:-1])
            root = first["id"] + "-1"
            lead = next(e for e in launches if e["agent"] == root)
            workers = [
                e
                for e in events
                if e["kind"] == "agent_finished" and e["agent"].startswith(root + ".")
            ]
            assert len(workers) == (4 if independent else 2)
            for worker in workers:
                if worker["ok"]:
                    assert lead["task"].count(worker["text"]) == 1
                else:
                    assert case == "partial" and "This member failed" in lead["task"]
            assert sum(not e["ok"] for e in workers) == int(case == "partial")
            finished = "".join(e["agent"].split(".")[-1][0] for e in workers)
            if delay:
                pair = "21" if delay == "codex" else "12"
                assert finished == (pair + pair[::-1] if independent else pair), finished
            assert not any((folder / "project").iterdir())
            print(
                f"{stamp['commit']} {protocol} {order}, {case} {answer}, order {finished}, "
                f"{len(launches)}/{calls} calls, {expected} as expected, exit {started['exit']}",
                flush=True,
            )


if __name__ == "__main__":
    exercise("divide", "42")
    exercise("divide", "43")
    exercise("independent", "42")
    exercise("independent", "43")
    for mode in ("divide", "independent"):
        exercise(mode, "42", "swarm first")
        exercise(mode, "42", "text first")
        exercise(mode, "43", "swarm first", "quote")
    exercise("divide", "42", "text first", "partial")
    exercise("independent", "42", "text first", "missing dissent")
