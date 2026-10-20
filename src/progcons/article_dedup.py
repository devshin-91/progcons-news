from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from math import ceil, nextafter
from typing import NamedTuple

from .dedup import title_tokens


class ArticleTitle(NamedTuple):
    id: int
    title: str


class RecentArticleIndex:
    """Lossless lookup for the existing title-token Jaccard duplicate rule.

    Each source owns a fresh 48-hour snapshot. Store only IDs and title tokens;
    a committed insertion joins that source's index immediately. Ties retain
    the original snapshot order, matching the previous exhaustive max().
    """

    def __init__(self, articles: Iterable[ArticleTitle] = ()) -> None:
        self._articles: list[ArticleTitle] = []
        self._tokens: list[set[str]] = []
        self._postings: dict[str, list[int]] = defaultdict(list)
        self.comparisons = 0
        self.lookups = 0
        for article in articles:
            self.append(article)

    def __len__(self) -> int:
        return len(self._articles)

    def append(self, article: ArticleTitle) -> None:
        position = len(self._articles)
        tokens = title_tokens(article.title)
        self._articles.append(ArticleTitle(article.id, article.title))
        self._tokens.append(tokens)
        for token in tokens:
            self._postings[token].append(position)

    def best_match(self, title: str, threshold: float = 0.92) -> ArticleTitle | None:
        if not 0 < threshold <= 1:
            raise ValueError("threshold must be in (0, 1]")
        self.lookups += 1
        tokens = title_tokens(title)
        if not tokens:
            return None
        # Jaccard >= t requires overlap >= ceil(t * len(probe)). Searching
        # one more token than can be absent finds every qualifying match.
        # Round the product down one ULP before ceil to conservatively retain
        # boundary matches; final acceptance uses the unchanged float score.
        required_overlap = ceil(nextafter(threshold * len(tokens), float("-inf")))
        probe_count = len(tokens) - required_overlap + 1
        probes = sorted(tokens, key=lambda token: (len(self._postings.get(token, ())), token))
        positions: set[int] = set()
        for token in probes[:probe_count]:
            positions.update(self._postings.get(token, ()))
        best_position = None
        best_score = threshold
        for position in sorted(positions):
            other = self._tokens[position]
            self.comparisons += 1
            score = len(tokens & other) / len(tokens | other)
            if score >= threshold and (best_position is None or score > best_score):
                best_position, best_score = position, score
        return self._articles[best_position] if best_position is not None else None
