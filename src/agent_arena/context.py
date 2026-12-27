"""What a project has learned, kept where every agent that works on it can use it.

Each model tool has its own memory of a conversation, and none of them can read another's.
This is not that, and does not try to carry it across: a provider's session stays with its
provider (see ``AgentSpec.session``). This is the part that was never private: what the project
is for, what has been decided, what each piece of work produced and at which commit, and what
was verified. It is written down once, by whoever learned it, and handed to whichever agent
needs it next, whatever tool that agent is.

Nothing here is a new protocol. It uses what the tools already share:

``AGENTS.md``   the project's standing instructions, read from the repository and given to
                every agent the same way (``instructions``)
``SKILL.md``    reusable skills: a folder with a ``SKILL.md``; agents are told which exist and
                where, and read one when the work calls for it (``skills``)
MCP             the store is served as tools (search, get, add) by ``context_mcp.py``, so an
                agent can ask for more than it was given

The store itself is the same kind of thing as a run's event log: one JSON object on each line
of a file beside the runs (``_context/<project>.jsonl``), only ever added to. A record says what
kind of thing it is, where it came from (run, step, model, time) and which version of the work
it is about. Records marked ``private`` are never given to an agent or exported. Anything that
looks like a secret is taken out before a record is written.

An agent is not handed the whole store. ``select`` picks the few records that bear on the step
at hand (the files it touches, the words of its task, what was decided) within a budget, and
the step records which it was given, so what a run was told can be counted afterwards
(``measure``).
"""

from __future__ import annotations

import fcntl
import hashlib
import json
import os
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from .errors import ArenaError
from .events import read_events
from .handoffs import overlap
from .replies import unique_fields
from .runs import DEFAULT_RUN_ROOT, EVENTS_FILE

STORE = "_context"
KINDS = ("objective", "decision", "plan", "handoff", "verification", "artifact", "note")
SCOPES = ("project", "private")
MAX_BODY = 6000
MAX_INSTRUCTIONS = 12_000
BUDGET = 2400  # characters of the store one step is given, unless it asks for more
SKILL_FOLDERS = (".agents/skills", ".claude/skills", ".codex/skills", "skills")
# How much a kind matters to someone starting a piece of work, before anything ties it to them.
WEIGHT = {
    "decision": 3.0,
    "objective": 1.0,
    "verification": 1.5,
    "handoff": 1.5,
    "plan": 1.0,
    "artifact": 0.5,
    "note": 1.0,
}
REMOVED = "[removed: it looked like a secret]"
_SECRETS = [
    re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----[\s\S]*?-----END [A-Z ]*PRIVATE KEY-----"),
    re.compile(r"\b(?:sk|rk|pk)-[A-Za-z0-9_-]{16,}"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{20,}\b|\bgithub_pat_[A-Za-z0-9_]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{10,}"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"),
]
_NAMED = re.compile(
    r"""(?i)\b(password|passwd|secret|token|api[_-]?key|authorization)\b(["']?\s*[:=]\s*)"""
    r"""((?:Bearer|Basic)\s+\S+|"[^"]{6,}"|'[^']{6,}'|\S{6,})"""
)
_SECRET_NAME = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|CREDENTIAL")
_WORD = re.compile(r"[a-z][a-z0-9_]{2,}")
_COMMON = frozenset(
    {
        "the",
        "and",
        "for",
        "that",
        "this",
        "with",
        "from",
        "are",
        "was",
        "were",
        "not",
        "but",
        "have",
        "has",
        "had",
        "will",
        "would",
        "should",
        "can",
        "could",
        "its",
        "their",
        "them",
        "they",
        "you",
        "your",
        "into",
        "out",
        "when",
        "which",
        "what",
        "who",
        "how",
        "all",
        "any",
        "each",
        "one",
        "two",
        "use",
        "used",
        "using",
        "add",
        "make",
        "made",
        "set",
        "get",
        "put",
        "new",
        "old",
        "than",
        "then",
        "also",
        "only",
        "more",
        "most",
        "must",
        "may",
        "does",
        "done",
        "did",
        "per",
        "via",
    }
)


