"""Presentation rules shared by the API, local UI, and demo (no model calls)."""
from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter
from collections.abc import Iterable
from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo

SLOTS = (("dawn", "새벽", "✦", 0), ("morning", "아침", "☀", 6),
         ("afternoon", "오후", "◷", 12), ("evening", "저녁", "☾", 18))
CATEGORY_LABELS = {"politics": "정치", "international": "국제", "society": "사회",
                   "economy": "경제", "culture": "문화", "sports": "스포츠",
                   "tech_science": "IT·과학"}
CATEGORY_ORDER = tuple(CATEGORY_LABELS)


def category_menu_order(categories: Iterable[str] = ()) -> list[str]:
    """Keep navigation stable as publication counts and completion times change."""
    return [*CATEGORY_ORDER, *sorted(set(categories).difference(CATEGORY_LABELS))]


def slot_for(value: datetime, timezone_name: str = "Asia/Seoul") -> str:
    hour = aware(value).astimezone(ZoneInfo(timezone_name)).hour
    return {0: "dawn", 1: "morning", 2: "afternoon", 3: "evening"}[hour // 6]


def aware(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def clean_text(value: str) -> str:
    value = re.sub(r"[\[(（]?\s*A\d+:P\d+(?:\s*[,;·]\s*A\d+:P\d+)*\s*[\])）]?", "", value)
    return re.sub(r"\s+", " ", value).strip()


def display_title(label: str, bundle=None) -> str:
    editorial = getattr(getattr(bundle, "framing", None), "reader_briefing", None)
    if editorial:
        return clean_text(editorial.short_title)
    generated = getattr(getattr(bundle, "framing", None), "display_title", "")
    if generated.strip():
        return clean_text(generated).strip(' .…')
    # Historic cluster labels append a truncated tail after an ellipsis.
    title = re.split(r"\.{3}|…", clean_text(label))[0].strip(' .·,;:—-')
    if title.count('"') % 2:
        title += '"'
    return title or "이슈 관점 비교"


def display_keywords(words: list[str]) -> list[str]:
    return list(dict.fromkeys(word.strip() for word in words
                             if 2 <= len(word.strip()) <= 16
                             and len(word.split()) <= 2
                             and not re.search(r"[.!?…]|(?:면서|으면|합니다|있다|하는|되는|한)$", word)))[:5]


def comment_balance(counts: dict, *, excluded_count: int = 0) -> dict:
    p, c, n = (int(counts.get(key, 0)) for key in ("progressive", "conservative", "neutral"))
    mixed, unclear = (int(counts.get(key, 0)) for key in ("mixed", "unclear"))
    total = p + c + n + mixed + unclear
    if total < 20:
        key, label = "unknown", "판단 유보"
    elif mixed / total >= .5:
        key, label = "mixed", "혼합 입장 중심"
    elif unclear / total >= .5:
        key, label = "unknown", "판단 유보 다수"
    elif n / total >= .6:
        key, label = "neutral", "중립 중심"
    elif p + c < 10:
        key, label = "unknown", "판단 유보"
    elif p / (p + c) >= .65:
        key, label = "progressive", "진보 우세"
    elif c / (p + c) >= .65:
        key, label = "conservative", "보수 우세"
    else:
        key, label = "balanced", "균형"
    if excluded_count:
        key, label = "incomplete", "부분 분석" if total else "분석 불가"
    description = f"분석 댓글 기준 · 진보 {p} / 보수 {c} / 중립 {n} / 혼합 {mixed} / 판단 유보 {unclear}. 전체 여론 추정이 아닙니다."
    if excluded_count:
        description += f" 안전 중단으로 {excluded_count}개 제외 · 완료된 {total}개만 집계."
    return {"key": key, "label": label, "description": description}


def concise_sentence(value: str, budget: int = 110) -> str:
    sentences = re.split(r"(?<=[.!?다요])\s+", clean_text(value))
    return next((s for s in sentences if s and len(s) <= budget), "")


def make_list_brief(framing, comment_rows) -> str:
    """One supported fact followed by actual comment themes/stances, never article frames."""
    editorial = getattr(framing, "reader_briefing", None)
    fact = clean_text(editorial.paragraph) if editorial else ""
    fact = fact or next((concise_sentence(claim.claim) for claim in framing.neutral_claims
                 if concise_sentence(claim.claim)), "")
    fact = fact or concise_sentence(framing.comparison_summary)
    themes = Counter((r.theme.strip(), r.stance) for _, r in comment_rows
                     if r.issue_relevance >= .65 and r.orientation != "unclear"
                     and 1 < len(r.theme.strip()) <= 16)
    stance_words = {"support": "지지", "oppose": "반대", "concern": "우려",
                    "criticize": "비판", "alternative": "대안 요구"}
    reactions = [f"{theme}에 대한 {stance_words[stance]}" for (theme, stance), _
                 in themes.most_common(6) if stance in stance_words][:2]
    public = "댓글에서는 " + "와 ".join(reactions) + " 반응이 나타났다." if reactions else ""
    return " ".join(part for part in (fact, public) if part)


def edition_summary(rows: list[dict]) -> str:
    """Use actual explanatory sentences; a heading list is never a briefing."""
    leads = []
    for row in rows[:3]:
        lead = clean_text(row.get("briefing_lead") or row.get("brief") or "")
        if not lead:
            continue
        # Old snapshots have no editorial lead. Keep their first complete
        # sentence as a temporary explanation, rather than copying a title.
        if not row.get("briefing_lead"):
            lead = re.split(r"(?<=[.!?])\s+", lead)[0]
        if lead not in leads:
            leads.append(lead)
    return " ".join(leads)


def edition_fingerprint(rows: list[dict]) -> str:
    payload = [{key: row.get(key) for key in ("topic_id", "label", "brief", "briefing_lead")}
               for row in rows]
    return hashlib.sha256(json.dumps(payload, ensure_ascii=False, sort_keys=True).encode()).hexdigest()


def build_editions(rows: list[dict], day: date, timezone_name: str,
                   now: datetime | None = None) -> dict:
    now = aware(now or datetime.now(UTC))
    start = datetime.combine(day, time.min, ZoneInfo(timezone_name))
    editions = {}
    for key, label, icon, hour in SLOTS:
        lower = (start + timedelta(hours=hour)).astimezone(UTC)
        cutoff = (start + timedelta(hours=hour + 6)).astimezone(UTC)
        selected = [row for row in rows if row.get("published_at")
                    and lower <= aware(row["published_at"]) < cutoff
                    and aware(row["published_at"]) <= now]
        # Rank within the edition from frozen analysis counts, not live comment growth.
        maximum = max((math.log1p(r.get("analyzed_comment_count", r.get("comment_count", 0))) for r in selected), default=0)
        def score(row, maximum=maximum):
            signal = math.log1p(row.get("analyzed_comment_count", row.get("comment_count", 0)))
            return (.75 * row.get("base_issue_score", row.get("display_score", 0))
                    + .15 * (signal / maximum if maximum else 0)
                    + .10 * row.get("polarization_score", 0))
        ranked = sorted(selected, key=lambda row: (-score(row), row["topic_id"]))
        visible = ranked[:5]
        editions[key] = {"label": label, "icon": icon, "opens_at": lower.isoformat(),
                         "closes_at": cutoff.isoformat(),
                         "updated_at": max((aware(row["published_at"]) for row in selected),
                                           default=None),
                         "available": bool(selected),
                         "status": "scheduled" if now < lower else ("ready" if selected else "empty"),
                         "top_issues": visible,
                         "summary": edition_summary(visible),
                         "categories": {cat: sorted(
                             [r for r in selected if r["category"] == cat],
                             key=lambda r: (aware(r["published_at"]), r["topic_id"]), reverse=True)
                                        for cat in dict.fromkeys(r["category"] for r in ranked)},
                         "category_summaries": {}}
    return editions
