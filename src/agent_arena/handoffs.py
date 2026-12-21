"""What the parts of a shared-out job need from each other, and what a plan leaves unsaid.

A plan shares work out into parts that are done at the same time, each in a checkout of its
own. A part says three things, and two of them are easily taken for one:

``files``       what it writes
``context``     what it needs to *look at*
``depends_on``  which parts must be finished and accepted *before it starts*

Only ``depends_on`` orders the work. A part that lists another part's file under ``context``
is shown that file as it stood when the run began, unless it also depends on that part, in
which case it starts from that part's accepted result. Two parts that write different files
can therefore still need to run in order: a client generated from a schema, a caller of a
function whose signature is changing.

Whether an unordered read is a mistake cannot be told from the plan. ``handoffs`` says where
one is, naming both parts and the path, and guesses nothing: it never takes the order the
parts were listed in for the order they must be done in.

This was found on the December engine (snapshot d904230e) with an offline experiment, and
holds for any engine that starts parts side by side. ``tests/test_handoffs.py`` keeps the
cases.
"""

from __future__ import annotations

import graphlib
import re
import stat
import unicodedata
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .errors import ArenaError

ID = re.compile(r"[A-Za-z0-9_-]{1,48}")
MAX_PATHS = 32


@dataclass(frozen=True)
class Part:
    id: str
    task: str
    files: tuple[str, ...] = ()
    context: tuple[str, ...] = ()
    depends_on: tuple[str, ...] = ()
    implied: tuple[str, ...] = ()  # parts it waits for because both write the same file

    @property
    def needs(self) -> tuple[str, ...]:
        """Every part that must be done before this one, declared or implied."""
        return tuple(dict.fromkeys([*self.depends_on, *self.implied]))

    def as_dict(self) -> dict[str, object]:
        return {
            "id": self.id,
            "task": self.task,
            "files": list(self.files),
            "context": list(self.context),
            "depends_on": list(self.depends_on),
            "implied": list(self.implied),
        }


@dataclass(frozen=True)
class Handoff:
    """One part reads what another may change, and nothing says which comes first."""

    reader: str
    writer: str
    paths: tuple[str, ...]

    @property
    def message(self) -> str:
        what = ", ".join(self.paths)
        return (
            f"Part {self.reader} reads {what} while part {self.writer} may change it, and "
            f"nothing says which comes first: {self.reader} starts from it as it stands now. "
            f"If {self.reader} needs {self.writer}'s version, add {self.writer} to "
            f"{self.reader}'s depends_on. If it is meant to read it as it was, make "
            f"{self.writer} depend on {self.reader}."
        )


def _key(path: str) -> str:
    """A path as the file system compares it: a Mac's volumes ignore case and how an accent
    is written. (The December engine's rule, kept so that plans mean the same in both.)"""
    clean = str(PurePosixPath(path.strip().replace("\\", "/")))
    return unicodedata.normalize("NFD", clean.casefold())


def check_spellings(parts: list[Part], tracked: list[str]) -> None:
    """Use one literal spelling per file and directory, including files yet to be created."""
    names: dict[str, str] = {}

    def check(path: str, *, planned: bool) -> None:
        prefix = ""
        for component in path.split("/"):
            prefix = f"{prefix}/{component}" if prefix else component
            key = unicodedata.normalize("NFD", prefix.casefold())
            if key not in names:
                if not planned:
                    return  # no assignment touches this subtree
                names[key] = prefix
            elif names[key] != prefix:
                raise ArenaError(f"Use one exact Git spelling for {names[key]!r} and {prefix!r}.")

    for part in parts:
        for path in part.files:
            check(path, planned=True)
    for path in tracked:
        check(path, planned=False)


def editable_path(root: Path, path: str) -> bool:
    """An assignment must name a regular file or a new file, never a redirect."""
    name = Path(path)
    if (
        not path.isprintable()
        or name.is_absolute()
        or not name.parts
        or any(part.casefold() in (".git", "..") for part in name.parts)
    ):
        return False
    for index, part in enumerate(name.parts):
        root /= part
        try:
            mode = root.lstat().st_mode
        except FileNotFoundError:
            return True
        if not (stat.S_ISREG(mode) if index == len(name.parts) - 1 else stat.S_ISDIR(mode)):
            return False
    return True


def overlap(left: tuple[str, ...] | list[str], right: tuple[str, ...] | list[str]) -> list[str]:
    """The paths in ``left`` that are, hold, or lie inside a path in ``right``."""
    theirs = [_key(path) for path in right]
    found = []
    for path in left:
        mine = _key(path)
        if any(
            mine == other or mine.startswith(other + "/") or other.startswith(mine + "/")
            for other in theirs
        ):
            found.append(path)
    return found