def redact(text: str) -> str:
    """The text with anything that looks like a secret taken out.

    Keys in the shapes the common services use, private keys, a value written after a name such
    as ``password`` or ``token``, and the value of any variable in this process's environment
    whose name says it is one.
    """
    out = text
    for name, value in os.environ.items():
        if len(value) >= 8 and _SECRET_NAME.search(name.upper()) and value in out:
            out = out.replace(value, REMOVED)
    for pattern in _SECRETS:
        out = pattern.sub(REMOVED, out)

    def named(match: re.Match[str]) -> str:
        if match.group(3).startswith("[removed"):  # already taken out, by its shape
            return match.group(0)
        return f"{match.group(1)}{match.group(2)}{REMOVED}"

    return _NAMED.sub(named, out)


def store_path(root: Path, repo: Path | None, name: str = "") -> Path:
    """Where a project's records are kept: beside the runs, one file for each project.

    A project is its repository's folder; two folders of the same name are told apart. A run
    with no repository has no project unless it is given a ``name``.
    """
    if repo is None and not name:
        raise ArenaError("shared context belongs to a project: give a repository or a name")
    if repo is not None:
        where = str(repo.expanduser().resolve())
        label = re.sub(r"[^a-z0-9]+", "-", repo.name.lower()).strip("-") or "project"
        key = f"{label}-{hashlib.sha256(where.encode()).hexdigest()[:8]}"
    else:
        key = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
        if not key:
            raise ArenaError("name the context with letters or digits")
    return root.expanduser() / STORE / f"{key}.jsonl"


def _record(line: bytes) -> dict[str, Any] | None:
    try:
        record = json.loads(line.decode("utf-8"), object_pairs_hook=unique_fields)
    except (ValueError, RecursionError):
        return None
    if isinstance(record, dict) and isinstance(record.get("id"), str):
        return record
    return None


