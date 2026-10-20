from __future__ import annotations

import hashlib
import json
import math
import random
from collections import Counter, defaultdict
from dataclasses import dataclass

from sqlalchemy import desc, select
from sqlalchemy.orm import Session, sessionmaker

from .analysis_schemas import ResearchCommentStanceResult
from .config import Settings
from .db import session_scope
from .models import (
    Comment,
    CommentAnalysisRecord,
    ResearchCohortTopic,
    TopicPolarizationMetric,
)

VISIBLE_ORIENTATIONS = {"progressive", "conservative", "neutral"}


@dataclass(frozen=True, slots=True)
class MetricRow:
    article_id: int
    comment_id: int
    weight: float
    orientation: str
    theme: str
    risk: float
    article_relevance: float


def _percentile(values: list[float], probability: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * probability
    low = math.floor(position)
    high = math.ceil(position)
    if low == high:
        return ordered[low]
    fraction = position - low
    return ordered[low] * (1 - fraction) + ordered[high] * fraction


def _weighted_quantile(rows: list[MetricRow], probability: float) -> float:
    ordered = sorted(rows, key=lambda row: row.risk)
    total = sum(row.weight for row in ordered)
    if total <= 0:
        return 0.0
    threshold = probability * total
    cumulative = 0.0
    for row in ordered:
        cumulative += row.weight
        if cumulative >= threshold:
            return row.risk
    return ordered[-1].risk if ordered else 0.0


def _js_divergence(left: dict[str, float], right: dict[str, float]) -> float:
    keys = set(left) | set(right)
    left_total = sum(left.values())
    right_total = sum(right.values())
    if not keys or left_total <= 0 or right_total <= 0:
        return 0.0
    p = {key: left.get(key, 0.0) / left_total for key in keys}
    q = {key: right.get(key, 0.0) / right_total for key in keys}
    midpoint = {key: 0.5 * (p[key] + q[key]) for key in keys}

    def divergence(source: dict[str, float]) -> float:
        return sum(
            value * math.log(value / midpoint[key])
            for key, value in source.items()
            if value > 0 and midpoint[key] > 0
        )

    return min(1.0, max(0.0, 0.5 * (divergence(p) + divergence(q)) / math.log(2)))


def _scores(rows: list[MetricRow]) -> tuple[float, float, float, dict[str, float]]:
    weights: Counter[str] = Counter()
    themes: dict[str, Counter[str]] = {
        "progressive": Counter(),
        "conservative": Counter(),
    }
    for row in rows:
        weights[row.orientation] += row.weight
        if row.orientation in themes:
            themes[row.orientation][row.theme or "기타"] += row.weight

    progressive = weights["progressive"]
    conservative = weights["conservative"]
    political = progressive + conservative
    total = sum(row.weight for row in rows)
    q = political / total if total else 0.0
    balance = 4 * progressive * conservative / (political * political) if political else 0.0
    separation = _js_divergence(themes["progressive"], themes["conservative"])
    polarization = q * (0.60 * balance + 0.40 * separation)
    total_weight = sum(row.weight for row in rows)
    off_topic_political = (
        sum(
            row.weight * (1 - row.article_relevance)
            for row in rows
            if row.orientation in {"progressive", "conservative"}
        )
        / total_weight
        if total_weight
        else 0.0
    )
    # Union-like combination: either distinct political camps or political drift
    # away from the parent article can raise Division, without double counting 100%.
    division = 100 * (polarization + (1 - polarization) * off_topic_political)

    mean_risk = sum(row.weight * row.risk for row in rows) / total_weight if total_weight else 0.0
    p90_risk = _weighted_quantile(rows, 0.90)
    severity = 100 * (0.70 * mean_risk + 0.30 * p90_risk)
    combined = division * severity / 100
    return (
        division,
        severity,
        combined,
        {
            "Q": q,
            "B": balance,
            "S": separation,
            "political_polarization": polarization,
            "off_topic_political": off_topic_political,
            "off_topic_share": (
                sum(row.weight * (1 - row.article_relevance) for row in rows) / total_weight
                if total_weight
                else 0.0
            ),
            "off_topic_hostile_share": (
                sum(row.weight * (1 - row.article_relevance) * row.risk for row in rows)
                / total_weight
                if total_weight
                else 0.0
            ),
            "weighted_mean_risk": mean_risk,
            "weighted_p90_risk": p90_risk,
        },
    )


def _bootstrap(
    rows: list[MetricRow], samples: int, seed: int
) -> tuple[list[float], list[float], list[float]]:
    if samples <= 0 or not rows:
        return [], []
    by_article: dict[int, list[MetricRow]] = defaultdict(list)
    for row in rows:
        by_article[row.article_id].append(row)
    rng = random.Random(seed)
    divisions: list[float] = []
    severities: list[float] = []
    combined_scores: list[float] = []
    for _ in range(samples):
        resampled: list[MetricRow] = []
        for article_rows in by_article.values():
            resampled.extend(rng.choice(article_rows) for _ in range(len(article_rows)))
        division, severity, combined, _ = _scores(resampled)
        divisions.append(division)
        severities.append(severity)
        combined_scores.append(combined)
    return divisions, severities, combined_scores


def _risk(result: ResearchCommentStanceResult) -> float:
    hostility = result.hostility_level / 3
    insult = result.personal_insult_level / 3
    group_attack = result.group_attack_level / 3
    threat = result.threat_level / 3
    combined = 0.25 * hostility + 0.20 * insult + 0.25 * group_attack + 0.30 * threat
    return min(1.0, max(combined, 0.90 * threat))


def division_severity_ratio(metric: TopicPolarizationMetric) -> float | None:
    """Descriptive quotient; undefined when either score is missing or Severity is zero."""
    if metric.division_score is None or metric.severity_score is None or metric.severity_score <= 0:
        return None
    return round(metric.division_score / metric.severity_score, 4)


def division_severity_band(ratio: float | None) -> str | None:
    """Predeclared descriptive bands of the quotient; not validated risk thresholds."""
    if ratio is None:
        return None
    if ratio < 0.5:
        return "expression_risk_much_higher"
    if ratio < 0.8:
        return "expression_risk_higher"
    if ratio < 1.25:
        return "similar_magnitude"
    if ratio < 2:
        return "division_higher"
    return "division_much_higher"


def division_severity_interpretation(ratio: float | None) -> str | None:
    band = division_severity_band(ratio)
    return {
        "expression_risk_much_higher": "Division이 Severity의 절반 미만",
        "expression_risk_higher": "Division이 Severity의 50~80%",
        "similar_magnitude": "두 원점수의 수치 크기가 비슷함",
        "division_higher": "Division이 Severity의 1.25~2배",
        "division_much_higher": "Division이 Severity의 2배 이상",
    }.get(band)


def _latest_comment_results(
    session: Session,
    settings: Settings,
    topic_id: int,
    *,
    comment_ids: set[int] | None = None,
    context_hash: str | None = None,
) -> list[tuple[Comment, CommentAnalysisRecord, ResearchCommentStanceResult]]:
    query = (
        select(Comment, CommentAnalysisRecord)
        .join(CommentAnalysisRecord, CommentAnalysisRecord.comment_id == Comment.id)
        .where(
            CommentAnalysisRecord.topic_id == topic_id,
            CommentAnalysisRecord.model == settings.research_judge_model,
            CommentAnalysisRecord.prompt_version == settings.research_judge_prompt_version,
        )
        .order_by(CommentAnalysisRecord.comment_id, desc(CommentAnalysisRecord.created_at))
    )
    if comment_ids is not None:
        if not comment_ids:
            return []
        query = query.where(CommentAnalysisRecord.comment_id.in_(comment_ids))
    records = list(session.execute(query))
    latest: dict[int, tuple[Comment, CommentAnalysisRecord, ResearchCommentStanceResult]] = {}
    for comment, record in records:
        if comment.id in latest:
            continue
        payload = json.loads(record.result_json)
        record_context_hash = payload.pop("_research_context_hash", None)
        if context_hash is not None and record_context_hash != context_hash:
            continue
        latest[comment.id] = (
            comment,
            record,
            ResearchCommentStanceResult.model_validate(payload),
        )
    return list(latest.values())


def compute_topic_metric(
    factory: sessionmaker[Session],
    settings: Settings,
    topic_id: int,
    *,
    comment_ids: set[int] | None = None,
    context_hash: str | None = None,
) -> TopicPolarizationMetric:
    from .prompt_review import cache_prompt_version

    if (
        settings.research_metric_version != "division-severity-v4"
        or settings.research_judge_prompt_version != cache_prompt_version("research-comment-judgement-v2")
    ):
        raise ValueError(
            "v4 연구 계산에는 RESEARCH_METRIC_VERSION=division-severity-v4와 연구 judge v2가 필요합니다."
        )
    with session_scope(factory) as session:
        analyzed = _latest_comment_results(
            session,
            settings,
            topic_id,
            comment_ids=comment_ids,
            context_hash=context_hash,
        )
    if comment_ids is not None:
        found_ids = {
            comment.id
            for comment, record, _ in analyzed
            if record.content_hash == comment.content_hash
        }
        if found_ids != comment_ids:
            raise ValueError(
                f"topic_id={topic_id}의 현재 연구 표본 판정이 "
                f"{len(found_ids)}/{len(comment_ids)}개입니다. "
                "입력이나 맥락이 변경됐다면 analyze-research로 누락 판정을 완료하세요."
            )

    input_hash = hashlib.sha256(
        "|".join(
            f"{record.id}:{comment.content_hash}:{hashlib.sha256(record.result_json.encode()).hexdigest()}"
            for comment, record, _ in sorted(analyzed, key=lambda row: row[0].id)
        ).encode()
    ).hexdigest()

    eligible = [
        (comment, result)
        for comment, _, result in analyzed
        if result.confidence >= settings.research_confidence_threshold
    ]
    max_engagement = max(
        (math.log1p(comment.like_count + 0.5 * comment.reply_count) for comment, _ in eligible),
        default=0.0,
    )
    rows = [
        MetricRow(
            article_id=comment.article_id,
            comment_id=comment.id,
            weight=result.confidence
            * (
                1
                + (
                    math.log1p(comment.like_count + 0.5 * comment.reply_count) / max_engagement
                    if max_engagement
                    else 0
                )
            ),
            orientation=result.orientation,
            theme=result.theme.strip() or "기타",
            risk=_risk(result),
            article_relevance=result.article_relevance,
        )
        for comment, result in eligible
    ]
    counts = Counter(row.orientation for row in rows)
    division, severity, combined, components = _scores(rows)
    enough_total = len(rows) >= settings.research_min_relevant_comments
    enough_sides = (
        counts["progressive"] >= settings.research_min_orientation_comments
        and counts["conservative"] >= settings.research_min_orientation_comments
    )
    if not enough_total:
        status = "insufficient_sample"
    elif not enough_sides:
        status = "one_sided"
    else:
        status = "scored"

    divisions, severities, combined_scores = _bootstrap(
        rows,
        settings.research_bootstrap_samples if enough_total else 0,
        int(input_hash[:16], 16),
    )
    payload = {
        **components,
        "raw_division_estimate": division,
        "raw_severity_estimate": severity,
        "raw_combined_severity_estimate": combined,
        "combined_severity_score": round(combined, 4) if enough_total else None,
        "combined_severity_ci": (
            [
                round(_percentile(combined_scores, 0.025) or 0.0, 4),
                round(_percentile(combined_scores, 0.975) or 0.0, 4),
            ]
            if enough_total
            else [None, None]
        ),
        "n_article_relevant": sum(
            row.article_relevance >= settings.comment_relevance_threshold for row in rows
        ),
        "n_unjudged": len(analyzed) - len(rows),
        "relevance_threshold": settings.comment_relevance_threshold,
        "confidence_threshold": settings.research_confidence_threshold,
        "minimum_relevant_comments": settings.research_min_relevant_comments,
        "minimum_orientation_comments": settings.research_min_orientation_comments,
        "bootstrap_samples": len(severities),
        "model": settings.research_judge_model,
        "prompt_version": settings.research_judge_prompt_version,
        "sampling_version": settings.research_sampling_version,
        "context_hash": context_hash,
    }

    with session_scope(factory) as session:
        metric = session.scalar(
            select(TopicPolarizationMetric).where(
                TopicPolarizationMetric.topic_id == topic_id,
                TopicPolarizationMetric.input_hash == input_hash,
                TopicPolarizationMetric.metric_version == settings.research_metric_version,
            )
        ) or TopicPolarizationMetric(
            topic_id=topic_id,
            input_hash=input_hash,
            metric_version=settings.research_metric_version,
            status=status,
            n_total=len(analyzed),
            n_relevant=len(rows),
            n_progressive=counts["progressive"],
            n_conservative=counts["conservative"],
            n_neutral=counts["neutral"],
            components_json="{}",
        )
        metric.status = status
        metric.n_total = len(analyzed)
        metric.n_relevant = len(rows)
        metric.n_progressive = counts["progressive"]
        metric.n_conservative = counts["conservative"]
        metric.n_neutral = counts["neutral"]
        metric.division_score = round(division, 4) if enough_total else None
        metric.division_ci_low = (
            round(_percentile(divisions, 0.025) or 0.0, 4) if enough_total else None
        )
        metric.division_ci_high = (
            round(_percentile(divisions, 0.975) or 0.0, 4) if enough_total else None
        )
        metric.severity_score = round(severity, 4) if enough_total else None
        metric.severity_ci_low = (
            round(_percentile(severities, 0.025) or 0.0, 4) if enough_total else None
        )
        metric.severity_ci_high = (
            round(_percentile(severities, 0.975) or 0.0, 4) if enough_total else None
        )
        metric.components_json = json.dumps(payload, ensure_ascii=False, sort_keys=True)
        session.add(metric)
        cohort = session.scalar(
            select(ResearchCohortTopic).where(ResearchCohortTopic.topic_id == topic_id)
        )
        if cohort is not None:
            cohort.status = status
            cohort.reason = (
                None
                if status == "scored"
                else (
                    f"유효 댓글 {len(rows)}개로 최소 {settings.research_min_relevant_comments}개 미달"
                    if status == "insufficient_sample"
                    else (
                        f"방향별 유효 댓글: 진보 {counts['progressive']}개, "
                        f"보수 {counts['conservative']}개; 각 방향 최소 "
                        f"{settings.research_min_orientation_comments}개 미달"
                    )
                )
            )
            cohort.analyzed_comment_count = len(analyzed)
        session.flush()
        session.expunge(metric)
        return metric
