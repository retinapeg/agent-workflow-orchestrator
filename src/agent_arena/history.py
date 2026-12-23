"""What each run under the run root amounts to, for the page's lists and totals.

The event log is the only record of a run (see ``events.py``). ``History`` reads each log once,
keeps a running summary of it, and on later calls reads only the bytes appended since. Nothing
is stored: throw the summaries away and they are rebuilt from the logs.

A summary answers what the page's lists need without replaying the log in the browser: what
kind of run it was, what was asked, whether it is still going, how it ended, and how much
compute it used (model calls, tokens, cost, split by model).
"""

from __future__ import annotations

import json
import threading
import time
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from . import ending
from .events import RUN, being_written
from .runs import EVENTS_FILE, FLOW_STATE_FILE, sign_of_life, stop_requested

TITLE_CHARS = 140
PREVIEW_CHARS = 400
_COUNTED = ("calls", "input", "output", "priced", "unpriced")  # per-model tallies, from zero


def _title(text: object) -> str:
    """The first line with words in it, without Markdown heading marks."""
    for line in str(text or "").splitlines():
        line = line.strip().lstrip("#").strip()
        if line:
            return line[:TITLE_CHARS]
    return ""


def _money(value: object) -> Decimal | None:
    """A cost as written in the log (a decimal string), or None when it is not known."""
    if value in (None, ""):
        return None
    try:
        amount = Decimal(str(value))
        return amount if amount.is_finite() and amount >= 0 else None
    except InvalidOperation:
        return None


def _count(value: object) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else 0


def _tokens_read(call: dict[str, Any]) -> int:
    """Tokens the model read. Some providers report cached tokens apart from ``input``."""
    total = _count(call.get("input"))
    if not call.get("input_includes_cache_read"):
        total += _count(call.get("cache_read")) + _count(call.get("cache_write"))
    return total


def _when(value: object) -> datetime | None:
    try:
        return datetime.fromisoformat(str(value)) if value else None
    except ValueError:
        return None


class _Agent:
    __slots__ = ("cost", "estimated", "priced", "role", "used")

    def __init__(self) -> None:
        self.role = ""
        self.cost = Decimal(0)
        self.used = False  # made at least one model call
        self.priced = True  # False once one of its calls had no known cost
        self.estimated = False  # some of the cost is an estimate at API list prices


