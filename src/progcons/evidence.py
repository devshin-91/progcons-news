from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any, TypeVar

from .analysis_schemas import (
    ArticleAnalysisOutput,
    ArticleFramingOutput,
    TopicAnalysisOutput,
    TopicFramingOutput,
)
from .models import Article

_QUALIFIED_EVIDENCE_RE = re.compile(r"A\d+:P\d+")
_QUALIFIED_EVIDENCE_FULL_RE = re.compile(r"A(\d+):(P\d+)")

_OutputT = TypeVar("_OutputT")


@dataclass(frozen=True, slots=True)
class EvidenceParagraph:
    evidence_id: str
    text: str


def _is_single_edit(left: str, right: str) -> bool:
    """Return True only when two strings differ by one insert/delete/substitution."""
    if left == right or abs(len(left) - len(right)) > 1:
        return False
    if len(left) == len(right):
        return sum(a != b for a, b in zip(left, right, strict=True)) == 1
    shorter, longer = (left, right) if len(left) < len(right) else (right, left)
    short_index = long_index = differences = 0
    while short_index < len(shorter) and long_index < len(longer):
        if shorter[short_index] == longer[long_index]:
            short_index += 1
            long_index += 1
            continue
        differences += 1
        long_index += 1
        if differences > 1:
            return False
    return True


def repair_uniquely_mistyped_qualified_evidence(
    output: _OutputT,
    valid_ids: set[str],
) -> tuple[_OutputT, dict[str, str]]:
    """Repair an article-ID typo only when one valid evidence ID is possible.

    Paragraphs must all exist in the same destination article and the numeric
    article ID must be one edit away. Known article IDs, ambiguous candidates
    and missing paragraphs remain untouched for the evidence validator.
    """
    if not hasattr(output, "model_dump") or not hasattr(type(output), "model_validate"):
        raise TypeError("output must be a Pydantic model")

    payload = output.model_dump(mode="json")

    def collect(value: Any) -> set[str]:
        if isinstance(value, str):
            return set(_QUALIFIED_EVIDENCE_RE.findall(value))
        if isinstance(value, list):
            return {item for child in value for item in collect(child)}
        if isinstance(value, dict):
            return {item for child in value.values() for item in collect(child)}
        return set()

    valid_parts: list[tuple[str, str, str]] = []
    for valid_id in valid_ids:
        match = _QUALIFIED_EVIDENCE_FULL_RE.fullmatch(valid_id)
        if match:
            valid_parts.append((valid_id, match.group(1), match.group(2)))

    # Treat all references to one article as a group. Per-paragraph matching
    # could otherwise assign P001 and P002 to two different real articles.
    groups: dict[str, set[str]] = {}
    for invalid_id in sorted(collect(payload) - valid_ids):
        match = _QUALIFIED_EVIDENCE_FULL_RE.fullmatch(invalid_id)
        if not match:
            continue
        invalid_article_id, paragraph_id = match.groups()
        groups.setdefault(invalid_article_id, set()).add(paragraph_id)

    known_articles = {article_id for _, article_id, _ in valid_parts}
    replacements: dict[str, str] = {}
    for invalid_article_id, paragraph_ids in sorted(groups.items()):
        # A known article with a nonexistent paragraph is not an article typo.
        if invalid_article_id in known_articles:
            continue
        candidates = [article_id for article_id in sorted(known_articles)
                      if _is_single_edit(invalid_article_id, article_id)
                      and all(f"A{article_id}:{p}" in valid_ids for p in paragraph_ids)]
        if len(candidates) == 1:
            for paragraph_id in sorted(paragraph_ids):
                replacements[f"A{invalid_article_id}:{paragraph_id}"] = (
                    f"A{candidates[0]}:{paragraph_id}"
                )

    if not replacements:
        return output, {}

    proposed_article_ids: dict[int, set[int]] = {}
    for invalid_id, valid_id in replacements.items():
        invalid_match = _QUALIFIED_EVIDENCE_FULL_RE.fullmatch(invalid_id)
        valid_match = _QUALIFIED_EVIDENCE_FULL_RE.fullmatch(valid_id)
        if invalid_match and valid_match:
            proposed_article_ids.setdefault(int(invalid_match.group(1)), set()).add(
                int(valid_match.group(1))
            )
    article_id_replacements = {
        old_id: next(iter(new_ids))
        for old_id, new_ids in proposed_article_ids.items()
        if len(new_ids) == 1
    }

    def replace(value: Any) -> Any:
        if isinstance(value, str):
            return _QUALIFIED_EVIDENCE_RE.sub(
                lambda match: replacements.get(match.group(0), match.group(0)),
                value,
            )
        if isinstance(value, list):
            return [replace(item) for item in value]
        if isinstance(value, dict):
            converted = {key: replace(item) for key, item in value.items()}
            if isinstance(converted.get("article_id"), int):
                converted["article_id"] = article_id_replacements.get(
                    converted["article_id"], converted["article_id"]
                )
            if isinstance(converted.get("article_ids"), list):
                converted["article_ids"] = [
                    article_id_replacements.get(item, item)
                    if isinstance(item, int)
                    else item
                    for item in converted["article_ids"]
                ]
            return converted
        return value

    return type(output).model_validate(replace(payload)), replacements


