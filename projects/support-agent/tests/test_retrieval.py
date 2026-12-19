from app.config import load_config
from app.retrieval import build_retriever, tokenize


def test_tokenize_drops_stopwords():
    assert tokenize("Where is my order?") == ["order"]


def test_refund_query_ranks_refund_policy_first():
    retriever = build_retriever(load_config().data_dir)
    results = retriever.search("refund window money back", k=3)
    assert results
    assert results[0][0].id == "refunds-standard"


def test_warranty_query_finds_warranty_chunk():
    retriever = build_retriever(load_config().data_dir)
    ids = [chunk.id for chunk, _ in retriever.search("warranty repair defect", k=3)]
    assert "warranty-coverage" in ids


def test_empty_query_returns_nothing():
    retriever = build_retriever(load_config().data_dir)
    assert retriever.search("   ", k=3) == []
