"""Graders for the loop-budget eval set.

Every item is graded by a deterministic rule, not by a judge model. A judge
would need a second model call per item, and on a two-core CPU that cost is the
same order as the measurement itself. Deterministic grading also means the
number recorded at loop=1 is comparable with the number recorded at loop=4
years later.
"""

from __future__ import annotations

import re

NUMBER_RE = re.compile(r"[-+]?\d[\d,]*(?:\.\d+)?")


def normalize(text: str) -> str:
    """Lowercase, collapse whitespace, strip surrounding punctuation."""
    text = text.strip().lower()
    text = re.sub(r"\s+", " ", text)
    return text.strip(" \t\n\"'`.,:;!?")


def extract_number(text: str) -> float | None:
    """Return the last number in the text, or None.

    Last, not first: a model that reasons out loud ends with its answer, and a
    model that answers directly has only one number.
    """
    matches = NUMBER_RE.findall(text)
    if not matches:
        return None
    raw = matches[-1].replace(",", "")
    try:
        return float(raw)
    except ValueError:
        return None


def grade(item: dict, answer: str) -> dict:
    """Grade one answer against one eval item.

    Returns {"passed": bool, "reason": str}. The reason is recorded verbatim in
    the results file so a wrong number can be traced to a grader bug or a model
    bug without re-running inference.
    """
    kind = item["grade"]
    expected = item["answer"]

    if kind == "numeric":
        got = extract_number(answer)
        if got is None:
            return {"passed": False, "reason": "no number in answer"}
        want = float(expected)
        if abs(got - want) <= max(1e-6, abs(want) * 1e-4):
            return {"passed": True, "reason": f"{got:g} == {want:g}"}
        return {"passed": False, "reason": f"{got:g} != {want:g}"}

    if kind == "contains":
        if normalize(expected) in normalize(answer):
            return {"passed": True, "reason": f"contains {expected!r}"}
        return {"passed": False, "reason": f"missing {expected!r}"}

    if kind == "equals":
        if normalize(answer) == normalize(expected):
            return {"passed": True, "reason": "exact match"}
        return {"passed": False, "reason": f"expected {expected!r}"}

    raise ValueError(f"unknown grader {kind!r} on item {item.get('id')}")


def load_items(path) -> list[dict]:
    """Load the JSONL eval set."""
    import json

    items = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if line:
                items.append(json.loads(line))
    return items