def _sentences(text: str) -> list[str]:
    text = re.sub(r"\s+", " ", text).strip()
    return [part.strip() for part in re.split(r"(?<=[.!?。])\s+", text) if part.strip()]


def paragraphize(
    article: Article, max_chars: int = 18_000, target_chars: int = 700
) -> list[EvidenceParagraph]:
    source = article.body.strip() or article.summary.strip() or article.title.strip()
    source = source[:max_chars]
    raw_parts = [part.strip() for part in re.split(r"\n{2,}|\r?\n", source) if part.strip()]
    sentences = [sentence for part in raw_parts for sentence in _sentences(part)] or [source]
    paragraphs: list[str] = []
    current: list[str] = []
    current_size = 0
    for sentence in sentences:
        if current and current_size + len(sentence) > target_chars:
            paragraphs.append(" ".join(current))
            current, current_size = [], 0
        current.append(sentence)
        current_size += len(sentence) + 1
    if current:
        paragraphs.append(" ".join(current))
    return [EvidenceParagraph(f"P{index:03d}", text) for index, text in enumerate(paragraphs, 1)]


def render_article_input(article: Article, evidence: list[EvidenceParagraph]) -> str:
    lines = [
        f"article_id: {article.id}",
        f"publisher: {article.publisher}",
        f"title: {article.title}",
        f"published_at: {article.published_at.isoformat()}",
        "evidence:",
    ]
    lines.extend(f"[{item.evidence_id}] {item.text}" for item in evidence)
    return "\n".join(lines)


def article_evidence_ids(output: ArticleAnalysisOutput) -> set[str]:
    ids: set[str] = set(output.one_line.evidence_ids)
    for item in [*output.key_facts, *output.why_it_matters, *output.claims, *output.numbers]:
        ids.update(item.evidence_ids)
    for item in output.uncertainties:
        ids.update(item.evidence_ids)
    return ids


def topic_evidence_ids(output: TopicAnalysisOutput) -> set[str]:
    ids: set[str] = set(output.brief.evidence_ids)
    for item in [
        *output.key_takeaways,
        *output.agreed_facts,
        *output.disputed_points,
        *output.timeline,
    ]:
        ids.update(item.evidence_ids)
    for item in output.open_questions:
        ids.update(item.evidence_ids)
    for item in output.source_differences:
        ids.update(item.evidence_ids)
    return ids


def topic_reference_errors(
    output: TopicAnalysisOutput, valid_ids: set[str],
) -> tuple[set[str], set[int]]:
    """Validate both evidence membership and each source's article linkage."""
    invalid = topic_evidence_ids(output) - valid_ids
    article_ids = {int(match.group(1)) for value in valid_ids
                   if (match := _QUALIFIED_EVIDENCE_FULL_RE.fullmatch(value))}
    invalid_articles = set()
    for source in output.source_differences:
        if source.article_id not in article_ids or any(
            not value.startswith(f"A{source.article_id}:") for value in source.evidence_ids
        ):
            invalid_articles.add(source.article_id)
    return invalid, invalid_articles


def qualify(article_id: int, evidence_id: str) -> str:
    return f"A{article_id}:{evidence_id}"


def inline_evidence_ids(value: str) -> set[str]:
    """Extract qualified evidence IDs a model placed inside presentation text."""
    return set(_QUALIFIED_EVIDENCE_RE.findall(value))


def framing_evidence_ids(output: ArticleFramingOutput) -> set[str]:
    ids = set(output.summary.evidence_ids)
    for item in [*output.claims, *output.framing_dimensions]:
        ids.update(item.evidence_ids)
    return ids


def topic_framing_evidence_ids(output: TopicFramingOutput) -> set[str]:
    ids: set[str] = set()
    if output.reader_briefing:
        ids.update(output.reader_briefing.evidence_ids)
    for item in output.issue_axes:
        ids.update(item.evidence_ids)
    for item in [*output.progressive_claims, *output.conservative_claims, *output.neutral_claims, *output.unmapped_claims]:
        ids.update(item.evidence_ids)
    return ids
