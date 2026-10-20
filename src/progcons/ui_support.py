from __future__ import annotations

import re
from copy import deepcopy
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from html import escape
from typing import Any
from zoneinfo import ZoneInfo

import httpx
from sqlalchemy.engine import make_url
from sqlalchemy.exc import ProgrammingError

ORIENTATION_LABELS = {
    "progressive": "진보",
    "conservative": "보수",
    "neutral": "중립·사실",
    "mixed": "혼합",
    "unclear": "판단 유보",
}


ORIENTATION_COLORS = {
    "progressive": "#2563eb",
    "conservative": "#dc2626",
    "neutral": "#64748b",
    "mixed": "#7c3aed",
    "unclear": "#94a3b8",
}


def missing_database_table(error: ProgrammingError) -> bool:
    """Recognize PostgreSQL's undefined-table error without parsing SQL or credentials."""
    return getattr(error.orig, "sqlstate", None) == "42P01"


def format_local_datetime(value: Any, timezone_name: str = "Asia/Seoul") -> str:
    """Format API strings or DB datetimes in the feed's local timezone."""
    if value in (None, ""):
        return ""
    parsed = value
    if isinstance(value, str):
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            return value
    if not isinstance(parsed, datetime):
        return str(value)
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(ZoneInfo(timezone_name)).strftime("%Y.%m.%d %H:%M")


_EVIDENCE_ID_PATTERN = r"A\d+:P\d+"
_EVIDENCE_GROUP_RE = re.compile(
    rf"[\[(（]\s*(?P<ids>{_EVIDENCE_ID_PATTERN}"
    rf"(?:\s*[,;·]\s*{_EVIDENCE_ID_PATTERN})*)\s*[\])）]"
)
_EVIDENCE_ID_RE = re.compile(_EVIDENCE_ID_PATTERN)


def _markdown_label(value: str) -> str:
    return value.replace("\\", "\\\\").replace("[", "\\[").replace("]", "\\]")


def citation_link_markdown(citation: dict) -> str:
    """Render a user-facing article link without exposing an internal evidence ID."""
    publisher = _markdown_label(str(citation.get("publisher") or "출처"))
    title = _markdown_label(str(citation.get("title") or "기사"))
    url = str(citation.get("url") or "").strip()
    label = f"{publisher} · {title}"
    return f"[{label}]({url})" if url else label


def source_links_markdown(evidence_ids: list[str], citations: dict[str, dict]) -> str:
    """Map evidence IDs to compact publisher links, deduplicated by article URL."""
    links: list[str] = []
    seen: set[tuple[str, str]] = set()
    for evidence_id in evidence_ids:
        citation = citations.get(evidence_id)
        if citation is None:
            continue
        publisher = _markdown_label(str(citation.get("publisher") or "출처"))
        url = str(citation.get("url") or "").strip()
        key = (publisher, url)
        if key in seen:
            continue
        seen.add(key)
        links.append(f"[{publisher}]({url})" if url else publisher)
    return " · ".join(links)


def replace_evidence_ids_with_source_links(text: str, citations: dict[str, dict]) -> str:
    """Replace model-written evidence references with publisher hyperlinks.

    The model has emitted both square-bracket and parenthesized references in
    production, so this renderer deliberately accepts either form.  A final
    single-ID pass prevents an internal identifier from leaking even when the
    surrounding punctuation is malformed.
    """

    def replace_group(match: re.Match[str]) -> str:
        links = source_links_markdown(_EVIDENCE_ID_RE.findall(match.group("ids")), citations)
        return f" ({links})" if links else ""

    rendered = _EVIDENCE_GROUP_RE.sub(replace_group, text)

    def replace_single(match: re.Match[str]) -> str:
        links = source_links_markdown([match.group(0)], citations)
        return links

    return _EVIDENCE_ID_RE.sub(replace_single, rendered)


def statement_with_source_links_markdown(
    text: str,
    evidence_ids: list[str],
    citations: dict[str, dict],
) -> str:
    """Render a statement with compact source links exactly where evidence belongs.

    If GPT already placed evidence IDs inside the sentence, those positions are
    replaced in-place.  Structured ``evidence_ids`` that were not written into
    the sentence are appended once, so every claim follows the same UI rule and
    no separate source row is needed.
    """
    inline_ids = list(dict.fromkeys(_EVIDENCE_ID_RE.findall(text)))
    rendered = replace_evidence_ids_with_source_links(text, citations).strip()
    remaining_ids = [item for item in evidence_ids if item not in inline_ids]
    links = source_links_markdown(remaining_ids, citations)
    if links:
        rendered = f"{rendered} ({links})"
    return rendered


