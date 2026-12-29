"""The routing policy is the thing the capstone argues about; pin its behaviour."""

import pytest

from app.policy import classify, decide, needs_escalation


@pytest.mark.parametrize(
    "prompt",
    [
        "What is 47 + 68?",
        "How many widgets does one worker make per day?",
        "A shirt costs $24, discounted 25%, what is the final price?",
        "Write a single SQL aggregate for the users table.",
        "Is binary search O(n) or O(log n)?",
        "Calculate the average of 4, 9 and 17.",
    ],
)
def test_reasoning_shaped_prompts_are_hard(prompt):
    assert classify(prompt) == "hard"


@pytest.mark.parametrize(
    "prompt",
    [
        "Reply with exactly: pinecone",
        "hello",
        "What is the capital of France?",
    ],
)
def test_chit_chat_is_easy(prompt):
    assert classify(prompt) == "easy"


def test_always_strategies_ignore_the_prompt():
    assert decide("floor", "What is 47 + 68?") == 1
    assert decide("ceiling", "Reply with exactly: pinecone") == 2


def test_rule_follows_the_classifier():
    assert decide("rule", "How many widgets per day?") == 2
    assert decide("rule", "Reply with exactly: pinecone") == 1


def test_escalate_starts_cheap():
    assert decide("escalate", "How many widgets per day?") == 1


def test_escalate_on_truncation():
    assert needs_escalation("What is 2+2?", "12", truncated=True) is True


def test_escalate_on_empty_answer():
    assert needs_escalation("hello", "   ", truncated=False) is True


def test_escalate_on_hedging():
    assert needs_escalation("hello", "I'm not sure about that", truncated=False) is True


def test_escalate_when_a_number_was_asked_for_and_missing():
    assert needs_escalation("Answer with the number only.", "twelve", truncated=False) is True
    assert needs_escalation("Answer with the number only.", "12", truncated=False) is False


def test_no_escalation_for_a_clean_chit_chat_answer():
    assert needs_escalation("Reply with exactly: pinecone", "pinecone", truncated=False) is False


def test_unknown_strategy_is_an_error():
    with pytest.raises(ValueError):
        decide("vibes", "hello")
