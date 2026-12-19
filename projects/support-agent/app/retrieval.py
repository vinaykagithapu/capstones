"""Deterministic keyword retrieval over a small policy corpus.

This is BM25 in about eighty lines. It is deliberately small: the point of the
capstone is the system around retrieval, not a vector database. Swap this module
for an embedding index later and the rest of the agent keeps working.
"""

from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass
from pathlib import Path

TOKEN_RE = re.compile(r"[a-z0-9]+")

STOPWORDS = frozenset(
    """
    a an and are as at be been but by can could did do does for from had has have
    how i if in into is it its me my of on or our should so than that the their
    them then there these they this to was we were what when where which who why
    will with would you your
    """.split()
)


def tokenize(text: str) -> list[str]:
    return [t for t in TOKEN_RE.findall(text.lower()) if t not in STOPWORDS]


@dataclass(frozen=True)
class Chunk:
    id: str
    title: str
    text: str
    tags: tuple[str, ...] = ()

    @property
    def citation(self) -> str:
        return f"[{self.id}]"


def load_chunks(path: Path) -> list[Chunk]:
    chunks: list[Chunk] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        raw = json.loads(line)
        chunks.append(
            Chunk(
                id=raw["id"],
                title=raw["title"],
                text=raw["text"],
                tags=tuple(raw.get("tags", ())),
            )
        )
    return chunks


class Retriever:
    """BM25 (k1=1.2, b=0.75) over policy chunks."""

    K1 = 1.2
    B = 0.75

    def __init__(self, chunks: list[Chunk]) -> None:
        if not chunks:
            raise ValueError("retriever needs at least one chunk")
        self.chunks = chunks
        self._tokens = [tokenize(f"{c.title} {c.text} {' '.join(c.tags)}") for c in chunks]
        self._lengths = [len(t) for t in self._tokens]
        self._avg_len = sum(self._lengths) / len(self._lengths)
        self._df: dict[str, int] = {}
        for tokens in self._tokens:
            for token in set(tokens):
                self._df[token] = self._df.get(token, 0) + 1

    def _idf(self, token: str) -> float:
        n = len(self.chunks)
        df = self._df.get(token, 0)
        return math.log(1 + (n - df + 0.5) / (df + 0.5))

    def search(self, query: str, k: int = 3) -> list[tuple[Chunk, float]]:
        terms = tokenize(query)
        if not terms:
            return []
        scored: list[tuple[Chunk, float]] = []
        for chunk, tokens, length in zip(self.chunks, self._tokens, self._lengths):
            counts: dict[str, int] = {}
            for token in tokens:
                counts[token] = counts.get(token, 0) + 1
            score = 0.0
            for term in terms:
                tf = counts.get(term, 0)
                if tf == 0:
                    continue
                denom = tf + self.K1 * (1 - self.B + self.B * length / self._avg_len)
                score += self._idf(term) * (tf * (self.K1 + 1)) / denom
            if score > 0:
                scored.append((chunk, round(score, 4)))
        scored.sort(key=lambda pair: (-pair[1], pair[0].id))
        return scored[:k]


def build_retriever(data_dir: Path) -> Retriever:
    return Retriever(load_chunks(data_dir / "policies.jsonl"))