class Summary:
    """One run, as far as its log has been read."""

    def __init__(self, name: str) -> None:
        parts = name.split("-")
        self.name = name
        self.mode = parts[1] if len(parts) >= 3 else ""  # 20261129T150000Z-ask-aaaaaa
        self.title = ""
        self.started: str | None = None
        self.pid: int | None = None
        self.pids: list[int] = []  # of every process that carried it on
        self.went_on: dict[str, str] | None = None  # by itself, after a restart or a crash
        self.ended: dict[str, Any] | None = None
        self.can_pause = False
        self._waits: dict[str, dict[str, str]] = {}  # by tool. "" is the charger
        self._busy: set[tuple[str, int | str]] = set()  # agents in a step, steps without one
        self._at = ""  # the last step that began
        self.project: dict[str, str] | None = None
        self.continues: str | None = None
        self.branch = ""
        self.base = ""
        self._source = ""
        self._baseline_counts: dict[tuple[str, str], int] = {}
        self._scope_lanes: set[str] = set()
        self._changed = False
        self._grouped = False
        self._research_seats = 0
        self._repeated: tuple[str, str, int] | None = None
        self._team_commands: dict[str, str] = {}
        self._merged = False
        self._merged_checks: dict[str, tuple[str, int, str]] = {}
        self._empty_builder = False
        self._only_file: str | None = ""
        self.checks: dict[str, str] = {}
        self.preview = ""
        self.calls = 0
        self._pending: set[tuple[str, int]] = set()
        self._missing_usage = False
        self.input_tokens = 0
        self.output_tokens = 0
        self.agent_seconds = 0.0
        self._agents: dict[str, _Agent] = {}
        self._models: dict[str, None] = {}  # provider:model as asked for, in first-seen order
        self._usage: dict[tuple[str, str], dict[str, Any]] = {}

    @property
    def waiting(self) -> dict[str, str] | None:
        """What the whole run waits for. Nothing for as long as one of its steps works."""
        if self._busy or not self._waits:
            return None
        # He can end the wait for the charger himself. Of the tools, the next try counts.
        return self._waits.get("") or min(self._waits.values(), key=lambda one: one["until"])

    def _agent(self, agent_id: str) -> _Agent:
        if agent_id not in self._agents:
            self._agents[agent_id] = _Agent()
        return self._agents[agent_id]

    def _asked_for(self, spec: dict[str, Any]) -> None:
        provider, model = str(spec.get("provider") or ""), str(spec.get("model") or "")
        if provider:
            self._models[f"{provider}:{model}" if model else provider] = None

    def feed(self, event: dict[str, Any]) -> None:
        kind = event.get("kind")
        if event.get("agent") == RUN:
            what = event.get("what") if kind == "note" else None
            tool, lane = str(event.get("provider") or ""), str(event.get("lane") or "")
            if kind in ("run_started", "run_resumed", "run_finished"):
                self._waits.clear()
                self._busy.clear()
            elif what == "waiting":
                self._waits[tool] = {
                    "for": "power" if event.get("warning") == "power" else "tool",
                    "until": str(event.get("until") or ""),
                    "message": str(event["message"]),
                }
            elif what == "waited":
                self._waits.pop(tool, None)
            elif kind == "step_started" and not event.get("model"):
                self._busy.add(("", lane))  # tests, a merge or the delivery
            elif kind == "step_finished":
                self._busy.discard(("", lane))
            if kind in ("run_started", "run_resumed"):
                self.can_pause = event.get("can_pause") is True
            if kind == "run_started":
                self._started(event)
            elif kind == "run_resumed":  # carried on by a new process: it has not ended after all
                self.ended = None
                self.went_on = None
                if event.get("why") in ("restart", "crash"):
                    self.went_on = {key: str(event.get(key) or "") for key in ("time", "message")}
                self._repeated = None
                self._merged_checks.clear()
                pid = event.get("pid")
                self.pid = pid if isinstance(pid, int) and not isinstance(pid, bool) else None
                self.pids += [self.pid] if self.pid else []
            elif kind == "note" and event.get("what") == "baseline":
                failures = event.get("failures")
                key = str(event.get("name")), str(event.get("command"))
                if self._team_commands:
                    self._baseline_counts.pop(key, None)
                    if (
                        event.get("status") != "FAIL"
                        or event.get("sandboxed") is not True
                        or event.get("blocked")
                        or event.get("issue")
                        or event.get("missing")
                    ):
                        return
                if event.get("revision") == self.base and isinstance(failures, dict):
                    # The later comparison contains at most 20 example names.
                    self._baseline_counts[key] = len(failures)
            elif kind == "note" and event.get("what") == "scope":
                lane = str(event.get("lane") or "")
                self._scope_lanes.add(lane)
                if self._team_commands:
                    self._merged_checks.clear()
                    paths = event.get("paths")
                    if paths == []:
                        self._empty_builder |= lane.startswith("b")
                    elif (
                        isinstance(paths, list)
                        and len(paths) == 1
                        and isinstance(paths[0], str)
                        and self._only_file in ("", paths[0])
                    ):
                        self._only_file = paths[0]
                    else:
                        self._only_file = None
                self._changed |= (
                    event.get("paths") != []
                    or event.get("before") != self.base
                    or event.get("revision") != self.base
                )
            elif kind == "step_started":
                self._at = str(event.get("step") or "")
            elif kind == "step_finished" and event.get("type") == "merge":
                self._merged = event.get("outcome") == "pass"
                self._merged_checks.clear()
            elif kind == "check":
                self.checks[str(event.get("name"))] = str(event.get("status"))
                step = str(event.get("step") or event.get("name"))
                if self._merged and self._team_commands:
                    self._merged_check(step, event)
                # A later passing suite in the same group does not clear the
                # earlier failure. A retry or a different revision does.
                if (
                    self._grouped
                    and self._repeated
                    and step != self._repeated[0]
                    and event.get("status") == "PASS"
                    and event.get("revision") == self.base
                    and self._scope_lanes == {str(event.get("lane") or "")}
                ):
                    return
                self._repeated = None
                baseline = event.get("baseline")
                if (
                    self.base
                    and self._scope_lanes == {str(event.get("lane") or "")}
                    and isinstance(baseline, dict)
                    and self.base == event.get("revision") == baseline.get("revision")
                    and event.get("status") == baseline.get("status") == "FAIL"
                    and event.get("existing")
                    and event.get("repair_blocked")
                    and not any(event.get(k) for k in ("new", "changed", "cleared", "environment"))
                ):
                    key = step, str(event.get("command"))
                    count = self._baseline_counts.get(key, 0)
                    self._repeated = step, str(event.get("detail") or ""), count
            elif kind == "run_finished":
                self.ended = event
            return
        name = str(event.get("agent"))
        agent = self._agent(name)
        slot = (name, _count(event.get("dispatch")))
        if kind == "agent_started":
            self._pending.add(slot)
            if event.get("step"):  # the small call that asks whether a wait is over has none
                self._busy.add(slot)
            self._asked_for(event)
            if not self.title:  # `team ask` does not repeat the question at run level
                self.title = _title(event.get("task"))
        elif kind == "agent_finished":
            self._pending.discard(slot)
            self._busy.discard(slot)
            self._finished(agent, event)

    def _started(self, event: dict[str, Any]) -> None:
        spec = event.get("spec")
        self._grouped = isinstance(spec, dict) and spec.get("check_all") is True
        settings = spec.get("research") if isinstance(spec, dict) else None
        if isinstance(settings, dict) and isinstance(settings.get("models"), list):
            self._research_seats = len(settings["models"])
        nodes = spec.get("nodes") if isinstance(spec, dict) else None
        if isinstance(nodes, list) and any(
            isinstance(n, dict) and n.get("split") and n.get("require_files") for n in nodes
        ):
            self._team_commands = {
                str(n.get("id")): str(n.get("command"))
                for n in nodes
                if isinstance(n, dict) and n.get("kind") == "check"
            }
        self.mode = str(event.get("mode") or self.mode)
        self.started = str(event.get("time") or "") or None
        pid = event.get("pid")
        self.pid = pid if isinstance(pid, int) and not isinstance(pid, bool) else None
        self.pids += [self.pid] if self.pid else []
        self.title = _title(event.get("question") or event.get("task")) or self.title
        path = event.get("repo")
        if self.mode == "ask":
            path = event.get("cwd") or path
            self.continues = str(event.get("continues") or "") or None
        if path:
            repo = str(path)
            self.project = {"name": str(event.get("name") or Path(repo).name), "path": repo}
        self.branch = str(event.get("branch") or "")
        self.base = str(event.get("base") or "")
        destination = event.get("destination")
        if isinstance(destination, dict):
            self._source = str(destination.get("ref") or "").removeprefix("refs/heads/")
        for planned in event.get("tree") or []:  # a swarm names its whole shape up front
            if isinstance(planned, dict) and planned.get("id"):
                self._agent(str(planned["id"])).role = str(planned.get("role") or "")
                self._asked_for(planned)

    def _merged_check(self, step: str, event: dict[str, Any]) -> None:
        """Keep only the latest group's counts, never the test output or feedback."""
        if step == next(iter(self._team_commands)):
            self._merged_checks.clear()
        command = str(event.get("command"))
        baseline = event.get("baseline")
        count = self._baseline_counts.get((step, command), 0)
        if (
            event.get("lane") != "m"
            or event.get("sandboxed") is not True
            or command != self._team_commands.get(step)
            or not event.get("revision")
            or any(event.get(k) for k in ("new", "changed", "environment", "evidence_lost"))
        ):
            self._merged_checks.clear()
            return
        if event.get("status") == "PASS":
            count = 0
        elif not (
            count
            and isinstance(baseline, dict)
            and self.base
            and baseline.get("revision") == self.base
            and baseline.get("status") == event.get("status") == "FAIL"
            and isinstance(event.get("existing"), list)
            and len(event["existing"]) == min(count, 20)
            and not event.get("cleared")
            and event.get("repair_blocked")
        ):
            self._merged_checks.clear()
            return
        self._merged_checks[step] = (
            str(event.get("revision")),
            count,
            str(event.get("detail") or ""),
        )

    def _team_failure(self, ended: dict[str, Any]) -> str:
        checks = self._merged_checks
        if (
            not checks
            or checks.keys() != self._team_commands.keys()
            or len({revision for revision, _, _ in checks.values()}) != 1
            or ended.get("state") != "failed"
            or ended.get("revision")
            or ended.get("branch")
            or not any(
                count and detail and detail in str(ended.get("reason") or "")
                for _, count, detail in checks.values()
            )
        ):
            return ""
        count = sum(n for _, n, _ in checks.values())
        tests = "1 test" if count == 1 else f"{count} tests"
        explanation = (
            f"{tests} that failed at the start ({self.base[:8]}) still "
            f"{'fails' if count == 1 else 'fail'} after the parts were merged."
        )
        if self._only_file and self._only_file.replace(".", "").isalnum():
            explanation += f" The only recorded file change was {self._only_file}."
        if self._empty_builder:
            explanation += " At least one builder changed no files."
        return explanation

    def _finished(self, agent: _Agent, event: dict[str, Any]) -> None:
        calls = [call for call in event.get("calls") or [] if isinstance(call, dict)]
        cost = _money(event.get("cost_usd"))
        # A stopped dispatch can leave only a failure record. Other agents'
        # reported calls cannot be presented as the cost of the whole run.
        if not calls and event.get("ok") is False and cost is None:
            self._missing_usage = True
        self.agent_seconds += float(event.get("duration_seconds") or 0)
        if not self._research_seats and not self.preview and event.get("ok") and event.get("text"):
            self.preview = str(event["text"]).strip()[:PREVIEW_CHARS]
        if calls:
            agent.used = True
            if cost is None:  # a partial sum would read as the full cost
                agent.priced = False
        if cost is not None:
            agent.cost += cost
            agent.estimated = agent.estimated or event.get("cost_source") == "table"
        for index, call in enumerate(calls):
            key = (str(call.get("provider") or ""), str(call.get("model") or ""))
            row = self._usage.setdefault(key, {**dict.fromkeys(_COUNTED, 0), "cost": Decimal(0)})
            row["calls"] += 1
            row["input"] += _tokens_read(call)
            row["output"] += _count(call.get("output"))
            if index == 0:  # the cost is per answer, not per call: count it once
                if cost is None:
                    row["unpriced"] += 1
                else:
                    row["cost"] += cost
                    row["priced"] += 1
        self.calls += len(calls)
        self.input_tokens += sum(_tokens_read(call) for call in calls)
        self.output_tokens += sum(_count(call.get("output")) for call in calls)

    def _outcome(self, state: str) -> str:
        """Was the result verified? "done" alone does not say.

        ``passed`` means something independent had to pass and did: a build's checks, a
        workflow's gates, a swarm's check commands. ``unverified`` means it finished and
        nothing had to.
        """
        ended = self.ended
        if ended is None:
            return state
        if self.mode == "flow":
            return str(ended.get("state") or state)
        if state != "done":
            return state
        if self.mode == "build":
            return "passed"
        if not self.checks:
            return "unverified"
        return "passed" if all(status == "PASS" for status in self.checks.values()) else "failed"

    def as_dict(
        self, *, live: bool, modified: float, saved: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """``saved`` is the last checkpoint of a workflow whose worker was lost."""
        ended = self.ended
        if ended is None:
            state = "running" if live else "interrupted"
        elif ended.get("stopped"):
            state = "stopped"
        elif ended.get("state") == "unverified":  # a workflow that finished with no gate passed
            state = "unverified"
        else:
            state = "done" if ended.get("ok") else "failed"
        begun = _when(self.started)
        if ended is not None:
            finish = _when(ended.get("time"))
        elif begun is not None:  # still going: up to now; cut short: up to its last write
            finish = datetime.fromtimestamp(time.time() if live else modified, tz=begun.tzinfo)
        else:
            finish = None
        seconds = max(0.0, (finish - begun).total_seconds()) if begun and finish else None
        used = [agent for agent in self._agents.values() if agent.used]
        priced = [agent for agent in used if agent.priced]
        calls = self.calls
        cost = sum((agent.cost for agent in priced), Decimal(0)) if priced else None
        unknown = len(used) - len(priced)
        if (
            self._pending
            or self._missing_usage
            or (state in {"stopped", "interrupted", "failed"} and not calls and self._agents)
        ):
            cost = None
            unknown = max(unknown, 1)
        if self.mode == "flow" and ended:
            # The workflow accounts before dispatch. A lost worker may never emit its
            # usage. Keep the model breakdown strictly limited to reported calls.
            if "calls" in ended:
                calls = _count(ended["calls"])
            if "cost_usd" in ended:
                cost = _money(ended["cost_usd"])
                unknown = max(1, unknown) if calls and cost is None else 0
            elif calls > self.calls:
                cost, unknown = None, max(1, unknown)
        usage = [
            {
                "provider": provider,
                "model": model,
                "calls": row["calls"],
                "input": row["input"],
                "output": row["output"],
                "cost_usd": str(row["cost"]) if row["priced"] else None,
                "unpriced": row["unpriced"],
            }
            for (provider, model), row in self._usage.items()
        ]
        explanation = ""
        if (
            not self._changed
            and self._repeated
            and state == "failed"
            and ended
            and ended.get("state") == "failed"
            and len(ended.get("lanes") or []) <= 1
            and len(self._scope_lanes) == 1
            and not ended.get("revision")
        ):
            _, detail, count = self._repeated
            if detail and detail in str(ended.get("reason") or ""):
                target = f"{self._source} ({self.base[:8]})" if self._source else self.base[:8]
                tests = (
                    ("1 test" if count == 1 else f"{count} tests") if count else "Required tests"
                )
                fail = "fails" if count == 1 else "fail"
                explanation = f"No files changed, so {tests.lower()} still {fail} on {target}."
        team = self._team_failure(ended) if state == "failed" and ended else ""
        stop, resume = None, ending.ahead(saved) if saved else ending.outlook(ended)
        over = state in ("failed", "stopped", "interrupted")
        if self.mode == "flow" and over and not (ended or {}).get("paused"):
            stop = ending.recorded(ended, self._at, team or explanation, resume)
        # A workflow keeps a checkpoint, so one that did not finish can be carried on.
        resumable = self.mode == "flow" and (
            (state == "interrupted" and not resume.get("never"))
            or bool(ended and ended.get("resumable"))
        )
        return {
            "name": self.name,
            **({"baseline_failure": explanation} if explanation else {}),
            **({"team_failure": team} if team else {}),
            **({"research": True} if self._research_seats else {}),
            "mode": self.mode,
            "title": self.title,
            "waiting": self.waiting if state == "running" else None,
            "state": state,
            "outcome": self._outcome(state),
            "reason": (ended or {}).get("reason"),
            "paused": bool(ended and ended.get("paused")),
            "resumable": resumable,
            **({"resume": resume} if resumable else {}),
            **({"stop": stop} if stop else {}),
            "ok": bool(ended and ended.get("ok")),
            "started": self.started,
            "finished": ended.get("time") if ended else None,
            "modified": modified,
            "pid": self.pid,
            "went_on": self.went_on if state == "running" else None,
            "seconds": None if seconds is None else round(seconds, 1),
            "agent_seconds": round(self.agent_seconds, 1),
            "agents": self._research_seats
            or sum(1 for agent in self._agents.values() if agent.role != "plan"),
            "calls": calls,
            "input_tokens": self.input_tokens,
            "output_tokens": self.output_tokens,
            "cost_usd": str(cost) if cost is not None else None,
            "cost_estimated": any(agent.estimated for agent in priced),
            "cost_unknown": unknown,
            "final": (ended or {}).get("final"),
            "checks": dict(self.checks),
            "preview": self.preview,
            "project": self.project,
            "continues": self.continues,
            "branch": "" if team else str((ended or {}).get("branch") or self.branch),
            "base": self.base,
            "revision": str((ended or {}).get("revision") or ""),
            "files_changed": (ended or {}).get("files_changed"),
            "models": list(self._models),
            "usage": usage,
        }


def _checkpoint(folder: Path) -> dict[str, Any] | None:
    try:
        saved = json.loads((folder / FLOW_STATE_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return {**saved, "alive": sign_of_life(folder)} if isinstance(saved, dict) else None


class History:
    """Summaries of every run under one root, kept current by reading only what is new."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self._lock = threading.Lock()
        self._read: dict[str, tuple[int, Summary]] = {}  # run name -> (bytes read, summary)

    def runs(self) -> list[dict[str, Any]]:
        """Every run, newest first."""
        if not self.root.is_dir():
            return []
        found: list[dict[str, Any]] = []
        with self._lock:
            seen = set()
            for path in self.root.iterdir():
                log = path / EVENTS_FILE
                try:
                    stat = log.stat()
                except OSError:
                    continue  # not a run directory
                seen.add(path.name)
                summary = self._refresh(path.name, log, stat.st_size)
                live = summary.ended is None and being_written(log)
                lost = summary.ended is None and not live and summary.mode == "flow"
                saved = _checkpoint(path) if lost else None
                run = summary.as_dict(live=live, modified=stat.st_mtime, saved=saved)
                run["can_pause"] = (
                    live
                    and summary.mode == "flow"
                    and summary.can_pause
                    and (path / FLOW_STATE_FILE).is_file()
                    and not stop_requested(path)
                )
                found.append(run)
            for name in set(self._read) - seen:
                del self._read[name]
        return sorted(found, key=lambda run: run["name"], reverse=True)

    def get(self, name: str) -> dict[str, Any] | None:
        return next((run for run in self.runs() if run["name"] == name), None)

    def by_pid(self, pid: int, not_before: str | None = None) -> dict[str, Any] | None:
        """The run a process wrote, also if another carried it on since.

        Process numbers are reused, so ``not_before`` narrows it.
        """
        earliest = _when(not_before)
        for run in self.runs():
            begun = _when(run["started"])
            known = self._read[run["name"]][1].pids if run["name"] in self._read else []
            if pid not in (run["pid"], *known) or (earliest and begun and begun < earliest):
                continue
            return run
        return None

    def _refresh(self, name: str, log: Path, size: int) -> Summary:
        offset, summary = self._read.get(name, (0, Summary(name)))
        if size < offset:  # the log was replaced: start again
            offset, summary = 0, Summary(name)
        if size > offset:
            try:
                with log.open("rb") as handle:
                    handle.seek(offset)
                    data = handle.read(size - offset)
            except OSError:
                data = b""
            end = data.rfind(b"\n") + 1  # a half-written last line waits for the next call
            for line in data[:end].splitlines():
                try:
                    event = json.loads(line)
                except (json.JSONDecodeError, UnicodeDecodeError):
                    continue
                if isinstance(event, dict):
                    summary.feed(event)
            offset += end
        self._read[name] = (offset, summary)
        return summary
