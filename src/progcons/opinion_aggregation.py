from __future__ import annotations

import itertools
import math
from collections import defaultdict

from .analysis_schemas import CommentStanceResult, KeywordImpact, KeywordRelation
from .models import Comment
from .normalizer import clean_text

VISIBLE_ORIENTATIONS = ("progressive", "conservative", "neutral")
STOP_KEYWORDS = {
    "기사",
    "기자",
    "뉴스",
    "사람",
    "생각",
    "정도",
    "관련",
    "문제",
    "이것",
    "저것",
    "ㅋㅋ",
    "ㅎㅎ",
    "대한",
    "통해",
    "정말",
    "그냥",
}


def _keyword(value: str) -> str:
    return clean_text(value).strip(".,!?·:;()[]{}\"'").lower()[:60]


def _keyword_body(value: str) -> str:
    return clean_text(value).lower()


def _balanced_limit(
    items: list[KeywordImpact] | list[KeywordRelation], limit: int
) -> list[KeywordImpact] | list[KeywordRelation]:
    """Keep the highest ranked items from each available viewpoint before filling the cap."""
    groups = {
        orientation: [item for item in items if item.orientation == orientation]
        for orientation in VISIBLE_ORIENTATIONS
    }
    selected = []
    for index in range(max((len(group) for group in groups.values()), default=0)):
        for orientation in VISIBLE_ORIENTATIONS:
            if index < len(groups[orientation]):
                selected.append(groups[orientation][index])
                if len(selected) == limit:
                    return selected
    return selected


def aggregate_comment_keywords(
    rows: list[tuple[Comment, CommentStanceResult]],
    relevance_threshold: float = 0.65,
    *, require_source_match: bool = True,
) -> tuple[list[KeywordImpact], list[KeywordRelation]]:
    usable = [
        (comment, result)
        for comment, result in rows
        if result.orientation in VISIBLE_ORIENTATIONS
        and result.issue_relevance >= relevance_threshold
    ]
    if not usable:
        return [], []

    max_comment_engagement = (
        max(
            (math.log1p(comment.like_count + 0.5 * comment.reply_count) for comment, _ in usable),
            default=1.0,
        )
        or 1.0
    )
    buckets: dict[tuple[str, str], dict[str, object]] = {}
    total_by_keyword: dict[str, int] = defaultdict(int)
    max_frequency: dict[str, int] = defaultdict(int)

    normalized_rows: list[tuple[Comment, CommentStanceResult, list[str]]] = []
    for comment, result in usable:
        keywords = sorted(
            {
                word
                for raw in result.keywords
                if len(word := _keyword(raw)) >= 2 and word not in STOP_KEYWORDS
                and (not require_source_match or word in _keyword_body(comment.body))
            }
        )
        normalized_rows.append((comment, result, keywords))
        for word in keywords:
            key = (result.orientation, word)
            bucket = buckets.setdefault(
                key,
                {"comments": [], "engagement": [], "relevance": [], "confidence": []},
            )
            bucket["comments"].append(comment.id)
            bucket["engagement"].append(
                math.log1p(comment.like_count + 0.5 * comment.reply_count) / max_comment_engagement
            )
            bucket["relevance"].append(result.issue_relevance)
            bucket["confidence"].append(result.confidence)
            total_by_keyword[word] += 1

    for (orientation, _), bucket in buckets.items():
        max_frequency[orientation] = max(max_frequency[orientation], len(bucket["comments"]))

    impacts: list[KeywordImpact] = []
    for (orientation, word), bucket in buckets.items():
        comment_ids = list(dict.fromkeys(bucket["comments"]))
        frequency = len(comment_ids)
        frequency_score = frequency / max(1, max_frequency[orientation])
        engagement_score = sum(bucket["engagement"]) / frequency
        relevance_score = sum(bucket["relevance"]) / frequency
        confidence_score = sum(bucket["confidence"]) / frequency
        distinctiveness_score = frequency / max(1, total_by_keyword[word])
        impact = (
            0.30 * frequency_score
            + 0.25 * engagement_score
            + 0.20 * relevance_score
            + 0.15 * distinctiveness_score
            + 0.10 * confidence_score
        )
        impacts.append(
            KeywordImpact(
                keyword=word,
                orientation=orientation,
                impact_score=round(min(1.0, impact), 4),
                frequency=frequency,
                engagement_score=round(engagement_score, 4),
                relevance_score=round(relevance_score, 4),
                distinctiveness_score=round(distinctiveness_score, 4),
                confidence_score=round(confidence_score, 4),
                comment_ids=comment_ids[:20],
            )
        )
    impacts.sort(key=lambda item: (-item.impact_score, item.keyword))
    impacts = _balanced_limit(impacts, 90)
    selected_keywords = {(item.orientation, item.keyword) for item in impacts}

    relation_buckets: dict[tuple[str, str, str], list[int]] = defaultdict(list)
    for comment, result, words in normalized_rows:
        for left, right in itertools.combinations(words[:8], 2):
            relation_buckets[(result.orientation, left, right)].append(comment.id)
    max_relation: dict[str, int] = defaultdict(int)
    for (orientation, _, _), comment_ids in relation_buckets.items():
        max_relation[orientation] = max(max_relation[orientation], len(set(comment_ids)))
    relations = [
        KeywordRelation(
            source=left,
            target=right,
            orientation=orientation,
            weight=round(len(set(comment_ids)) / max(1, max_relation[orientation]), 4),
            comment_ids=list(dict.fromkeys(comment_ids))[:20],
        )
        for (orientation, left, right), comment_ids in relation_buckets.items()
    ]
    relations = [
        item for item in relations
        if (item.orientation, item.source) in selected_keywords
        and (item.orientation, item.target) in selected_keywords
    ]
    relations.sort(key=lambda item: (-item.weight, item.source, item.target))
    return impacts, _balanced_limit(relations, 120)