class Store:
    """One project's records. Many processes can add to it at once; none rewrites it."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def records(self) -> list[dict[str, Any]]:
        """Every record, oldest first. A half-written last line is skipped."""
        # Only a literal LF ends a JSONL record. Unicode line separators can be
        # part of the body, and an incomplete UTF-8 tail must not hide earlier work.
        try:
            with self.path.open("rb") as handle:
                return [
                    record
                    for line in handle
                    if line.endswith(b"\n") and (record := _record(line)) is not None
                ]
        except OSError:
            return []

    def shared(self) -> list[dict[str, Any]]:
        """The records an agent may be given: not private, and not replaced by a later one."""
        records = [r for r in self.records() if r.get("scope") == "project"]
        replaced = {r["supersedes"] for r in records if isinstance(r.get("supersedes"), str)}
        return [record for record in records if record["id"] not in replaced]

    def get(self, record_id: str) -> dict[str, Any] | None:
        return next((record for record in self.records() if record["id"] == record_id), None)

    def add(
        self,
        kind: str,
        title: str,
        body: str = "",
        *,
        paths: list[str] | tuple[str, ...] = (),
        revision: str = "",
        source: dict[str, Any] | None = None,
        scope: str = "project",
        supersedes: str = "",
    ) -> dict[str, Any]:
        """Write one thing down. Repeating it in the same scope adds nothing.

        ``source`` is where it came from: the run, the step, who (``by``). ``revision`` is the
        version of the work it is about: a commit, or a hash of an answer.
        """
        if kind not in KINDS:
            raise ArenaError(f"a record is one of: {', '.join(KINDS)}")
        if scope not in SCOPES:
            raise ArenaError(f"a record's scope is one of: {', '.join(SCOPES)}")
        title = " ".join(redact(title).split())[:300]
        if not title:
            raise ArenaError("a record needs a title: one line saying what it is")
        body = redact(body).strip()[:MAX_BODY]
        revision = redact(revision)
        told = f"{kind}\n{title}\n{body}\n{revision}".encode()
        # Older IDs omitted scope. Keep them for retries without returning a private
        # record or its provenance to a writer adding the same text to the project.
        legacy_id = "c" + hashlib.sha256(told).hexdigest()[:11]
        record_id = "c" + hashlib.sha256(scope.encode() + b"\n" + told).hexdigest()[:11]
        record = {
            "id": record_id,
            "time": datetime.now(UTC).isoformat(timespec="seconds"),
            "kind": kind,
            "title": title,
            "body": body,
            "paths": [redact(str(path)) for path in paths][:64],
            "revision": revision,
            "source": {
                redact(str(key)): redact(str(value))
                for key, value in (source or {}).items()
                if value
            },
            "scope": scope,
        }
        if supersedes:
            record["supersedes"] = redact(supersedes)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        wanted, legacy = record_id.encode(), legacy_id.encode()
        with self.path.open("a+b") as handle:
            fcntl.flock(handle, fcntl.LOCK_EX)  # one writer at a time, across processes
            handle.seek(0)
            for line in handle:
                if not line.endswith(b"\n"):
                    raise ArenaError("The last project record is incomplete. No entry was added.")
                if wanted in line or legacy in line:
                    existing = _record(line)
                    if (
                        existing
                        and existing.get("scope") == scope
                        and existing["id"] in (record_id, legacy_id)
                    ):
                        return existing
            handle.seek(0, os.SEEK_END)
            handle.write(json.dumps(record, ensure_ascii=False).encode() + b"\n")
            handle.flush()
        return record


def _terms(text: str) -> set[str]:
    return {word for word in _WORD.findall(text.lower()) if word not in _COMMON}


def select(
    records: list[dict[str, Any]],
    *,
    words: str = "",
    paths: list[str] | tuple[str, ...] = (),
    kinds: tuple[str, ...] = (),
    budget: int = BUDGET,
    skip_run: str = "",
) -> list[dict[str, Any]]:
    """The records that bear on one piece of work, within ``budget`` characters.

    A record is tied to the work by a file both name, or by words they share. Decisions and
    objectives count without a tie: they are what everyone on the project should know. Among
    those, newer and more closely tied come first. ``skip_run`` leaves out what a run wrote
    itself: its own steps are already told that directly.
    """
    wanted = _terms(words)
    scored = []
    for place, record in enumerate(records):
        if skip_run and (record.get("source") or {}).get("run") == skip_run:
            continue
        if kinds and record["kind"] not in kinds:
            continue
        same_files = overlap(list(paths), list(record.get("paths") or []))
        common = wanted & _terms(f"{record['title']} {record.get('body', '')}")
        if not same_files and not common and record["kind"] not in ("decision", "objective"):
            continue
        score = WEIGHT.get(record["kind"], 1.0) + (4.0 if same_files else 0.0)
        score += min(len(common), 8) * 0.5 + place / max(1, len(records))
        scored.append((score, place, record))
    chosen: list[tuple[int, dict[str, Any]]] = []
    spent = 0
    for _, place, record in sorted(scored, key=lambda item: (-item[0], -item[1])):
        cost = len(line_of(record))
        if spent + cost > budget and chosen:
            continue
        chosen.append((place, record))
        spent += cost
    return [record for _, record in sorted(chosen, key=lambda item: item[0])]


def line_of(record: dict[str, Any]) -> str:
    """One record as an agent is shown it: what it is, where it came from, what it says."""
    source = record.get("source") or {}
    tag = [record["kind"], str(record.get("time", ""))[:10]]
    if source.get("by"):
        tag.append(f"by {source['by']}")
    if record.get("revision"):
        tag.append(f"at {str(record['revision'])[:8]}")
    body = str(record.get("body") or "").strip()
    more = f"\n  {' '.join(body.split())[:420]}" if body and body != record["title"] else ""
    return (
        f"- [{' · '.join(part for part in tag if part)}] {record['title']} ({record['id']}){more}"
    )


def render(chosen: list[dict[str, Any]], total: int, tools: bool = False) -> str:
    """The section of a prompt that says what is already known."""
    if not chosen:
        return ""
    more = (
        " Ask the context tools (context_search, context_get) for anything else." if tools else ""
    )
    lines = "\n".join(line_of(record) for record in chosen)
    return (
        "## What is already known about this project\n"
        f"From the project's shared record: {len(chosen)} of {total} entries, chosen for this "
        f"piece of work. Each says where it came from.{more}\n\n{lines}\n"
    )


# --------------------------------------------------------------------------- instructions, skills


def instructions(repo: Path) -> str:
    """The project's standing instructions: its ``AGENTS.md``, as written."""
    try:
        text = (repo / "AGENTS.md").read_text(encoding="utf-8")
    except OSError:
        return ""
    return text.strip()[:MAX_INSTRUCTIONS]


def _front_matter(text: str) -> dict[str, str]:
    """The ``name: value`` lines between the ``---`` lines at the top of a ``SKILL.md``."""
    if not text.startswith("---"):
        return {}
    _, _, rest = text.partition("\n")
    head, found, _ = rest.partition("\n---")
    if not found:
        return {}
    fields: dict[str, str] = {}
    key = ""
    for line in head.splitlines():
        if line[:1].isspace() and key:  # a value carried on to the next line
            fields[key] = f"{fields[key]} {line.strip()}".strip()
            continue
        name, colon, value = line.partition(":")
        if colon and name.strip():
            key = name.strip()
            fields[key] = value.strip().strip("\"'").lstrip(">|").strip()
    return fields


