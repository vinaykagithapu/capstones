"""Deterministic token estimation and integer-cent cost math.

Prices are stored in integer cents per million tokens and costs are rounded up
to whole cents per call. That keeps budgets exact and avoids floating point in
spending decisions.
"""

from __future__ import annotations

from typing import Any, Mapping, Sequence


def estimate_tokens(text: str) -> int:
    """A deliberately simple, deterministic token estimate (about 4 chars/token)."""
    if not text:
        return 0
    return max(1, (len(text) + 3) // 4)


def estimate_prompt_tokens(messages: Sequence[Mapping[str, Any]]) -> int:
    total = 0
    for message in messages:
        content = message.get("content", "")
        if isinstance(content, str):
            total += estimate_tokens(content)
        # Per-message framing overhead (role markers, separators).
        total += 4
    return total


def cost_cents(
    prompt_tokens: int,
    completion_tokens: int,
    *,
    input_cents_per_mtok: int,
    output_cents_per_mtok: int,
) -> int:
    """Cost of one call in whole cents, rounded up; free models cost 0."""
    for value in (
        prompt_tokens,
        completion_tokens,
        input_cents_per_mtok,
        output_cents_per_mtok,
    ):
        if not isinstance(value, int) or isinstance(value, bool):
            raise TypeError("token counts and prices must be integers")
    numerator = (
        prompt_tokens * input_cents_per_mtok
        + completion_tokens * output_cents_per_mtok
    )
    if numerator <= 0:
        return 0
    return (numerator + 999_999) // 1_000_000


def reservation_cents(
    messages: Sequence[Mapping[str, Any]],
    *,
    max_tokens: int,
    max_input_cents_per_mtok: int,
    max_output_cents_per_mtok: int,
) -> int:
    """Conservative upper-bound cost for a route, used to reserve daily budget."""
    return cost_cents(
        estimate_prompt_tokens(messages),
        max_tokens,
        input_cents_per_mtok=max_input_cents_per_mtok,
        output_cents_per_mtok=max_output_cents_per_mtok,
    )