class ApiError(RuntimeError):
    def __init__(self, message: str, status_code: int | None = None):
        super().__init__(message)
        self.status_code = status_code


@dataclass(slots=True)
class ApiClient:
    base_url: str
    timeout_seconds: float = 120.0
    _http: httpx.Client | None = field(default=None, init=False, repr=False)

    def client(self) -> httpx.Client:
        if self._http is None:
            self._http = httpx.Client(timeout=self.timeout_seconds)
        return self._http

    def _url(self, path: str) -> str:
        return f"{self.base_url.rstrip('/')}/{path.lstrip('/')}"

    def get(self, path: str, *, allow_404: bool = False) -> Any:
        from .read_trace import request_headers

        try:
            headers = request_headers()
            response = self.client().get(self._url(path), **({"headers": headers} if headers else {}))
        except httpx.HTTPError as exc:
            raise ApiError(f"API에 연결할 수 없습니다: {exc}") from exc
        if allow_404 and response.status_code == 404:
            return None
        if response.is_error:
            detail = response.text
            try:
                detail = response.json().get("detail", detail)
            except ValueError:
                pass
            raise ApiError(str(detail), response.status_code)
        return response.json()

    def post(self, path: str) -> Any:
        try:
            response = self.client().post(self._url(path))
        except httpx.HTTPError as exc:
            raise ApiError(f"API에 연결할 수 없습니다: {exc}") from exc
        if response.is_error:
            detail = response.text
            try:
                detail = response.json().get("detail", detail)
            except ValueError:
                pass
            raise ApiError(str(detail), response.status_code)
        return response.json()


class LocalBackend:
    """Streamlit backend that uses the DB/services without loading FastAPI."""

    def __init__(self):
        from .config import Settings, ensure_explicit_database
        from .read_trace import read_stage
        from .reader_factory import ReaderSessionFactory
        from .rights import require_live_data

        with read_stage("local_settings"):
            self.settings = Settings()
            require_live_data(self.settings)
            ensure_explicit_database(self.settings)
        self.factory = ReaderSessionFactory(self.settings.database_url)
        if not self.settings.progcons_local_backend_lazy:
            self.factory.resolve()
            # Keep the control's first-request dependencies equivalent to 0.16.55.
            with read_stage("loader_import"):
                from . import presentation_service  # noqa: F401

    @property
    def database_url(self) -> str:
        return make_url(self.settings.database_url).render_as_string(hide_password=True)

    def home(self, top_limit: int = 5, category_limit: int = 6, ready_only: bool = True,
             briefing_date: date | None = None) -> dict:
        from .read_trace import read_stage

        with read_stage("cache_import"):
            from .feed_cache import load_home_cached

        return load_home_cached(
            self.factory,
            self.settings,
            top_limit,
            category_limit,
            ready_only=ready_only,
            briefing_date=briefing_date,
        )

    def topic(self, topic_id: int) -> dict:
        from .feed_cache import load_topic_cached

        return load_topic_cached(self.factory, self.settings, topic_id)

    def opinion(self, topic_id: int) -> dict | None:
        from .feed_cache import load_opinion_cached

        return load_opinion_cached(self.factory, self.settings, topic_id)

    def page(self, topic_id: int) -> dict:
        from .feed_cache import load_page_cached

        return load_page_cached(self.factory, self.settings, topic_id)

    def article_framings(self, topic_id: int) -> list[dict]:
        from .feed_cache import load_framings_cached

        return load_framings_cached(self.factory, self.settings, topic_id)

    def analyze_opinion(self, topic_id: int, force: bool = False) -> dict:
        from .gpt_client import OpenAIResponsesGPT
        from .opinion_service import OpinionAnalysisWorkflow

        if not self.settings.openai_api_key:
            raise ApiError(".env에 OPENAI_API_KEY가 설정되지 않았습니다.")
        workflow = OpinionAnalysisWorkflow(
            self.settings,
            self.factory,
            OpenAIResponsesGPT(self.settings.openai_api_key, settings=self.settings),
        )
        return workflow.analyze_topic(topic_id, force=force).model_dump(mode="json")


