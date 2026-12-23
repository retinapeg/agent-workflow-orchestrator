"""Keep only the commit proved by a completed run, on its original local branch."""

from __future__ import annotations

import os
import re
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .agents import AgentResult
from .build import (
    WriterEvidence,
    approved_paths,
    destination,
    diff_paths,
    git,
    has_test_evidence,
    is_test,
)
from .errors import ArenaError
from .events import RUN, being_written, read_events
from .runs import EVENTS_FILE
from .verdicts import read_verdict

OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})")


@dataclass(frozen=True)
class Delivery:
    repo: Path
    target: dict[str, str]
    base: str
    branch: str
    revision: str

    @property
    def paths(self) -> list[str]:
        return diff_paths(self.repo, self.base, self.revision)

    def command(self, folder: Path) -> str:
        return shlex.join(
            [
                "team",
                "accept",
                str(folder),
                *[f"--approve-path={p}" for p in self.paths],
                "--revision",
                self.revision,
            ]
        )

    def check(self) -> None:
        if (
            destination(self.repo) != self.target
            or git(self.repo, "rev-parse", "HEAD").strip() != self.base
        ):
            raise ArenaError("The project has moved on or changed branch; nothing was changed.")
        if (
            git(
                self.repo, "rev-parse", "--verify", f"refs/heads/{self.branch}", check=False
            ).strip()
            != self.revision
        ):
            raise ArenaError(
                "The candidate branch moved or disappeared. Verify the new commit first."
            )
        if git(self.repo, "status", "--porcelain", "--untracked-files=normal"):
            raise ArenaError("The project has local changes. Nothing was accepted.")
        if git(self.repo, "merge-base", self.base, self.revision).strip() != self.base:
            raise ArenaError("The candidate is not a fast-forward from the recorded base.")
        changes = git(
            self.repo, "diff", "--name-status", "-z", "--no-renames", self.base, self.revision
        ).split("\0")[:-1]
        if not changes:
            raise ArenaError("No change to accept.")
        # read-tree may silently overwrite ignored files, including a whole directory.
        for kind, path in zip(changes[::2], changes[1::2], strict=True):
            if kind != "A":
                continue
            new = self.repo / path
            if os.path.lexists(new):
                raise ArenaError("A new path conflicts with a local file or directory.")
            for parent in new.parents:
                if parent == self.repo:
                    break
                if parent.is_symlink() or (parent.exists() and not parent.is_dir()):
                    raise ArenaError("A new path conflicts with a local file.")


