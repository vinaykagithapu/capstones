"""Choose a loop count per request.

The loop count is the only knob Dory2.0 exposes, and it is a *load-time* knob in
llama.cpp. So routing is really "which already-running server do I send this to",
and the policy below has to be cheap enough to run before the request, not after
it.

Three strategies are implemented so they can be compared on the same eval set:

  floor     the cheapest tier, for everything. The accuracy floor, the cost floor.
  ceiling   the most expensive tier, for everything. The accuracy ceiling.
  rule      static classifier on the prompt: obvious reasoning-shaped requests
            get the expensive tier, chit-chat gets the cheap one.
  escalate  try the cheap tier, then re-ask the expensive tier if the cheap
            answer fails a structural check.

`rule` and `escalate` differ in when they pay: rule pays up front on a guess,
escalate pays only when the cheap answer looks wrong, but pays twice when it does.
"""

from __future__ import annotations

import re

STRATEGIES = ("floor", "ceiling", "rule", "escalate")

# Markers of a request whose answer needs more than surface recall. Kept as plain
# substrings/regexes on purpose: this runs on every request and must cost
# microseconds, well below the ~1 s prefill it is trying to save.
HARD_MARKERS = (
    r"\bhow many\b",
    r"\bwhat is\b.*[0-9]",
    r"\d+\s*[+\-*/^%]\s*\d+",
    r"\bpercent\b|%",
    r"\baverage\b",
    r"\bsequence\b",
    r"\bnext number\b",
    r"\bif\b.*\bthen\b",
    r"\bprove\b|\bderive\b",
    r"\bsql\b|\bselect\b|\bcount\(",
    r"\bcomplexity\b|\bbig-o\b|\bO\(",
    r"```",
    r"\bdebug\b|\btraceback\b|\bstack trace\b",
    r"\bstep by step\b|\bshow your work\b",
    r"\bcalculate\b|\bcompute\b|\bsolve\b",
)
HARD_RE = re.compile("|".join(HARD_MARKERS), re.IGNORECASE)

# A request that *asks* for a number but produces none has probably failed, and is
# worth a second attempt at a higher loop count.
WANTS_NUMBER_RE = re.compile(
    r"\bnumber only\b|\bhow many\b|\bwhat is\b.*[0-9]|\bcalculate\b", re.IGNORECASE
)
HEDGES = ("i'm not sure", "i am not sure", "cannot determine", "unable to", "not enough information")


def classify(prompt: str) -> str:
    """'hard' if the prompt looks reasoning-shaped, else 'easy'."""
    return "hard" if HARD_RE.search(prompt) else "easy"


def decide(strategy: str, prompt: str, cheap: int = 1, expensive: int = 2) -> int:
    """The loop count for a first attempt. escalate always starts cheap."""
    if strategy not in STRATEGIES:
        raise ValueError(f"unknown strategy {strategy!r}")
    if strategy == "floor":
        return cheap
    if strategy == "ceiling":
        return expensive
    if strategy == "rule":
        return expensive if classify(prompt) == "hard" else cheap
    return cheap  # escalate


def needs_escalation(prompt: str, answer: str, truncated: bool) -> bool:
    """Should a cheap answer be re-asked at the expensive tier?

    Structural checks only. Deliberately not a judge model: the escalation
    decision has to be cheaper than the thing it is trying to save.
    """
    if truncated:
        return True
    text = answer.strip()
    if not text:
        return True
    low = text.lower()
    if any(h in low for h in HEDGES):
        return True
    if WANTS_NUMBER_RE.search(prompt) and not re.search(r"\d", text):
        return True
    return False