def select_keyword_cloud_rows(impacts: list[dict], orientation: str, limit: int) -> list[dict]:
    """Keep a small, consistent view without reducing the saved graph data."""
    rows = [row for row in impacts if row.get("orientation") == orientation]
    return sorted(
        rows,
        key=lambda row: (
            -float(row.get("impact_score", 0) or 0),
            -int(row.get("frequency", 0) or 0),
            str(row.get("keyword", "")),
        ),
    )[:limit]


def keyword_cloud_html(
    rows: list[dict], orientation: str, impact_range: tuple[float, float] | None = None
) -> str:
    """Render a cloud with readable size differences and unchanged impact scores."""
    if impact_range is None:
        scores = [float(row.get("impact_score", 0) or 0) for row in rows]
        impact_range = (min(scores, default=0), max(scores, default=0))
    minimum, maximum = impact_range
    # A floor keeps nearly equal scores from filling the entire font range.
    scale = max(0.04, maximum - minimum)
    words = []
    for row in rows:
        impact = max(0.0, min(1.0, float(row.get("impact_score", 0) or 0)))
        relative_impact = max(0.0, min(1.0, (impact - minimum) / scale))
        tooltip = (
            f"댓글 {int(row.get('frequency', 0) or 0):,}개 · 임팩트 {impact:.2f} · "
            f"관련도 {float(row.get('relevance_score', 0) or 0):.2f} · "
            f"진영 고유성 {float(row.get('distinctiveness_score', 0) or 0):.2f}"
        )
        words.append(
            f'<span class="keyword-cloud-word" tabindex="0" title="{escape(tooltip, quote=True)}" '
            f'style="font-size:{1.05 + 1.20 * relative_impact:.2f}rem">'
            f'{escape(str(row.get("keyword", "")))}</span>'
        )
    label = escape(ORIENTATION_LABELS[orientation])
    content = "".join(words) or '<span class="keyword-cloud-empty">표시할 키워드가 없습니다.</span>'
    return (
        f'<div class="keyword-cloud-card keyword-cloud-{orientation}" aria-label="{label} 키워드">'
        f'<div class="keyword-cloud-heading">{label} · 상위 {len(rows)}개</div>'
        f'<div class="keyword-cloud-words">{content}</div></div>'
    )


def keyword_graph_figure(impacts: list[dict], relations: list[dict], orientation: str = "all"):
    import networkx as nx
    import plotly.graph_objects as go

    impact_map = {
        (row.get("orientation"), row.get("keyword")): row
        for row in impacts
        if orientation == "all" or row.get("orientation") == orientation
    }
    graph = nx.Graph()
    for (group, keyword), row in impact_map.items():
        graph.add_node(
            (group, keyword),
            orientation=group,
            keyword=keyword,
            impact=row.get("impact_score", 0),
        )
    for relation in relations:
        group = relation.get("orientation")
        if orientation != "all" and group != orientation:
            continue
        left, right = relation.get("source"), relation.get("target")
        if (group, left) in impact_map and (group, right) in impact_map:
            graph.add_edge((group, left), (group, right), weight=relation.get("weight", 0))
    if not graph.nodes:
        return go.Figure()

    positions = nx.spring_layout(graph, seed=42, weight="weight", k=1.1)
    edge_x: list[float | None] = []
    edge_y: list[float | None] = []
    for left, right in graph.edges:
        x0, y0 = positions[left]
        x1, y1 = positions[right]
        edge_x.extend([x0, x1, None])
        edge_y.extend([y0, y1, None])
    figure = go.Figure(
        go.Scatter(
            x=edge_x,
            y=edge_y,
            mode="lines",
            line={"width": 1, "color": "#94a3b8"},
            hoverinfo="skip",
            showlegend=False,
        )
    )
    for group in ("progressive", "conservative", "neutral"):
        nodes = [node for node in graph.nodes if graph.nodes[node]["orientation"] == group]
        if not nodes:
            continue
        figure.add_trace(
            go.Scatter(
                x=[positions[node][0] for node in nodes],
                y=[positions[node][1] for node in nodes],
                text=[graph.nodes[node]["keyword"] for node in nodes],
                mode="markers+text",
                textposition="top center",
                name=ORIENTATION_LABELS[group],
                marker={
                    "size": [18 + 42 * graph.nodes[node]["impact"] for node in nodes],
                    "color": ORIENTATION_COLORS[group],
                    "opacity": 0.78,
                    "line": {"width": 0},
                },
                hovertemplate="<b>%{text}</b><extra></extra>",
            )
        )
    figure.update_layout(
        height=540,
        margin={"l": 5, "r": 5, "t": 25, "b": 5},
        xaxis={"visible": False},
        yaxis={"visible": False},
        legend={"orientation": "h", "y": 1.08},
        showlegend=True,
    )
    return figure


