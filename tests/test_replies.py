from __future__ import annotations

import pytest

from agent_arena.errors import ProviderError
from agent_arena.replies import extract_json_object


def test_extracts_json_without_accepting_prose_only() -> None:
    assert extract_json_object('prefix {"winner":"a"} suffix') == {"winner": "a"}
    with pytest.raises(ProviderError):
        extract_json_object("no object")


def test_reads_a_fenced_block_and_refuses_a_list() -> None:
    fenced = 'Here you go:\n```json\n{"approved": false, "findings": ["x"]}\n```\nThanks.'
    assert extract_json_object(fenced) == {"approved": False, "findings": ["x"]}
    with pytest.raises(ProviderError):
        extract_json_object('["not", "an", "object"]')