def _paths(value: object, what: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list) or len(value) > MAX_PATHS:
        raise ArenaError(f"{what} is a list of at most {MAX_PATHS} paths")
    out = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ArenaError(f"{what} holds something that is not a path")
        path = PurePosixPath(item.strip().replace("\\", "/"))
        if path.is_absolute() or ".." in path.parts or str(path) == ".":
            raise ArenaError(f"{what}: {item!r} must be a path inside the repository")
        out.append(str(path))
    return tuple(out)


def parse(value: object, count: int) -> list[Part]:
    """A plan's parts, checked, with overlapping writers put in order.

    Each part is an object with ``task`` and, if the plan says, ``id``, ``files``, ``context``
    and ``depends_on``. Plain text is a part that says nothing about its files. Raises
    ArenaError for what cannot be run: the wrong number of parts, a dependency on a part that
    is not there, parts that wait for each other in a circle.
    """
    if not isinstance(value, list) or len(value) != count:
        raise ArenaError(f"the plan did not share the work out into {count} parts")
    parts: list[Part] = []
    for number, item in enumerate(value, start=1):
        if isinstance(item, str):
            item = {"task": item}
        if not isinstance(item, dict):
            raise ArenaError(f"part {number} is neither text nor an object")
        name = str(item.get("id") or f"part-{number}")
        where = f"part {name}"
        if not ID.fullmatch(name):
            raise ArenaError(f"{where}: an id is letters, digits, - and _")
        if any(part.id == name for part in parts):
            raise ArenaError(f"two parts are called {name}")
        task = item.get("task")
        if not isinstance(task, str) or not task.strip():
            raise ArenaError(f"{where} does not say what is to be done")
        needs = item.get("depends_on") or []
        if not isinstance(needs, list) or not all(isinstance(need, str) for need in needs):
            raise ArenaError(f"{where}: depends_on is a list of the ids of other parts")
        files = _paths(item.get("files"), f"{where}: files")
        if any(
            overlap([path], [*files[:index], *files[index + 1 :]])
            for index, path in enumerate(files)
        ):
            raise ArenaError(f"{where} lists the same file twice")
        parts.append(
            Part(
                id=name,
                task=task.strip(),
                files=files,
                context=_paths(item.get("context"), f"{where}: context"),
                depends_on=tuple(dict.fromkeys(needs)),
            )
        )
    known = {part.id for part in parts}
    for part in parts:
        for need in part.depends_on:
            if need == part.id:
                raise ArenaError(f"part {part.id} depends on itself")
            if need not in known:
                raise ArenaError(f"part {part.id} depends on {need}, which is not a part")
    order(parts)  # raises if the parts wait for each other in a circle
    return serialised(parts)


def order(parts: list[Part]) -> list[str]:
    """The parts with every dependency ahead of what needs it, otherwise as the plan had them."""
    sorter = graphlib.TopologicalSorter({part.id: set(part.needs) for part in parts})
    try:
        sorter.prepare()
    except graphlib.CycleError as exc:
        circle = " -> ".join(str(name) for name in exc.args[1])
        raise ArenaError(f"the parts wait for each other in a circle: {circle}") from exc
    place = {part.id: index for index, part in enumerate(parts)}
    done: list[str] = []
    while sorter.is_active():
        ready = sorted(sorter.get_ready(), key=lambda name: place[name])
        done.extend(ready)
        sorter.done(*ready)
    return done


def before(parts: list[Part]) -> dict[str, set[str]]:
    """For each part, every part that is done before it, directly or through others."""
    needs = {part.id: set(part.needs) for part in parts}
    found: dict[str, set[str]] = {}

    def ahead(name: str) -> set[str]:
        if name not in found:
            found[name] = set()
            for need in needs[name]:
                found[name] |= {need} | ahead(need)
        return found[name]

    for part in parts:
        ahead(part.id)
    return found


def serialised(parts: list[Part]) -> list[Part]:
    """Two parts that write the same file cannot be done side by side: the later waits.

    The order is the plan's own. This is the one place order is taken from it, and only
    because merging two versions of one file is not something to leave to chance. A pair the
    plan has already put in order, either way round, is left as it is.
    """
    implied: dict[str, list[str]] = {part.id: [] for part in parts}

    def so_far() -> list[Part]:
        return [
            Part(p.id, p.task, p.files, p.context, p.depends_on, tuple(implied[p.id]))
            for p in parts
        ]

    for index, part in enumerate(parts):
        for earlier in parts[:index]:
            if not overlap(part.files, earlier.files):
                continue
            ahead = before(so_far())
            if earlier.id not in ahead[part.id] and part.id not in ahead[earlier.id]:
                implied[part.id].append(earlier.id)
    return so_far()


def handoffs(parts: list[Part]) -> list[Handoff]:
    """Every unordered pair where one part reads what the other writes."""
    ahead = before(parts)
    found = []
    for reader in parts:
        for writer in parts:
            if reader.id == writer.id:
                continue
            shared = overlap(reader.context, writer.files)
            if shared and writer.id not in ahead[reader.id] and reader.id not in ahead[writer.id]:
                found.append(Handoff(reader.id, writer.id, tuple(shared)))
    return found