def demo_payload() -> tuple[dict, dict[int, dict], dict[int, dict], dict[int, list[dict]]]:
    demo_published_at = "2026-09-20T09:20:00+09:00"
    topics = [
        (9001, "society", "가상 해오름시, 광역버스 시범안 발표", 14, 6, 2841, 0.91),
        (9002, "economy", "가상도시, 주거 공급 시나리오 발표", 31, 11, 8192, 0.87),
        (9003, "tech_science", "가상 연구기관, 데이터 관리 초안 공개", 18, 8, 1327, 0.79),
        (9004, "politics", "가상 시의회, 공공시설 예산안 논의", 22, 9, 4630, 0.74),
        (9005, "society", "가상 교육청, 교육과정 시범안 공개", 12, 5, 982, 0.66),
    ]
    example_briefs = {
        9001: "가상 해오름시가 광역버스 시범 노선을 발표했습니다. 접근성 개선 기대와 운영비 검증 필요성이 함께 제기됐습니다.",
        9002: "가상도시의 주거 공급 계획을 두고 공급 속도와 생활 인프라의 균형이 논의되고 있습니다.",
        9003: "가상 연구기관의 데이터 관리 초안에서 활용 확대와 개인정보 보호의 기준이 쟁점입니다.",
        9004: "가상 시의회가 공공시설 예산을 심의하며 이용 편의와 재정 부담을 함께 검토하고 있습니다.",
        9005: "가상 교육청의 교육과정 시범안을 놓고 선택권과 현장 준비 정도가 논의되고 있습니다.",
    }
    feed = [
        {
            "topic_id": topic_id,
            "category": category,
            "label": label,
            "brief": example_briefs[topic_id],
            "related_sources": [],
            "keywords": label.split()[:3],
            "article_count": article_count,
            "publisher_count": publisher_count,
            "comment_count": comment_count,
            "base_issue_score": score,
            "polarization_score": round(score * 0.72, 2),
            "display_score": score,
            "comment_orientation_counts": {
                "progressive": int(comment_count * 0.41),
                "conservative": int(comment_count * 0.47),
                "neutral": int(comment_count * 0.12),
            },
            "snapshot_at": "2026-09-20T09:00:00+09:00",
            "published_at": demo_published_at,
        }
        for topic_id, category, label, article_count, publisher_count, comment_count, score in topics
    ]
    categories: dict[str, list[dict]] = {}
    for row in feed:
        categories.setdefault(row["category"], []).append(row)
    home = {
        "feed_date": "2026-09-20",
        "timezone": "Asia/Seoul",
        "updated_at": demo_published_at,
        "top_issues": feed[:5],
        "categories": categories,
    }

    detail = {
        9001: {
            "topic_id": 9001,
            "category": "society",
            "label": "가상 해오름시, 광역버스 시범안 발표",
            "keywords": ["해오름시", "광역버스", "운행", "예산"],
            "issue_score": 0.91,
            "snapshot_at": "2026-09-20T09:00:00+09:00",
            "published_at": demo_published_at,
            "articles": [
                {
                    "article_id": 101,
                    "publisher": "가상매체 A",
                    "title": "가상 해오름시, 광역버스 노선 확대 검토",
                    "url": "",
                    "published_at": "2026-09-20T08:10:00+09:00",
                    "comment_count": 822,
                },
                {
                    "article_id": 102,
                    "publisher": "가상매체 B",
                    "title": "가상 해오름시, 운영비 검증 계획 공개",
                    "url": "",
                    "published_at": "2026-09-20T08:30:00+09:00",
                    "comment_count": 1170,
                },
                {
                    "article_id": 103,
                    "publisher": "가상매체 C",
                    "title": "가상 해오름시, 시범운행 성과 지표 논의",
                    "url": "",
                    "published_at": "2026-09-20T08:45:00+09:00",
                    "comment_count": 849,
                },
            ],
        }
    }
    citations = [
        {
            "evidence_id": "A101:P003",
            "article_id": 101,
            "publisher": "가상매체 A",
            "title": "가상 해오름시, 광역버스 노선 확대 검토",
            "url": "",
        },
        {
            "evidence_id": "A102:P004",
            "article_id": 102,
            "publisher": "가상매체 B",
            "title": "가상 해오름시, 운영비 검증 계획 공개",
            "url": "",
        },
        {
            "evidence_id": "A103:P002",
            "article_id": 103,
            "publisher": "가상매체 C",
            "title": "가상 해오름시, 시범운행 성과 지표 논의",
            "url": "",
        },
    ]
    progressive = [
        {
            "claim": "대중교통 접근성을 높이기 위해 노선을 확대해야 한다",
            "explanation": "이동 편의와 공공 서비스 접근성을 우선한다.",
            "article_ids": [101],
            "evidence_ids": ["A101:P003"],
        },
        {
            "claim": "운행 계획과 이용 지표를 공개해야 한다",
            "explanation": "주민 참여와 정책 투명성을 강조한다.",
            "article_ids": [101, 103],
            "evidence_ids": ["A101:P003", "A103:P002"],
        },
    ]
    conservative = [
        {
            "claim": "운영비 검증 전에는 노선 확대를 결정하기 어렵다",
            "explanation": "예산 부담과 정책 검증을 우선한다.",
            "article_ids": [102],
            "evidence_ids": ["A102:P004"],
        },
        {
            "claim": "운영비 상한과 단계적 검증을 먼저 적용해야 한다",
            "explanation": "재정 지속 가능성과 제도 변경의 속도를 고려한다.",
            "article_ids": [102, 103],
            "evidence_ids": ["A102:P004", "A103:P002"],
        },
    ]
    impacts = [
        ("노선 확대", "progressive", 0.94, 388),
        ("교통 접근성", "progressive", 0.86, 291),
        ("통행 편의", "progressive", 0.78, 204),
        ("시범운행", "progressive", 0.67, 121),
        ("예산 검증", "conservative", 0.92, 351),
        ("운영비", "conservative", 0.84, 268),
        ("단계 시행", "conservative", 0.75, 176),
        ("성과 확인", "conservative", 0.70, 147),
        ("사실 확인", "neutral", 0.62, 98),
        ("지표 공개", "neutral", 0.57, 81),
    ]
    keyword_impacts = [
        {
            "keyword": word,
            "orientation": group,
            "impact_score": score,
            "frequency": freq,
            "engagement_score": min(1, score * 0.91),
            "relevance_score": min(1, score + 0.04),
            "distinctiveness_score": min(1, score * 0.88),
            "confidence_score": 0.86,
            "comment_ids": [index + 500, index + 700],
        }
        for index, (word, group, score, freq) in enumerate(impacts)
    ]
    relations = [
        {
            "source": "노선 확대",
            "target": "교통 접근성",
            "orientation": "progressive",
            "relation": "co_occurs",
            "weight": 0.93,
            "comment_ids": [501, 701],
        },
        {
            "source": "교통 접근성",
            "target": "통행 편의",
            "orientation": "progressive",
            "relation": "co_occurs",
            "weight": 0.81,
            "comment_ids": [502],
        },
        {
            "source": "시범운행",
            "target": "노선 확대",
            "orientation": "progressive",
            "relation": "co_occurs",
            "weight": 0.64,
            "comment_ids": [503],
        },
        {
            "source": "예산 검증",
            "target": "운영비",
            "orientation": "conservative",
            "relation": "co_occurs",
            "weight": 0.90,
            "comment_ids": [505, 705],
        },
        {
            "source": "운영비",
            "target": "단계 시행",
            "orientation": "conservative",
            "relation": "co_occurs",
            "weight": 0.77,
            "comment_ids": [506],
        },
        {
            "source": "성과 확인",
            "target": "예산 검증",
            "orientation": "conservative",
            "relation": "co_occurs",
            "weight": 0.69,
            "comment_ids": [507],
        },
    ]
    opinion = {
        9001: {
            "status": "success",
            "model": "gpt-demo",
            "topic_id": 9001,
            "framing": {
                "issue_axes": [
                    {
                        "name": "교통 접근성 대 재정 건전성",
                        "progressive_position": "공공서비스의 접근성 개선",
                        "conservative_position": "예산과 운영 성과 확인 후 확대",
                        "neutral_position": "시범운행 비용과 이용 현황 확인",
                        "evidence_ids": ["A101:P003", "A102:P004"],
                    }
                ],
                "progressive_claims": progressive,
                "conservative_claims": conservative,
                "neutral_claims": [
                    {
                        "claim": "시범운행 비용 검증 결과는 아직 나오지 않았다",
                        "explanation": "가상 데이터에서 확인되지 않은 항목을 구분한다.",
                        "article_ids": [102],
                        "evidence_ids": ["A102:P004"],
                    }
                ],
                "comparison_summary": "접근성 확대를 우선하는 시각과 비용 검증을 우선하는 시각을 비교한다.",
                "limitations": ["모든 기사와 댓글은 화면 예시를 위해 만든 가상 데이터다."],
            },
            "article_framing_ids": [301, 302, 303],
            "orientation_counts": {"progressive": 1, "conservative": 1, "neutral": 1},
            "comment_orientation_counts": {
                "progressive": 1165,
                "conservative": 1336,
                "neutral": 340,
            },
            "comment_analysis_count": 2841,
            "keyword_impacts": keyword_impacts,
            "keyword_relations": relations,
            "citations": citations,
            "warnings": [],
        }
    }
    framings = {
        9001: [
            {
                "article_id": 101,
                "publisher": "가상매체 A",
                "title": "가상 해오름시, 광역버스 노선 확대 검토",
                "url": "",
                "analysis": {
                    "orientation": "progressive",
                    "confidence": 0.81,
                    "stance_target": "노선 확대",
                    "summary": {
                        "statement": "노선 확대와 이동 편의를 강조한다.",
                        "evidence_ids": ["P003"],
                    },
                    "claims": progressive[:1],
                    "framing_dimensions": [
                        {"dimension": "접근성 대 비용", "position": "접근성", "evidence_ids": ["P003"]}
                    ],
                    "limitations": [],
                },
            },
            {
                "article_id": 102,
                "publisher": "가상매체 B",
                "title": "가상 해오름시, 운영비 검증 계획 공개",
                "url": "",
                "analysis": {
                    "orientation": "conservative",
                    "confidence": 0.84,
                    "stance_target": "운영비 검증",
                    "summary": {
                        "statement": "비용 검증과 재정 부담을 강조한다.",
                        "evidence_ids": ["P004"],
                    },
                    "claims": conservative[:1],
                    "framing_dimensions": [
                        {
                            "dimension": "접근성 대 비용",
                            "position": "비용 검증",
                            "evidence_ids": ["P004"],
                        }
                    ],
                    "limitations": [],
                },
            },
            {
                "article_id": 103,
                "publisher": "가상매체 C",
                "title": "가상 해오름시, 시범운행 성과 지표 논의",
                "url": "",
                "analysis": {
                    "orientation": "neutral",
                    "confidence": 0.88,
                    "stance_target": "성과 지표 확인",
                    "summary": {
                        "statement": "시범운행의 미확인 지표를 구분한다.",
                        "evidence_ids": ["P002"],
                    },
                    "claims": [],
                    "framing_dimensions": [
                        {"dimension": "사실 확인", "position": "중립", "evidence_ids": ["P002"]}
                    ],
                    "limitations": [],
                },
            },
        ]
    }
    scenarios = {
        9002: (
            "주거 접근성 대 사업비 검증", "공공주택 접근성을 높이는 공급 계획을 우선해야 한다",
            "사업비와 공급 효과를 확인한 뒤 단계적으로 추진해야 한다",
            "공급 규모와 재원 조달 방식은 초안 단계다",
            "주거 접근", "공공 공급", "사업비 검증", "단계 추진",
        ),
        9003: (
            "연구 접근성 대 개인정보 보호", "연구 데이터에 대한 공공 접근성을 높여야 한다",
            "개인정보 보호 기준과 운영 비용을 먼저 검증해야 한다",
            "데이터 관리 기준은 초안으로 공개됐다",
            "데이터 접근", "공개 연구", "보호 기준", "운영 비용",
        ),
        9004: (
            "시설 접근성 대 재정 건전성", "주민의 공공시설 접근성을 우선해 계획을 검토해야 한다",
            "예산 부담과 이용 효과를 먼저 확인해야 한다",
            "공공시설 예산안은 아직 논의 중이다",
            "시설 접근", "주민 이용", "예산 검토", "이용 효과",
        ),
        9005: (
            "교육 기회 대 운영 부담", "시범 교육과정의 학습 기회를 넓혀야 한다",
            "교사와 학교의 운영 부담을 확인한 뒤 확대해야 한다",
            "교육과정 시범안이 공개됐다",
            "교육 기회", "학습 접근", "운영 부담", "단계 확대",
        ),
    }
    for topic_id, category, label, _, _, comment_count, score in topics[1:]:
        axis, for_claim, against_claim, fact, access, benefit, cost, caution = scenarios[topic_id]
        article_ids = [topic_id * 10 + index for index in range(1, 4)]
        evidence_ids = [f"A{article_id}:P001" for article_id in article_ids]
        titles = [f"{label} — 주요 내용", f"{label} — 검토할 비용", f"{label} — 확인할 지표"]
        articles = [
            {
                "article_id": article_id,
                "publisher": f"가상매체 {index}",
                "title": title,
                "url": "",
                "published_at": "2026-09-20T08:30:00+09:00",
                "comment_count": comment_count // 3 + (index == 1) * (comment_count % 3),
            }
            for index, (article_id, title) in enumerate(zip(article_ids, titles), start=1)
        ]
        detail[topic_id] = {
            "topic_id": topic_id,
            "category": category,
            "label": label,
            "keywords": [access, benefit, cost],
            "issue_score": score,
            "snapshot_at": "2026-09-20T09:00:00+09:00",
            "published_at": demo_published_at,
            "articles": articles,
        }
        for_claim_row = {
            "claim": for_claim, "explanation": f"{access}과 공공적 편익을 우선한다.",
            "article_ids": [article_ids[0]], "evidence_ids": [evidence_ids[0]],
        }
        against_claim_row = {
            "claim": against_claim, "explanation": f"{cost}과 단계적 시행을 우선한다.",
            "article_ids": [article_ids[1]], "evidence_ids": [evidence_ids[1]],
        }
        topic_opinion = deepcopy(opinion[9001])
        topic_opinion["topic_id"] = topic_id
        topic_opinion["article_framing_ids"] = []
        topic_opinion["comment_analysis_count"] = comment_count
        topic_opinion["comment_orientation_counts"] = {
            "progressive": int(comment_count * 0.41),
            "conservative": int(comment_count * 0.47),
            "neutral": comment_count - int(comment_count * 0.41) - int(comment_count * 0.47),
        }
        topic_opinion["citations"] = [
            {
                "evidence_id": evidence_id, "article_id": article["article_id"],
                "publisher": article["publisher"], "title": article["title"], "url": "",
            }
            for evidence_id, article in zip(evidence_ids, articles)
        ]
        topic_opinion["framing"] = {
            "issue_axes": [{
                "name": axis, "progressive_position": access,
                "conservative_position": cost, "neutral_position": caution,
                "evidence_ids": evidence_ids[:2],
            }],
            "progressive_claims": [for_claim_row],
            "conservative_claims": [against_claim_row],
            "neutral_claims": [{
                "claim": fact, "explanation": "가상 시나리오에서 확인된 사실이다.",
                "article_ids": [article_ids[2]], "evidence_ids": [evidence_ids[2]],
            }],
            "comparison_summary": f"{access} 확대와 {cost} 확인을 우선하는 시각을 비교한다.",
            "limitations": ["모든 기사와 댓글은 화면 예시를 위해 만든 가상 데이터다."],
        }
        demo_words = [access, benefit, "공공 편익", "접근 개선", cost, caution, "단계 시행", "성과 확인", "사실 확인", "지표 공개"]
        for item, word in zip(topic_opinion["keyword_impacts"], demo_words):
            item["keyword"] = word
        topic_opinion["keyword_relations"] = []
        opinion[topic_id] = topic_opinion
        framings[topic_id] = [
            {
                "article_id": article["article_id"],
                "publisher": article["publisher"],
                "title": article["title"], "url": "",
                "analysis": {
                    "orientation": orientation, "confidence": 0.8,
                    "stance_target": target,
                    "summary": {"statement": statement, "evidence_ids": ["P001"]},
                    "claims": claims, "framing_dimensions": [], "limitations": [],
                },
            }
            for article, orientation, target, statement, claims in zip(
                articles,
                ["progressive", "conservative", "neutral"],
                [access, cost, caution], [for_claim, against_claim, fact],
                [[for_claim_row], [against_claim_row], []],
            )
        ]
    return home, detail, opinion, framings