def skills(repo: Path) -> list[dict[str, str]]:
    """The skills a project keeps: each a folder holding a ``SKILL.md`` with a name and a
    description. Looked for where the tools keep them (``.agents/skills``, ``.claude/skills``,
    ``.codex/skills``, ``skills``); the first folder to hold a skill of a name wins."""
    found: dict[str, dict[str, str]] = {}
    for folder in SKILL_FOLDERS:
        base = repo / folder
        if not base.is_dir():
            continue
        for path in sorted(base.glob("*/SKILL.md")):
            try:
                fields = _front_matter(path.read_text(encoding="utf-8"))
            except OSError:
                continue
            name = fields.get("name") or path.parent.name
            if name not in found and fields.get("description"):
                found[name] = {
                    "name": name,
                    "description": fields["description"][:400],
                    "path": str(path.relative_to(repo)),
                }
    return list(found.values())


def render_skills(found: list[dict[str, str]]) -> str:
    if not found:
        return ""
    lines = "\n".join(f"- {one['name']}: {one['description']} ({one['path']})" for one in found)
    return (
        "## Skills this project keeps\nEach is a file of instructions for one kind of work. "
        f"Read the one that fits before you start; leave the others.\n\n{lines}\n"
    )


# --------------------------------------------------------------------------- taking it elsewhere


def export_bundle(store: Store, repo: Path | None = None) -> dict[str, Any]:
    """Everything shared about a project, as one plain object another tool can read.

    Private records stay behind. With a repository, its instructions and the list of its
    skills go too, as they are written there: the bundle adds nothing of its own to them.
    """
    bundle: dict[str, Any] = {
        "format": "agent-workflow-orchestrator/context",
        "version": 1,
        "exported": datetime.now(UTC).isoformat(timespec="seconds"),
        "records": store.shared(),
    }
    if repo is not None:
        bundle["instructions"] = {"file": "AGENTS.md", "text": instructions(repo)}
        bundle["skills"] = skills(repo)
    return bundle


def import_bundle(store: Store, bundle: object) -> int:
    """Add a bundle's records to a store. Returns how many were new.

    Each keeps where it first came from, and gains a note of the import. A record the store
    already has is left alone; nothing is ever marked private or shared by a bundle's say-so.
    """
    if not isinstance(bundle, dict) or not isinstance(bundle.get("records"), list):
        raise ArenaError("that is not a context bundle: it has no records")
    if (
        bundle.get("version", 1) != 1
        or bundle.get("format", "agent-workflow-orchestrator/context")
        != "agent-workflow-orchestrator/context"
    ):
        raise ArenaError("unsupported context bundle format or version")
    have = {record["id"] for record in store.records()}
    added = 0
    for record in bundle["records"]:
        if (
            not isinstance(record, dict)
            or record.get("kind") not in KINDS
            or record.get("scope", "project") != "project"
        ):
            continue
        source = dict(record.get("source") or {}) if isinstance(record.get("source"), dict) else {}
        source["imported"] = str(bundle.get("exported") or "")
        made = store.add(
            record["kind"],
            str(record.get("title") or ""),
            str(record.get("body") or ""),
            paths=[str(path) for path in record.get("paths") or []],
            revision=str(record.get("revision") or ""),
            source=source,
        )
        if made["id"] not in have:
            have.add(made["id"])
            added += 1
    return added


# --------------------------------------------------------------------------- counting


def measure(run_dir: Path) -> dict[str, Any]:
    """What a run's agents were told from the store, and what the run read and wrote.

    ``told`` is every character of shared context put in front of an agent; ``repeated`` is
    the part of that which some agent of the same run had already been given. Tokens are the
    tools' own counts.
    """
    seen: dict[str, int] = {}
    told = repeated = steps = 0
    read = wrote = calls = 0
    state = ""
    for event in read_events(run_dir / EVENTS_FILE):
        kind = event.get("kind")
        given = event.get("context") if kind == "step_started" else None
        if isinstance(given, dict):
            steps += 1
            told += int(given.get("chars") or 0)
            for record_id, size in (given.get("sizes") or {}).items():
                if record_id in seen:
                    repeated += int(size)
                seen[record_id] = seen.get(record_id, 0) + 1
        elif kind == "agent_finished":
            for call in event.get("calls") or []:
                calls += 1
                counted = int(call.get("input") or 0)
                if not call.get("input_includes_cache_read"):
                    counted += int(call.get("cache_read") or 0) + int(call.get("cache_write") or 0)
                read += counted
                wrote += int(call.get("output") or 0)
        elif kind == "run_finished":
            state = str(event.get("state") or ("passed" if event.get("ok") else "failed"))
    return {
        "run": run_dir.name,
        "state": state,
        "steps_given_context": steps,
        "records_given": len(seen),
        "context_chars": told,
        "repeated_chars": repeated,
        "tokens_read": read,
        "tokens_written": wrote,
        "model_calls": calls,
    }


