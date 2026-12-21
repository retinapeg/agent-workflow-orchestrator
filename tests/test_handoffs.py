"""A part that reads what another part writes: when it is flagged and when it is left alone.

The cases are the ones an outside review of the December engine asked for (14 December 2026).
Nothing here runs an agent.
"""

from __future__ import annotations

from typing import Any

import pytest

from agent_arena.errors import ArenaError
from agent_arena.handoffs import before, handoffs, order, overlap, parse

SCHEMA = {"id": "schema", "task": "Set VERSION to 2.", "files": ["schema.py"]}
CLIENT = {
    "id": "client",
    "task": "Pin EXPECTED to the visible schema.",
    "files": ["client.py"],
    "context": ["schema.py"],
}
NOTES = {"id": "notes", "task": "Write an unrelated note.", "files": ["notes.txt"]}


def found(*parts: dict[str, Any]) -> list[tuple[str, str, tuple[str, ...]]]:
    return [(h.reader, h.writer, h.paths) for h in handoffs(parse(list(parts), len(parts)))]


def test_an_unordered_read_of_another_parts_output_is_flagged_once_in_either_order() -> None:
    for parts in ((SCHEMA, CLIENT, NOTES), (CLIENT, NOTES, SCHEMA)):
        assert found(*parts) == [("client", "schema", ("schema.py",))]
    (warning,) = handoffs(parse([SCHEMA, CLIENT, NOTES], 3))
    assert "Part client reads schema.py while part schema may change it" in warning.message
    assert "add schema to client's depends_on" in warning.message
    # It guesses nothing: listing the writer first does not make the reader wait for it.
    assert [part.needs for part in parse([SCHEMA, CLIENT, NOTES], 3)] == [(), (), ()]


def test_a_reader_that_depends_on_the_writer_is_not_flagged_even_through_another_part() -> None:
    direct = {**CLIENT, "depends_on": ["schema"]}
    assert found(SCHEMA, direct, NOTES) == []
    middle = {
        "id": "codegen",
        "task": "Generate stubs.",
        "files": ["stubs.py"],
        "depends_on": ["schema"],
    }
    through = {**CLIENT, "depends_on": ["codegen"]}
    assert found(SCHEMA, middle, through) == []
    parts = parse([through, middle, SCHEMA], 3)
    assert order(parts) == [
        "schema",
        "codegen",
        "client",
    ]  # dependencies first, whatever the listing
    assert before(parts)["client"] == {"codegen", "schema"}


def test_a_reader_meant_to_finish_before_the_writer_keeps_its_declared_order() -> None:
    old_reader = {**CLIENT, "task": "Record the schema as it is today."}
    writer_after = {**SCHEMA, "depends_on": ["client"]}
    assert found(writer_after, old_reader) == []
    assert order(parse([writer_after, old_reader], 2)) == ["client", "schema"]


def test_two_readers_and_an_unrelated_writer_stay_side_by_side() -> None:
    other = {
        "id": "docs",
        "task": "Describe the schema.",
        "files": ["docs.md"],
        "context": ["README.md"],
    }
    reader = {
        "id": "audit",
        "task": "Count the fields.",
        "files": ["audit.txt"],
        "context": ["README.md"],
    }
    parts = parse([other, reader, NOTES], 3)
    assert handoffs(parts) == [] and all(part.needs == () for part in parts)


def test_paths_are_compared_as_the_file_system_compares_them() -> None:
    shout = {**CLIENT, "context": ["Schema.PY"]}
    assert found(SCHEMA, shout) == [("client", "schema", ("Schema.PY",))]
    folder = {**CLIENT, "context": ["src"]}
    inside = {**SCHEMA, "files": ["src/models/schema.py"]}
    assert found(inside, folder) == [("client", "schema", ("src",))]
    assert overlap(["src/a.py"], ["src/ab.py"]) == []  # a name that only begins the same
    assert overlap(["./schema.py"], ["schema.py"]) == ["./schema.py"]
    accent = {**CLIENT, "context": ["café.py"]}  # one character, or a letter and an accent
    assert found({**SCHEMA, "files": ["café.py"]}, accent) == [("client", "schema", ("café.py",))]


def test_two_parts_that_write_the_same_file_are_put_in_the_plans_order() -> None:
    again = {"id": "bump", "task": "Add a field.", "files": ["schema.py"]}
    parts = parse([SCHEMA, again, NOTES], 3)
    assert [(part.id, part.needs) for part in parts] == [
        ("schema", ()),
        ("bump", ("schema",)),
        ("notes", ()),
    ]
    assert parts[1].implied == ("schema",) and parts[1].depends_on == ()
    # A reader that says it needs the first writer is asked about the second.
    reader = {**CLIENT, "depends_on": ["schema"]}
    assert found(SCHEMA, again, reader) == [("client", "bump", ("schema.py",))]
    # Already ordered the other way round by the plan: nothing is added, nothing loops.
    reverse = parse([{**SCHEMA, "depends_on": ["bump"]}, again], 2)
    assert [(part.id, part.needs) for part in reverse] == [("schema", ("bump",)), ("bump", ())]


def test_mac_case_and_accent_aliases_share_a_single_writer_at_a_time() -> None:
    parts = parse(
        [
            {"id": str(index), "task": "Update the schema", "files": [path]}
            for index, path in enumerate(("café.py", "CAFÉ.py", "cafe\u0301.py"))
        ],
        3,
    )
    assert before(parts) == {"0": set(), "1": {"0"}, "2": {"0", "1"}}


def test_a_plan_that_cannot_be_run_is_refused_before_anything_starts() -> None:
    def refused(*parts: Any, count: int | None = None) -> str:
        with pytest.raises(ArenaError) as caught:
            parse(list(parts), len(parts) if count is None else count)
        return str(caught.value)

    assert "did not share the work out into 3 parts" in refused(SCHEMA, CLIENT, count=3)
    circle = refused({**SCHEMA, "depends_on": ["client"]}, {**CLIENT, "depends_on": ["schema"]})
    assert "wait for each other in a circle" in circle and "schema" in circle and "client" in circle
    assert "depends on ghost, which is not a part" in refused({**CLIENT, "depends_on": ["ghost"]})
    assert "depends on itself" in refused({**SCHEMA, "depends_on": ["schema"]})
    assert "two parts are called schema" in refused(SCHEMA, SCHEMA)
    assert "does not say what is to be done" in refused({"id": "empty", "files": ["a.py"]})
    assert "must be a path inside the repository" in refused({**SCHEMA, "files": ["../etc/passwd"]})
    assert "must be a path inside the repository" in refused({**SCHEMA, "context": ["/etc/passwd"]})
    assert "lists the same file twice" in refused({**SCHEMA, "files": ["schema.py", "SCHEMA.py"]})
    assert "an id is letters" in refused({**SCHEMA, "id": "has space"})


def test_plain_text_parts_still_work_and_say_nothing_about_files() -> None:
    parts = parse(["Write a.txt holding A", {"task": "Write b.txt holding B"}], 2)
    assert [(part.id, part.task, part.files) for part in parts] == [
        ("part-1", "Write a.txt holding A", ()),
        ("part-2", "Write b.txt holding B", ()),
    ]
    assert handoffs(parts) == []  # nothing declared, so nothing can be told
