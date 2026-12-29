"""Graders are the measuring instrument; test the instrument, not the model."""

from bench.grade import extract_number, grade, normalize


def test_extract_takes_the_last_number():
    # A model that reasons out loud ends with its answer.
    assert extract_number("24 is 18, plus tax 1.44, so 19.44") == 19.44


def test_extract_strips_thousands_separators():
    assert extract_number("1,250 items") == 1250


def test_extract_handles_currency_and_signs():
    assert extract_number("$-3.50") == -3.50


def test_extract_none_when_no_digits():
    assert extract_number("no answer here") is None


def test_numeric_pass_and_fail():
    item = {"id": "x", "grade": "numeric", "answer": "115"}
    assert grade(item, "115")["passed"] is True
    assert grade(item, "115.0")["passed"] is True
    assert grade(item, "116")["passed"] is False


def test_numeric_price_tolerance():
    item = {"id": "x", "grade": "numeric", "answer": "19.44"}
    assert grade(item, "The answer is $19.44.")["passed"] is True
    assert grade(item, "19.4")["passed"] is False


def test_numeric_missing_number_is_a_failure_not_a_crash():
    item = {"id": "x", "grade": "numeric", "answer": "12"}
    out = grade(item, "I cannot determine that.")
    assert out["passed"] is False
    assert "no number" in out["reason"]


def test_contains_is_case_and_punctuation_insensitive():
    item = {"id": "x", "grade": "contains", "answer": "count"}
    assert grade(item, "SELECT COUNT(*) FROM users;")["passed"] is True
    assert grade(item, "SELECT SUM(*) FROM users;")["passed"] is False


def test_equals_requires_only_the_answer():
    item = {"id": "x", "grade": "equals", "answer": "pinecone"}
    assert grade(item, "pinecone")["passed"] is True
    assert grade(item, "  Pinecone.  ")["passed"] is True
    assert grade(item, "The word is pinecone")["passed"] is False


def test_normalize_collapses_whitespace():
    assert normalize("  alpha \n beta\tgamma ") == "alpha beta gamma"


def test_eval_set_is_well_formed():
    from bench.grade import load_items
    from pathlib import Path

    items = load_items(Path(__file__).resolve().parent.parent / "bench/evals.jsonl")
    assert len(items) >= 20
    ids = [i["id"] for i in items]
    assert len(ids) == len(set(ids)), "duplicate ids"
    for item in items:
        assert item["grade"] in {"numeric", "contains", "equals"}
        assert item["tier"] in {"easy", "hard"}
        assert item["max_tokens"] > 0
