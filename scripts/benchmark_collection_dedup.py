"""Offline comparison of original exhaustive matching and the lossless index.

Uses synthetic headlines only. No database, collection, or LLM requests.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path
from time import perf_counter

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from progcons.article_dedup import ArticleTitle, RecentArticleIndex
from progcons.dedup import title_tokens


def similarity(left: str, right: str) -> float:
    a, b = title_tokens(left), title_tokens(right)
    return len(a & b) / len(a | b) if a and b else 0.0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--articles", type=int, default=5000)
    parser.add_argument("--probes", type=int, default=300)
    args = parser.parse_args()
    if args.articles < 1 or args.probes < 1:
        parser.error("articles and probes must be positive")
    rng = random.Random(61007)
    vocabulary = [f"주제{n:05d}" for n in range(5000)]

    def title() -> str:
        return " ".join(["사회", "정부", "발표", "논의", *rng.sample(vocabulary, 6)])

    articles = [ArticleTitle(n, title()) for n in range(args.articles)]
    probes = [
        f"[속보] {articles[rng.randrange(len(articles))].title}"
        if n % 4 == 0 else title()
        for n in range(args.probes)
    ]
    started = perf_counter()
    original = []
    for probe in probes:
        match = max(articles, key=lambda article, value=probe: similarity(value, article.title))
        original.append(match if similarity(probe, match.title) >= 0.92 else None)
    exhaustive_seconds = perf_counter() - started

    started = perf_counter()
    index = RecentArticleIndex(articles)
    index_seconds = perf_counter() - started
    started = perf_counter()
    indexed = [index.best_match(probe) for probe in probes]
    lookup_seconds = perf_counter() - started
    if original != indexed:
        raise AssertionError("indexed duplicate decisions differ from exhaustive decisions")
    print(json.dumps({
        "synthetic": True, "seed": 61007, "articles": len(articles), "probes": len(probes),
        "threshold": 0.92, "same_matches": True,
        "exhaustive_seconds": round(exhaustive_seconds, 6),
        "index_build_seconds": round(index_seconds, 6),
        "index_lookup_seconds": round(lookup_seconds, 6),
        "exhaustive_comparisons": len(articles) * len(probes),
        "indexed_comparisons": index.comparisons,
        "comparison_reduction_percent": round(
            (1 - index.comparisons / (len(articles) * len(probes))) * 100, 3,
        ),
        "speedup_including_index_build": round(
            exhaustive_seconds / max(index_seconds + lookup_seconds, 1e-9), 2,
        ),
        "scope": "title duplicate matching only; excludes network, DB, and schedule phases",
    }, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