def recorded(folder: Path) -> Delivery:
    """Re-read the evidence. A cached summary, branch tip or worker exit alone proves nothing."""
    log = folder / EVENTS_FILE
    if folder.is_symlink() or log.is_symlink() or being_written(log):
        raise ArenaError("A finished, local run is required.")
    start: dict[str, Any] = {}
    last: dict[str, Any] = {}
    checks = {}
    assignments = {}
    steps = {}
    reviews = {}
    dispatched: dict[Any, Any] = {}
    answers: dict[Any, Any] = {}
    writers = WriterEvidence()
    overnight = False
    missing = ArenaError("Missing or inconsistent verification evidence. Run the gates again.")
    for seq, event in enumerate(read_events(log), 1):
        if event.get("seq") != seq:
            raise missing
        last = event
        kind = event.get("kind")
        if event.get("agent") == RUN:
            if kind == "run_started":
                if seq != 1:
                    raise missing
                start = event
                overnight = (event.get("spec") or {}).get("overnight") is True
            elif kind == "check":
                checks[event.get("name")] = event
            elif kind == "step_started":
                assignments[event.get("lane"), event.get("step")] = event
            elif kind == "step_finished":
                steps[event.get("lane"), event.get("step")] = event
            elif overnight and kind == "note" and event.get("what") in ("put_back", "partial"):
                writers.put_back(event["lane"], event["authors"])
        elif kind in ("agent_started", "agent_finished"):
            writers.feed(event)
            key = (event.get("lane"), event.get("step")) if "step" in event else event["agent"]
            if kind == "agent_started":
                dispatched[key] = event, assignments.get(key)
                dispatched[key, f"{event['provider']}:{event['model']}"] = dispatched[key]
            else:
                answers[key] = answers[key, event["agent"]] = event
        elif kind == "review":
            reviews[event.get("agent")] = event
    if (
        last.get("kind") != "run_finished"
        or last.get("agent") != RUN
        or last.get("ok") is not True
        or last.get("state") != "passed"
        or last.get("stopped") is not False
    ):
        raise ArenaError("This build did not pass, so there is nothing to accept from here.")
    base, revision = str(start.get("base")), str(last.get("revision"))
    branch, target = str(last.get("branch")), start.get("destination")
    if (
        not re.fullmatch(r"[A-Za-z0-9._-]+", folder.name)
        or not OID.fullmatch(base)
        or not OID.fullmatch(revision)
        or not Path(start["repo"]).is_absolute()
        or not isinstance(target, dict)
        or not str(target.get("ref")).startswith("refs/heads/")
        or not re.fullmatch(r"team/" + re.escape(folder.name) + r"(?:-b[1-9]\d?)?", branch)
        or f"refs/heads/{branch}" == target["ref"]
    ):
        raise missing

    def checked(name: str, visit: int, command: str) -> bool:
        evidence = checks.get(name, {})
        return (
            evidence.get("status") == "PASS"
            and evidence.get("revision") == revision
            and evidence.get("round") == visit
            and bool(command)
            and evidence.get("command") == command
            and has_test_evidence(shlex.split(command), evidence)
        )

    def approved(
        key: str | tuple[str, str], visit: int, verdict: dict[str, Any], seat: str = ""
    ) -> bool:
        """``seat`` is the model of one of two reviewers. Otherwise the last one counts."""
        sent, assignment = dispatched.get((key, seat) if seat else key, (None, None))
        response = answers.get((key, sent["agent"]) if seat and sent else key)
        if (
            not sent
            or not response
            or response.get("ok") is not True
            or not sent["seq"] < response["seq"] < verdict["seq"]
            or sent["agent"] != response["agent"]
            or sent.get("dispatch") != response.get("dispatch")
            or any(
                e.get("visit") != visit or e.get("revision") != revision for e in (sent, response)
            )
        ):
            return False
        if isinstance(key, tuple):
            if (
                not assignment
                or assignment["seq"] >= sent["seq"]
                or assignment.get("visit") != visit
                or assignment.get("revision") != revision
                or type(sent.get("dispatch")) is not int
                or sent["dispatch"] < 1
            ):
                return False
            expected_model = seat or assignment.get("model")
        else:
            expected_model = verdict.get("model")
        if expected_model != f"{sent['provider']}:{sent['model']}":
            return False
        reply = AgentResult(response["agent"], True, response["text"], response["error"])
        scope = not isinstance(key, tuple) or verdict.get("type") == "review"
        return read_verdict(
            reply, allow_reply=sent.get("allow_reply") is True, require_scope=scope
        ) == (True, [])

    first_branch = f"team/{folder.name}"
    independent = False

    def authors_of(lane: str) -> set[str]:
        if lane == "m":
            return set().union(*writers.providers.values())
        return writers.providers.get(lane, set())

    def separate_provider(lane: str, *reviewers: str) -> bool:
        """Every provider that wrote part of this has an approval from another provider."""
        writers.require_success(None if lane == "m" else lane)
        authors = authors_of(lane)
        return (
            bool(authors)
            and "scripted" not in reviewers
            and all(set(reviewers) - {author} for author in authors)
        )

    if start.get("mode") == "flow":
        lane = last.get("winner")
        lanes = start["lanes"]
        gates = {
            n["id"]: n for n in start["spec"]["nodes"] if n["kind"] in ("check", "review", "verify")
        }
        expected = first_branch if len(lanes) == 1 or lane == "m" else f"{first_branch}-{lane}"
        if (
            not lane
            or not lanes
            or (lane not in lanes and lane != "m")
            or start.get("branch") != first_branch
            or branch != expected
            or last.get("gates") != dict.fromkeys(gates, "pass")
        ):
            raise missing
        if not any(is_test(name, shlex.split(n.get("command", ""))) for name, n in gates.items()):
            raise ArenaError("No command tested this commit.")
        for name, node in gates.items():
            gate = steps.get((lane, name), {})
            if (
                gate.get("outcome") != "pass"
                or gate.get("type") != node["kind"]
                or gate.get("revision") != revision
                or not gate.get("visit")
            ):
                raise missing
            if node.get("command"):
                key = f"{lane}.{name}"
                begin = assignments.get((lane, name), {})
                evidence = checks.get(key, {})
                if (
                    not checked(key, gate["visit"], node["command"])
                    or begin.get("type") != node["kind"]
                    or begin.get("revision") != revision
                    or begin.get("visit") != gate["visit"]
                    or not begin["seq"] < evidence["seq"] < gate["seq"]
                    or evidence.get("lane") != lane
                    or evidence.get("step") != name
                    or evidence.get("visit") != gate["visit"]
                ):
                    raise missing
            else:
                # Overnight both tools can have written part of the change. Then both approve it.
                first = str(assignments.get((lane, name), {}).get("model"))
                both = overnight and node.get("other_tool")
                both = both and first.partition(":")[0] in authors_of(lane)
                seats = [first, str(node["other_tool"])] if both else [""]
                if not all(approved((lane, name), gate["visit"], gate, seat) for seat in seats):
                    raise missing
                judges = [seat or dispatched[lane, name][0]["provider"] for seat in seats]
                if (
                    node["kind"] == "review"
                    and last.get("independent", {}).get(f"{lane}.{name}") is True
                    and separate_provider(lane, *(judge.partition(":")[0] for judge in judges))
                ):
                    independent = True
            if (
                node.get("independent")
                and last.get("independent", {}).get(f"{lane}.{name}") is not True
            ):
                raise missing
    elif start.get("mode") == "build":
        label = branch.removeprefix(first_branch).lstrip("-")
        prefix = label + "." if label else ""
        count = last.get("rounds")
        builders = start["builders"]
        if (
            not count
            or start["branch"] != (first_branch if builders == 1 else first_branch + "-b1")
            or (not label and builders != 1)
            or (label and (builders == 1 or int(label[1:]) > builders))
            or not isinstance(start.get("reviewers"), list)
            or not start.get("checks")
            or len(set(start["checks"])) != len(start["checks"])
            or not isinstance(start.get("commands"), dict)
            or not any(
                is_test(name, shlex.split(start["commands"].get(name, "")))
                for name in start["checks"]
            )
            or not all(
                checked(prefix + name, count, start["commands"].get(name, ""))
                for name in start["checks"]
            )
        ):
            raise missing
        reviewer = f"{prefix}review-{count}"
        review = reviews.get(reviewer, {})
        if (
            review.get("approved") is not True
            or review.get("findings") != []
            or review.get("model") not in start["reviewers"]
            or review.get("revision") != revision
            or not approved(reviewer, count, review)
        ):
            raise missing
        independent = separate_provider(label, review["model"].partition(":")[0])
    else:
        raise missing
    if not independent:
        raise ArenaError("Acceptance requires an independent review of correctness and scope.")
    result = Delivery(Path(start["repo"]), target, base, branch, revision)
    allowed = approved_paths(start.get("task", ""))
    if allowed is not None and not allowed.issuperset(result.paths):
        raise ArenaError("The candidate exceeds the approved paths.")
    return result


