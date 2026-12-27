"""Exercise Stage's request-to-delivery swarm path using two offline CLI doubles."""

from __future__ import annotations

import json
import tempfile
import time
from pathlib import Path

from endurance import api
from workflows import app_server, environment

from agent_arena.events import read_events
from agent_arena.version import implementation_stamp

# Both adapters receive their normal flags, prompts and streaming output formats.
# Only the verifier can accept the final result. Write no files in the working project.
FAKE = r"""
import json, sys
args = sys.argv[1:]
if "--help" in args:
    print("--model <model> e.g. 'haiku' or 'sonnet'")
    raise SystemExit
prompt = sys.stdin.read()
if "## The answer to check" in prompt:
    ok = prompt.strip().endswith("FINAL ANSWER: 42")
    reply = json.dumps({"approved": ok, "findings": [] if ok else ["Wrong sum."]})
elif '"subtasks"' in prompt:
    reply = json.dumps({"subtasks":["Use tens and units.", "Use rounding."]})
elif "## Your team's reports" in prompt or "## Bounded peer challenges" in prompt:
    reply = ("## Evidence\n20 + 23 - 1.\n## Agreement\nBoth sums agree.\n"
             "## Dissent\nNone.\nFINAL ANSWER: " + ANSWER)
else:
    reply = "Rounding and compensation give 20 + 23 - 1."
if "--cd" in args:
    print(json.dumps({"type":"item.completed","item":{"type":"agent_message","text":reply}}))
    print(json.dumps({"type":"turn.completed","usage":{"input_tokens":5,"output_tokens":3}}))
else:
    print(json.dumps({"type":"system","subtype":"init","model":"claude-fixture"}))
    print(json.dumps({"type":"result","result":reply,"is_error":False,"total_cost_usd":0}))
"""


def exercise(protocol: str, answer: str) -> None:
    independent = protocol == "independent"
    prefix = "two independent researchers" if independent else "a swarm of two agents"
    calls = 6 if independent else 5
    text = f"Use {prefix} to calculate 19 + 23. No retries. Limit to {calls} calls."
    with tempfile.TemporaryDirectory(prefix="stage-swarm-check-") as scratch:
        folder = Path(scratch)
        env = environment(folder, f"ANSWER={answer!r}\n" + FAKE)
        env["PYTHONPATH"] = str(Path(__file__).resolve().parents[2] / "src")
        with app_server(folder, env) as url:
            stamp = api(url, "version")
            assert stamp["python_source_sha256"] == implementation_stamp()["python_source_sha256"]
            # Stage preloads a default model and revision even in a brand-new conversation.
            blank = api(url, "propose", {"text": "", "repo": "", "team": "solo"})
            assert not blank["ready"] and blank["request"]["mode"] == "ask"
            # Selecting Advanced first opens a task-free template. Entering the
            # objective must apply exactly the same controls as preparing it last.
            models = ["codex:fixture", "claude:haiku"]
            template = {"name": "swarm", "models": models}
            initial = api(url, "workflows/prepare", template)["spec"]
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
            checked = decision["checked"]
            spec = checked["spec"]
            first, judge, deliver = spec["nodes"]
            assert first["kind"] == "swarm" and first.get("protocol", "divide") == protocol
            assert judge["kind"] == "verify" and deliver["kind"] == "deliver"
            assert spec["limits"]["calls"] == calls and "42" not in spec["task"]
            assert not list((folder / "runs").glob("*/events.jsonl"))
            started = api(
                url,
                "start",
                {
                    "mode": "flow",
                    "spec": spec,
                    "text": spec["task"],
                    "revision": checked["revision"],
                    "repo": "",
                },
            )
            assert started["started"], started
            deadline = time.monotonic() + 25
            while time.monotonic() < deadline:
                paths = list((folder / "runs").glob("*/state.json"))
                if paths:
                    state = json.loads(paths[0].read_text())
                    if state.get("ended"):
                        break
                time.sleep(0.05)
            else:
                raise TimeoutError("Swarm did not finish")
            events = list(read_events(paths[0].with_name("events.jsonl")))
            launches = [e for e in events if e["kind"] == "agent_started"]
            expected = "passed" if answer == "42" else "failed"
            assert state["ended"]["state"] == expected, state["ended"]
            # Failed runs can retain an answer for diagnosis. The delivery step
            # itself must only be reached after an approving verifier.
            steps = [e["step"] for e in events if e["kind"] == "step_started"]
            expected_steps = [first["id"], judge["id"]]
            if expected == "passed":
                expected_steps.append(deliver["id"])
                run = paths[0].parent
                assert (run / "final.txt").read_text().strip() == answer
                report = (run / "answer.md").read_text()
                assert report.strip().endswith(f"FINAL ANSWER: {answer}")
                if independent:
                    for heading in ("## Evidence", "## Agreement", "## Dissent"):
                        assert heading in report.splitlines()
            assert steps == expected_steps, steps
            assert len(launches) == calls and launches[-1]["step"] == judge["id"]
            assert {e["provider"] for e in launches} == {"claude", "codex"}
            assert not any("FINAL ANSWER: 42" in e["task"] for e in launches[:-1])
            assert not any((folder / "project").iterdir())
            print(f"{protocol}: {calls} calls, answer {answer}, {expected} as expected")


if __name__ == "__main__":
    exercise("divide", "42")
    exercise("divide", "43")
    exercise("independent", "42")
    exercise("independent", "43")