# --------------------------------------------------------------------------- command line


def add_arguments(parser: Any) -> None:
    parser.add_argument(
        "action",
        choices=("show", "add", "search", "export", "import", "measure", "mcp"),
        help="show or search what is recorded, add to it, export or import it, count what "
        "runs were given (measure RUN ...), or serve it to an agent as tools (mcp)",
    )
    parser.add_argument(
        "words",
        nargs="*",
        help="add: KIND TITLE; search: the words; import: the file; measure: the runs",
    )
    parser.add_argument("--repo", help="the project's repository (default: this folder)")
    parser.add_argument("--name", help="a context with no repository, by name")
    parser.add_argument("--store", help="mcp: the file of records to serve")
    parser.add_argument("--body", default="", help="add: the rest of what there is to say")
    parser.add_argument("--path", action="append", default=[], help="add: a file it is about")
    parser.add_argument("--private", action="store_true", help="add: never given to an agent")
    parser.add_argument("--to", help="export: write the bundle here instead of printing it")
    parser.add_argument("--out", help=f"where runs are kept (default {DEFAULT_RUN_ROOT})")


def run(args: Any, out: Any = None) -> int:
    import sys

    stream = out or sys.stdout
    root = Path(args.out).expanduser() if args.out else DEFAULT_RUN_ROOT.expanduser()
    if args.action == "mcp":
        from .context_mcp import serve

        if not args.store:
            raise ArenaError("context mcp needs --store, the file of records to serve")
        return serve(Path(args.store).expanduser())
    if args.action == "measure":
        if not args.words:
            raise ArenaError("measure which runs? give their folders or names")
        for wanted in args.words:
            run_dir = Path(wanted).expanduser()
            if not (run_dir / EVENTS_FILE).is_file():
                run_dir = root / Path(wanted).name
            if not (run_dir / EVENTS_FILE).is_file():
                raise ArenaError(f"no such run: {wanted}")
            print(json.dumps(measure(run_dir)), file=stream)
        return 0
    repo = None if args.name else Path(args.repo or ".").expanduser().resolve()
    store = Store(store_path(root, repo, args.name or ""))
    if args.action == "add":
        if len(args.words) < 2:
            raise ArenaError(
                f"add what? write: add KIND TITLE (a kind is one of {', '.join(KINDS)})"
            )
        made = store.add(
            args.words[0],
            " ".join(args.words[1:]),
            args.body,
            paths=args.path,
            scope="private" if args.private else "project",
            source={"by": "you"},
        )
        print(f"Recorded as {made['id']}.", file=stream)
    elif args.action == "import":
        if not args.words:
            raise ArenaError("import which file?")
        try:
            bundle = json.loads(
                Path(args.words[0]).expanduser().read_text(encoding="utf-8"),
                object_pairs_hook=unique_fields,
            )
        except (OSError, ValueError) as exc:
            raise ArenaError(f"cannot read that bundle: {exc}") from exc
        print(f"{import_bundle(store, bundle)} new entries.", file=stream)
    elif args.action == "export":
        text = json.dumps(export_bundle(store, repo), indent=2, ensure_ascii=False) + "\n"
        if args.to:
            Path(args.to).expanduser().write_text(text, encoding="utf-8")
            print(f"Wrote {args.to}.", file=stream)
        else:
            print(text, end="", file=stream)
    else:
        records = store.shared()
        chosen = (
            select(records, words=" ".join(args.words), budget=100_000) if args.words else records
        )
        if args.action == "search" and not args.words:
            raise ArenaError("search for what?")
        print(f"{len(chosen)} of {len(records)} shared entries ({store.path})", file=stream)
        for record in chosen:
            print(line_of(record), file=stream)
    return 0
