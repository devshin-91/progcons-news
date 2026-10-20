from __future__ import annotations

import re
from functools import lru_cache


def comparison_title(title: str) -> str:
    """Remove platform decorations without erasing meaningful headline text."""
    value = re.sub(r"^\s*\[[^\]]{1,20}\]\s*", "", title.strip())
    value = re.sub(r"\s*\[(?:종합|속보|전문|포토)\]\s*$", "", value)
    return value


def title_tokens(title: str) -> set[str]:
    return set(re.findall(r"[0-9A-Za-z가-힣]{2,}", comparison_title(title).lower()))


@lru_cache(maxsize=8192)
def _comparison_tokens(title: str) -> frozenset[str]:
    # Repeated ledger/publication comparisons reuse immutable token sets.
    # Bound memory and keep title_tokens()'s mutable-set API independent.
    return frozenset(title_tokens(title))


def title_similarity(left: str, right: str) -> float:
    a, b = _comparison_tokens(left), _comparison_tokens(right)
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)


def is_near_duplicate(title: str, existing_titles: list[str], threshold: float = 0.92) -> bool:
    return any(title_similarity(title, old) >= threshold for old in existing_titles)
