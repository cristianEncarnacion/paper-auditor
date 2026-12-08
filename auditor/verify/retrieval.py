"""
Lightweight BM25 retrieval over evidence spans (no external services, no embeddings cost).

Numbers are kept as tokens on purpose: a claim that says "0.581" should retrieve the table
cell or the results sentence that contains 0.581.

@author Cristian Encarnacion
"""
from __future__ import annotations

import math
import re
from collections import Counter

from auditor.models import EvidenceStore, Span, SpanKind

BM25_K1 = 1.5
BM25_B = 0.75
TOKEN_PATTERN = re.compile(r"[^\W_]+(?:\.[0-9]+)?")   # words and numbers in any script
STOPWORDS = frozenset({
    "a", "an", "the", "of", "in", "on", "and", "or", "to", "for", "with", "by", "from", "as", "at", "is", "are",
    "was", "were", "be", "been", "this", "that", "these", "those", "we", "our", "it", "its", "than", "which",
    "who", "whom", "has", "have", "had", "not", "no", "into", "between", "among", "per", "vs",
})
EXCLUDED_KINDS = frozenset({SpanKind.PAGE_IMAGE})


def tokenize(text: str) -> list[str]:
    return [t for t in TOKEN_PATTERN.findall(text.lower()) if t not in STOPWORDS]


class SpanIndex:
    def __init__(self, store: EvidenceStore):
        self.spans: list[Span] = [s for s in store.spans if s.kind not in EXCLUDED_KINDS]
        self.docs = [Counter(tokenize(f"{s.label or ''} {s.section or ''} {s.text}"))
                     for s in self.spans]
        self.lengths = [sum(d.values()) for d in self.docs]
        self.avg_len = (sum(self.lengths) / len(self.lengths)) if self.lengths else 1.0
        df: Counter = Counter()
        for doc in self.docs:
            df.update(doc.keys())
        n = len(self.docs)
        self.idf = {t: math.log(1 + (n - f + 0.5) / (f + 0.5)) for t, f in df.items()}

    def search(self, query: str, k: int, exclude_ids: frozenset[str] = frozenset()) -> list[Span]:
        q = tokenize(query)
        scored: list[tuple[float, int]] = []
        for i, doc in enumerate(self.docs):
            if self.spans[i].id in exclude_ids:
                continue
            score = 0.0
            for term in q:
                tf = doc.get(term, 0)
                if not tf:
                    continue
                norm = tf + BM25_K1 * (1 - BM25_B + BM25_B * self.lengths[i] / self.avg_len)
                score += self.idf.get(term, 0.0) * tf * (BM25_K1 + 1) / norm
            if score > 0:
                scored.append((score, i))
        scored.sort(reverse=True)
        return [self.spans[i] for _, i in scored[:k]]
