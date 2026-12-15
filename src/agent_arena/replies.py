"""Reading what a model wrote back, when it was asked for JSON.

Models wrap JSON in prose and code fences however plainly they are asked not to. This finds the
one object in a reply: a plan's sub-tasks, a reviewer's verdict.
"""

from __future__ import annotations

import json
import re
from typing import Any

from .errors import ProviderError

JSON_FENCE = re.compile(r"```(?:json)?\s*(\{.*\})\s*```", re.DOTALL)


def extract_json_object(text: str) -> dict[str, Any]:
    """The JSON object in ``text``: the whole reply, a fenced block, or its outermost braces.

    Raises ``ProviderError`` when there is none, so prose alone is never read as an answer.
    """
    candidates = [text.strip()]
    match = JSON_FENCE.search(text)
    if match:
        candidates.append(match.group(1))
    first = text.find("{")
    last = text.rfind("}")
    if first >= 0 and last > first:
        candidates.append(text[first : last + 1])
    for candidate in candidates:
        try:
            value = json.loads(candidate)
        except json.JSONDecodeError:
            continue
        if isinstance(value, dict):
            return value
    raise ProviderError("model response did not contain one valid JSON object")