def accept(folder: Path, expected: str, paths: list[str] | None = None) -> dict[str, Any]:
    """Lock both refs by old object ID before touching the index or worktree."""
    try:
        result = recorded(folder)
    except (KeyError, TypeError, AttributeError, ValueError) as exc:
        raise ArenaError("Invalid verification evidence.") from exc
    if result.revision != expected:
        raise ArenaError("The verified commit differs from the one you viewed.")
    result.check()
    if (
        not isinstance(paths, list)
        or not all(isinstance(p, str) for p in paths)
        or sorted(paths) != sorted(result.paths)
    ):
        raise ArenaError("Explicitly approve every changed path for this commit before acceptance.")
    repo, base, revision = result.repo, result.base, result.revision
    # Git holds HEAD, its target, and the candidate until commit or abort.
    # A two-tree checkout rejects collisions and leaves unrelated local files alone.
    with subprocess.Popen(
        [
            "git",
            "--no-replace-objects",
            "-C",
            str(repo),
            "update-ref",
            "--stdin",
            "-m",
            "team: accept verified change",
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    ) as txn:
        assert txn.stdin and txn.stdout
        txn.stdin.write(
            f"start\nverify refs/heads/{result.branch} {revision}\n"
            f"update HEAD {revision} {base}\nprepare\n"
        )
        txn.stdin.flush()
        if txn.stdout.readline() != "start: ok\n" or txn.stdout.readline() != "prepare: ok\n":
            raise ArenaError("Git could not lock the original destination and candidate.")
        result.check()
        git(repo, "read-tree", "-m", "-u", base, revision)
        if git(repo, "write-tree") != git(repo, "rev-parse", f"{revision}^{{tree}}"):
            raise ArenaError("The index changed during acceptance. Inspect the checkout.")
        out, err = txn.communicate("commit\n")
        if txn.returncode or out != "commit: ok\n":
            raise ArenaError(
                f"Git could not confirm acceptance. Inspect the index and files. {err[:300]}"
            )
    if (
        git(repo, "rev-parse", "HEAD").strip() != revision
        or destination(repo) != result.target
        or git(repo, "status", "--porcelain", "--untracked-files=normal")
    ):
        raise ArenaError("Git changed during acceptance. Inspect HEAD before continuing.")
    return {
        "accepted": True,
        "branch": result.target["ref"].removeprefix("refs/heads/"),
        "repo": str(repo),
        "result": result.branch,
        "revision": revision,
    }
