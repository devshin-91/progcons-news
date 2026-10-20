from __future__ import annotations

import logging
import time
from datetime import date, datetime, timedelta
from html import escape
from zoneinfo import ZoneInfo

_script_began = time.perf_counter()
_prefix_claimed = False

from project_bootstrap import activate_local_src

activate_local_src()

import plotly.graph_objects as go
import streamlit as st
from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.exc import ProgrammingError, SQLAlchemyError

from progcons.briefing import (
    SLOTS,
    aware,
    build_editions,
    category_menu_order,
    comment_balance,
    display_keywords,
    edition_summary,
)
from progcons.config import PROJECT_ENV_FILE
from progcons.read_trace import observe_factory, read_stage, trace_read
from progcons.screen_trace import screen_component, screen_part, trace_screen
from progcons.ui_navigation import apply_navigation, navigation_href
from progcons.ui_support import (
    ORIENTATION_LABELS,
    ApiClient,
    ApiError,
    LocalBackend,
    demo_payload,
    format_local_datetime,
    keyword_cloud_html,
    keyword_graph_figure,
    missing_database_table,
    select_keyword_cloud_rows,
    statement_with_source_links_markdown,
)
from progcons.ui_theme import PALETTES, apply_plot_theme, resolve_theme, theme_css


class UiConnectionSettings(BaseSettings):
    model_config = SettingsConfigDict(env_file=PROJECT_ENV_FILE, extra="ignore")

    progcons_api_url: str = ""
    progcons_ui_force_api: bool | None = None
    progcons_ui_demo_mode: bool = False
    rights_profile: str = "portfolio"
    rights_dataset_confirmed: bool = False
    home_auto_refresh_seconds: int = Field(default=60, ge=15, le=3_600)
    progcons_read_trace_file: str = ""
    progcons_read_trace_run: str = ""
    progcons_screen_trace_file: str = ""
    progcons_ui_session_navigation: bool = False
    progcons_local_backend_lazy: bool = True


def show_missing_database_table() -> None:
    st.error("서비스 데이터를 준비하는 중입니다. 잠시 후 다시 접속해 주세요.")

st.set_page_config(page_title="Prog & Cons News", page_icon="⚖️", layout="wide")
st.session_state.ui_theme = resolve_theme(st.query_params.get("theme", st.session_state.get("ui_theme", "light")))
st.markdown(
    """
    <style>
    .block-container {max-width: 1120px; padding-top: 5.5rem; padding-bottom: 5rem;}
    .brief-text {line-height:1.65; font-size:1rem; opacity:.88; margin:.1rem 0 .3rem;
                 max-width:960px;}
    [data-testid="stMetricValue"] {font-size: 1.45rem;}
    .issue-kicker {font-size:.78rem; color:#64748b; letter-spacing:.08em; text-transform:uppercase;}
    .perspective-head {padding:1rem 1.1rem; border-radius:.7rem; margin-bottom:.8rem;}
    .perspective-head strong {display:block; font-size:1.2rem; margin-bottom:.35rem;}
    .perspective-progressive {background:rgba(37,99,235,.14); border:1px solid #2563eb; color:#2563eb;}
    .perspective-conservative {background:rgba(220,38,38,.14); border:1px solid #dc2626; color:#dc2626;}
    .orientation-progressive {border-left:5px solid #2563eb; padding:.35rem 0 .35rem 1rem;}
    .orientation-conservative {border-left:5px solid #dc2626; padding:.35rem 0 .35rem 1rem;}
    .orientation-neutral {border-left:5px solid #64748b; padding:.35rem 0 .35rem 1rem;}
    .claim-basis {color:#94a3b8; font-size:.9rem; margin-top:.45rem;}
    .fact-card {background:rgba(100,116,139,.12); border-left:5px solid #64748b;
                padding:.75rem 1rem; border-radius:.35rem; margin:.55rem 0;}
    .keyword-cloud-card {border:1px solid rgba(148,163,184,.28); border-radius:.7rem;
                         padding:1rem; margin:.3rem 0 1rem; background:rgba(148,163,184,.05);}
    .keyword-cloud-heading {font-size:.9rem; font-weight:700; margin-bottom:.7rem;}
    .keyword-cloud-words {display:flex; flex-wrap:wrap; justify-content:center;
                          align-items:center; align-content:center; gap:.55rem .7rem; min-height:190px;}
    .keyword-cloud-neutral .keyword-cloud-words {min-height:100px;}
    .keyword-cloud-word {display:inline-block; line-height:1.2; padding:.22rem .35rem;
                         border-radius:.25rem; max-width:100%; overflow-wrap:anywhere;
                         text-align:center; font-weight:650; cursor:help;}
    .keyword-cloud-word:hover, .keyword-cloud-word:focus {outline:1px solid currentColor;}
    .keyword-cloud-progressive .keyword-cloud-word, .keyword-cloud-progressive .keyword-cloud-heading {color:#60a5fa;}
    .keyword-cloud-conservative .keyword-cloud-word, .keyword-cloud-conservative .keyword-cloud-heading {color:#f87171;}
    .keyword-cloud-neutral .keyword-cloud-word, .keyword-cloud-neutral .keyword-cloud-heading {color:#cbd5e1;}
    .keyword-cloud-empty {color:#94a3b8;}
    header[data-testid="stHeader"] {display:none;}
    .app-nav {position:fixed; top:0; left:0; right:0; z-index:999;
              background:#f8fafc; color:#0f172a; border-bottom:1px solid #475569;}
    .app-nav-inner {max-width:1060px; margin:auto; display:flex; align-items:center;
                    gap:2rem; padding:1rem 1.25rem;}
    .app-brand {font-size:1.15rem; font-weight:800; white-space:nowrap;}
    .app-nav a {text-decoration:none; color:inherit;}
    .app-menu {display:flex; gap:1.2rem; overflow-x:auto; white-space:nowrap; padding:.5rem 0;}
    .app-menu a {font-size:.9rem; opacity:.72;}
    .app-menu a.active {color:#60a5fa; opacity:1; font-weight:750;}
    .briefing-banner {border:1px solid #475569; border-radius:.7rem; padding:1rem 1.2rem;
                      background:rgba(100,116,139,.08); margin:1rem 0;}
    .briefing-banner strong {font-size:1.05rem; margin-right:1rem;}
    .briefing-banner span {font-size:.82rem; color:#94a3b8;}
    .briefing-toc {font-size:.88rem; line-height:1.8; margin-top:.6rem;}
    .briefing-toc a {color:inherit; text-decoration:none;}
    .briefing-toc a:hover {text-decoration:underline;}
    .issue-heading {display:flex; gap:.7rem; align-items:baseline; flex-wrap:wrap; margin:.1rem 0;}
    .issue-heading h3 {font-size:1.08rem; line-height:1.5; margin:0; font-weight:720;}
    .issue-rank {opacity:.65; margin-right:.35em;}
    .issue-actions {display:inline-flex; gap:.45rem; align-items:center; white-space:nowrap;}
    .comment-badge {font-size:.72rem; padding:.16rem .45rem; border-radius:.3rem;
                    border:1px solid #64748b; color:#cbd5e1;}
    .badge-progressive {color:#60a5fa; border-color:#2563eb;}
    .badge-conservative {color:#f87171; border-color:#dc2626;}
    .badge-balanced {color:#a78bfa; border-color:#8b5cf6;}
    .perspective-link {font-size:.76rem; color:#60a5fa!important; text-decoration:none;}
    .topic-tag {display:inline-block; border:1px solid #475569; border-radius:.3rem;
                padding:.18rem .45rem; margin:.15rem .3rem .5rem 0; font-size:.8rem;}
    [data-testid="stVerticalBlock"] {gap:.55rem;}
    [data-testid="stMarkdown"] hr {margin:.4rem 0;}
    h1 {font-size:2rem!important;}
    [data-testid="stDateInput"] {max-width:155px;}
    .time-slots {display:flex; gap:.55rem; flex-wrap:nowrap; padding:.15rem 0;}
    .time-slot {border:1px solid #94a3b8; border-radius:.45rem; padding:.4rem .7rem;
                font-size:.85rem; color:inherit!important; white-space:nowrap; text-decoration:none!important;}
    .time-slot.active {background:#2563eb; border-color:#2563eb; color:white!important;}
    .time-slot.disabled {opacity:.35; cursor:default; pointer-events:none;}
    @media (max-width:700px) {
      .app-nav-inner {flex-direction:column; align-items:stretch; gap:.1rem; padding:.5rem 1rem;}
      .block-container {padding-top:6.5rem;}
      .brief-text {font-size:.94rem;}
    }
    </style>
    """,
    unsafe_allow_html=True,
)


@st.cache_resource
def open_api_client(base_url: str) -> ApiClient:
    return ApiClient(base_url)


def api_get(base_url: str, path: str, allow_404: bool = False):
    return open_api_client(base_url).get(path, allow_404=allow_404)


def category_name(value: str) -> str:
    return {
        "politics": "정치",
        "economy": "경제",
        "society": "사회",
        "international": "국제",
        "tech_science": "IT·과학",
        "culture": "문화",
        "sports": "스포츠",
    }.get(value, value)


def open_topic(topic_id: int) -> None:
    st.session_state.selected_topic_id = topic_id
    st.query_params["topic"] = str(topic_id)


def close_topic() -> None:
    st.session_state.pop("selected_topic_id", None)
    st.query_params.pop("topic", None)


def select_briefing_date() -> None:
    # Persist the widget selection before the fragment's midnight/default-date check.
    selected = st.session_state["briefing_date"]
    st.query_params["date"] = selected.isoformat()
    st.query_params.pop("slot", None)
    st.session_state.pop("slot", None)


@screen_component("chart_build")
def distribution_chart(counts: dict[str, int], title: str):
    labels = [key for key in ORIENTATION_LABELS if counts.get(key, 0)]
    figure = go.Figure(
        go.Bar(
            x=[ORIENTATION_LABELS[key] for key in labels],
            y=[counts[key] for key in labels],
            marker_color=[PALETTES[st.session_state.ui_theme].get(key, PALETTES[st.session_state.ui_theme]["neutral"]) for key in labels],
            text=[f"{counts[key]:,}" for key in labels],
            textposition="auto",
        )
    )
    figure.update_layout(
        title=title,
        height=330,
        margin={"l": 10, "r": 10, "t": 50, "b": 10},
    )
    return figure


def page_href(**changes) -> str:
    return navigation_href(st.session_state, **changes)


def session_navigate(**changes):
    apply_navigation(st.session_state, st.query_params, **changes)


@screen_component("navigation")
def render_navigation(home: dict) -> None:
    menu = st.session_state.get("menu", "top")
    order = category_menu_order(home.get("menu_order") or ())
    links = []
    for key, label in [("top", "주요 이슈")] + [(k, category_name(k)) for k in order]:
        links.append(f'<a class="{"active" if key == menu else ""}" '
                     f'href="{escape(page_href(menu=key), quote=True)}" target="_self">{escape(label)}</a>')
    theme = st.session_state.ui_theme
    toggle_href = page_href(theme="dark" if theme == "light" else "light")
    if st.query_params.get("topic"):
        toggle_href = page_href(theme="dark" if theme == "light" else "light", topic=st.query_params["topic"])
    toggle_label = "다크 모드로 전환" if theme == "light" else "라이트 모드로 전환"
    icon = "☀" if theme == "light" else "☾"
    if ui_settings.progcons_ui_session_navigation:
        st.markdown('''<style>
          .st-key-session_navigation {position:fixed;top:0;left:0;right:0;z-index:999;
            background:#f8fafc;color:#0f172a;border-bottom:1px solid #475569;padding:.6rem 1rem;}
          .st-key-session_navigation [data-testid="stHorizontalBlock"] {flex-wrap:nowrap;overflow-x:auto;}
          .st-key-session_navigation [data-testid="stColumn"] {min-width:65px;}
          .st-key-session_navigation button {white-space:nowrap;font-size:.9rem;}
          .st-key-session_navigation a {text-decoration:none;color:inherit;}
        </style>''', unsafe_allow_html=True)
        with st.container(key="session_navigation"):
            columns = st.columns([2.5, 1.4, *([1] * len(order)), .6])
            with columns[0]:
                st.markdown('<span style="display:none" data-progcons-navigation="session"></span>'
                            f'<a class="app-brand" href="?menu=top&amp;theme={theme}" '
                            'target="_self">⚖️ Prog &amp; Cons News</a>', unsafe_allow_html=True)
            for column, (key, label) in zip(columns[1:-1], [("top", "주요 이슈")] +
                                            [(k, category_name(k)) for k in order]):
                with column:
                    st.markdown(f'<span style="display:none" data-progcons-menu-target="{key}" '
                                f'data-href="{escape(page_href(menu=key), quote=True)}" '
                                f'data-label="{escape(label, quote=True)}"></span>', unsafe_allow_html=True)
                    st.button(label, key=f"nav_menu_{key}", on_click=session_navigate,
                              kwargs={"menu": key}, type="primary" if key == menu else "secondary")
            with columns[-1]:
                st.markdown(f'<a href="{escape(toggle_href, quote=True)}" target="_self" '
                            f'title="{toggle_label}">{icon}</a>', unsafe_allow_html=True)
        return
    st.markdown('<nav class="app-nav" data-progcons-navigation="links" aria-label="주 메뉴"><div class="app-nav-inner">'
                f'<a class="app-brand" href="?menu=top&amp;theme={theme}" target="_self">⚖️ Prog &amp; Cons News</a>'
                f'<div class="app-menu">{"".join(links)}</div>'
                f'<a class="theme-toggle" href="{escape(toggle_href, quote=True)}" target="_self" '
                f'title="{toggle_label}" aria-label="{toggle_label}">{icon}</a>'
                '</div></nav>', unsafe_allow_html=True)


@screen_component("issue_cards")
def render_issue_card(issue: dict, key_prefix: str, rank: int | None = None,
                      show_time: bool = False) -> None:
    badge = issue.get("comment_balance") or comment_balance(issue.get("comment_orientation_counts", {}))
    title = issue["label"]
    rank_prefix = f'<span class="issue-rank" aria-label="{rank}위">{rank}.</span>' if rank is not None else ""
    with st.container():
        st.markdown(f'<div id="issue-{issue["topic_id"]}" style="scroll-margin-top:110px"></div>'
            '<div class="issue-heading">'
            f'<h3>{rank_prefix}{escape(title)}</h3><span class="issue-actions">'
            f'<span class="comment-badge badge-{badge["key"]}" title="{escape(badge["description"], quote=True)}">'
            f'댓글 · {escape(badge["label"])}</span>'
            + ('</span></div>' if ui_settings.progcons_ui_session_navigation else
               f'<a class="perspective-link" target="_self" href="{escape(page_href(topic=issue["topic_id"]), quote=True)}">'
               '관점 보기 ↗</a></span></div>'), unsafe_allow_html=True)
        if ui_settings.progcons_ui_session_navigation:
            st.markdown(f'<span style="display:none" data-progcons-topic-target="{issue["topic_id"]}" '
                        f'data-href="{escape(page_href(topic=issue["topic_id"]), quote=True)}"></span>',
                        unsafe_allow_html=True)
            st.button("관점 보기 ↗", key=f"nav_topic_{key_prefix}_{issue['topic_id']}_{rank}",
                      on_click=session_navigate, kwargs={"topic": issue["topic_id"]})
        if show_time:
            st.caption(f"게시 {format_local_datetime(issue.get('published_at'))}")
        if issue.get("brief"):
            st.markdown(f'<p class="brief-text">{escape(issue["brief"])}</p>', unsafe_allow_html=True)
        st.divider()


def render_claim(
    claim: dict,
    citations: dict[str, dict],
) -> None:
    claim_text = statement_with_source_links_markdown(
        claim.get("claim", ""),
        claim.get("evidence_ids", []),
        citations,
    )
    explanation = escape(claim.get("explanation", ""))
    st.markdown(f"**{claim_text}**")
    st.markdown(
        f'<div class="claim-basis">왜 이 입장인가: {explanation}</div>',
        unsafe_allow_html=True,
    )


@screen_component("perspectives")
def render_perspective(
    title: str,
    claims: list[dict],
    citations: dict[str, dict],
    orientation: str,
) -> None:
    guide = (
        "공공 책임·평등·권리·사회안전망·협력을 우선하는 해석"
        if orientation == "progressive"
        else "시장·민간 자율·개인 책임·재정·안보·질서를 우선하는 해석"
    )
    st.markdown(
        f'<div class="perspective-head perspective-{orientation}">'
        f"<strong>{escape(title)}</strong>{guide}</div>",
        unsafe_allow_html=True,
    )
    if not claims:
        st.caption("제공된 자료에서 이 입장을 확인하지 못했습니다.")
        return
    for claim in claims:
        with st.container(border=True):
            render_claim(claim, citations)


@screen_component("home_render")
def render_home(home: dict) -> None:
    menu = st.session_state.get("menu", "top")
    st.title("오늘의 브리핑" if menu == "top" else category_name(menu))
    editions = home.get("briefings", {})
    opened = [key for key, *_ in SLOTS if editions.get(key, {}).get("opens_at")
              and aware(editions[key]["opens_at"]) <= aware(datetime.now(ZoneInfo("Asia/Seoul")))]
    available = [key for key, *_ in SLOTS if editions.get(key, {}).get("available")]
    if menu != "top":
        available = opened
    if st.session_state.get("slot") not in editions or not st.query_params.get("slot"):
        choices = available or opened
        st.session_state.slot = max(choices, key=lambda k: editions[k]["opens_at"]) if choices else SLOTS[0][0]
    calendar, periods = st.columns([1, 4])
    with calendar:
        selected = st.date_input("날짜", key="briefing_date", max_value=datetime.now(ZoneInfo("Asia/Seoul")).date(),
                                 label_visibility="collapsed", format="YYYY-MM-DD",
                                 on_change=select_briefing_date)
        if selected.isoformat() != home.get("feed_date"):
            st.session_state.pop("slot", None)
            st.query_params["date"] = selected.isoformat()
            st.query_params.pop("slot", None)
            st.rerun()
    with periods:
        controls = []
        for key, label, icon, _ in SLOTS if menu == "top" else []:
            edition = editions.get(key, {})
            enabled = menu != "top" or edition.get("status") != "scheduled"
            state = "active" if st.session_state.slot == key else ""
            state += " disabled" if not enabled else ""
            hint = "공개 전" if edition.get("status") == "scheduled" else ("게시 이슈 없음" if not enabled else f"{label} 브리핑")
            href = f'href="{escape(page_href(slot=key), quote=True)}" target="_self"' if enabled else 'aria-disabled="true" tabindex="-1"'
            controls.append(f'<a class="time-slot {state}" {href} title="{hint}">{icon} {label}</a>')
        st.markdown(f'<div class="time-slots">{"".join(controls)}</div>', unsafe_allow_html=True)
    edition = editions.get(st.session_state.slot, {})
    issues = edition.get("top_issues", []) if menu == "top" else home.get("all_categories", home.get("categories", {})).get(menu, [])
    category_briefing = home.get("category_briefings", {}).get(menu, {})
    label = edition.get("label", SLOTS[0][1]) if menu == "top" else "실시간"
    summary = (edition.get("summary", "") if menu == "top" else
               category_briefing.get("summary") or edition_summary(issues[:8]))
    st.markdown(f'<div class="briefing-banner"><strong>{escape(label)} 브리핑</strong>'
                f'<span>{selected.isoformat()}</span>'
                f'<div class="briefing-toc">{escape(summary)}</div></div>', unsafe_allow_html=True)
    updated_at = edition.get("updated_at") if menu == "top" else category_briefing.get("updated_at")
    if updated_at:
        st.caption(f"최근 갱신 {format_local_datetime(updated_at)}")
    if menu == "top" and edition.get("delayed"):
        st.caption(f"예정 {format_local_datetime(edition['scheduled_at'])} · 분석 완료 후 지연 공개")
    if menu == "top" and edition.get("partial"):
        st.caption("일부 작업에 오류가 있어 완료된 분석 결과를 공개했습니다.")
    if menu != "top":
        st.caption("선택 날짜의 전체 게시물 · 작업 완료 시 게시 · 최신순")
    if menu == "top" and edition.get("status") == "scheduled":
        st.info(f"{label} 시간대가 시작된 뒤 새 이슈가 게시되면 여기에 표시됩니다.")
    elif not issues:
        st.info("선택 날짜에 게시된 이슈가 없습니다." if menu != "top" else "이 시간대에 게시된 주요 이슈가 없습니다.")
    else:
        for i, issue in enumerate(issues, 1):
            render_issue_card(issue, menu, rank=i if menu == "top" else None, show_time=menu != "top")
    st.caption("표시는 수집·분석한 댓글의 관점 분포입니다. 전체 여론을 뜻하지 않습니다.")


@screen_component("comments")
def render_comments(opinion: dict) -> None:
    st.header("댓글 여론과 핵심 키워드")
    excluded = sum(opinion.get("comment_exclusion_counts", {}).values())
    if excluded:
        st.warning(f"댓글 부분 분석: 안전 중단으로 {excluded}개 제외, 완료된 "
                   f"{opinion.get('comment_analysis_count', 0)}개만 집계했습니다. "
                   "제외한 댓글은 판단 유보나 중립으로 분류하지 않았습니다.")
    st.caption("분석 시점에 저장된 댓글 관점별 핵심 표현입니다. 상대 진영을 비판하거나 인용한 단어도 포함될 수 있습니다.")
    counts = opinion.get("comment_orientation_counts", {})
    if counts:
        st.plotly_chart(apply_plot_theme(distribution_chart(counts, "댓글 관점 분포"), st.session_state.ui_theme),
                        width="stretch", theme=None)
    if not opinion.get("keyword_impacts"):
        st.info("이 게시물에는 저장된 키워드 분석 결과가 없습니다.")
        return
    control_left, control_right = st.columns(2)
    with control_left:
        visual_type = st.radio(
            "표현 방식",
            ["워드클라우드", "Knowledge Graph"],
            horizontal=True,
        )
    with control_right:
        keyword_orientation = st.selectbox(
            "댓글 관점",
            ["all", "progressive", "conservative", "neutral"],
            format_func=lambda value: "전체" if value == "all" else ORIENTATION_LABELS[value],
        )
    if visual_type == "워드클라우드":
        impacts = opinion["keyword_impacts"]
        groups = (
            ("progressive", "conservative", "neutral")
            if keyword_orientation == "all" else (keyword_orientation,)
        )
        selected = {
            group: select_keyword_cloud_rows(impacts, group, 8 if group == "neutral" else 12)
            for group in groups
        }
        if keyword_orientation == "all":
            left, right = st.columns(2)
            with left:
                st.markdown(keyword_cloud_html(selected["progressive"], "progressive"), unsafe_allow_html=True)
            with right:
                st.markdown(keyword_cloud_html(selected["conservative"], "conservative"), unsafe_allow_html=True)
            if selected["neutral"]:
                st.markdown(keyword_cloud_html(selected["neutral"], "neutral"), unsafe_allow_html=True)
        else:
            st.markdown(keyword_cloud_html(selected[keyword_orientation], keyword_orientation), unsafe_allow_html=True)
        st.caption("같은 관점 안에서 글씨가 클수록 임팩트가 높습니다. 글씨 크기는 점수 차이의 절대 크기를 뜻하지 않습니다.")
        st.caption("단어에 마우스를 올리면 댓글 수·임팩트·관련도·진영 고유성을 볼 수 있습니다.")
    else:
        figure = keyword_graph_figure(
            opinion["keyword_impacts"],
            opinion.get("keyword_relations", []),
            keyword_orientation,
        )
        st.plotly_chart(apply_plot_theme(figure, st.session_state.ui_theme), width="stretch", theme=None)
        st.caption("노드 크기 = 빈도·반응·관련도·진영 고유성·분류 신뢰도를 결합한 임팩트")


@screen_component("sources")
def render_sources(topic: dict) -> None:
    st.divider()
    st.header("관련 자료")
    st.caption("원문 문장은 이 화면에 재게시하지 않습니다.")
    with st.expander("자료 출처", expanded=False):
        for article in topic.get("articles", []):
            article_time = format_local_datetime(article.get("published_at"))
            time_label = f" · 기사 게시 {article_time}" if article_time else ""
            label = f"{article['publisher']} · {article['title']}"
            linked_label = f"[{label}]({article['url']})" if article.get("url") else label
            st.markdown(
                f"- {linked_label} — 댓글 {article.get('comment_count', 0):,}{time_label}"
            )


@screen_component("detail_render")
def render_detail(topic: dict, opinion: dict) -> None:
    st.markdown(
        f'<div class="issue-kicker">{category_name(topic["category"])}</div>',
        unsafe_allow_html=True,
    )
    st.title(topic["label"])
    tags = display_keywords(topic.get("keywords", []))
    if tags:
        st.markdown("".join(f'<span class="topic-tag">{escape(word)}</span>' for word in tags), unsafe_allow_html=True)
    published = format_local_datetime(topic.get("published_at"))
    if published:
        st.caption(f"이슈 게시 {published}")
    coverage = opinion.get("article_input_coverage", [])
    if coverage:
        body_count = sum(row["evidence_origin"] == "body" for row in coverage)
        summary_count = sum(row["evidence_origin"] == "summary" for row in coverage)
        st.caption(f"분석 기사 {len(coverage)}개 · 본문 {body_count}개 · 요약 {summary_count}개 · 제목만 {len(coverage) - body_count - summary_count}개")
    warnings = [
        warning
        for warning in [*opinion.get("warnings", []), *opinion.get("framing", {}).get("limitations", [])]
        if "언론사 성향" not in warning
    ]
    if warnings:
        with st.expander("분석 범위와 한계", expanded=False):
            for warning in warnings:
                st.markdown(f"- {warning}")

    framing = opinion.get("framing", {})
    citations = {row["evidence_id"]: row for row in opinion.get("citations", [])}
    confirmed_facts = framing.get("neutral_claims", [])
    if confirmed_facts:
        st.subheader("무슨 일이 있었나")
        for claim in confirmed_facts[:5]:
            with st.container(border=True):
                st.markdown(
                    statement_with_source_links_markdown(
                        claim.get("claim", ""),
                        claim.get("evidence_ids", []),
                        citations,
                    )
                )

    st.divider()
    st.header("정치적 관점 비교")
    st.caption("기사에 보도된 주장과 가치·정책 우선순위를 비교합니다. 기사·작성자의 정치 성향 판정이 아닙니다.")
    if not framing.get("progressive_claims") or not framing.get("conservative_claims"):
        st.caption("관련 기사 수와 본문 확보량은 다릅니다. 표시된 분석 범위와 한계를 확인하세요.")
    progressive_column, conservative_column = st.columns(2)
    with progressive_column:
        render_perspective(
            "진보적 입장",
            framing.get("progressive_claims", []),
            citations,
            "progressive",
        )
    with conservative_column:
        render_perspective(
            "보수적 입장",
            framing.get("conservative_claims", []),
            citations,
            "conservative",
        )

    if framing.get("unmapped_claims"):
        st.subheader("보도된 주장·반론")
        st.caption("자료에서 진보·보수 방향을 확인할 수 없는 주장입니다.")
        for claim in framing["unmapped_claims"]:
            st.markdown(statement_with_source_links_markdown(claim["claim"], claim.get("evidence_ids", []), citations))
            if claim.get("explanation"):
                st.caption(claim["explanation"])

    st.divider()
    render_comments(opinion)
    render_sources(topic)


ui_settings = UiConnectionSettings()
demo_mode = (
    ui_settings.progcons_ui_demo_mode
    or ui_settings.rights_profile == "portfolio"
    or (
        ui_settings.rights_profile == "licensed"
        and not ui_settings.rights_dataset_confirmed
    )
)
api_url = ui_settings.progcons_api_url.strip() or "http://127.0.0.1:8000"
connection_mode = (
    "FastAPI" if ui_settings.progcons_ui_force_api is True or (
        ui_settings.progcons_ui_force_api is None and ui_settings.progcons_api_url.strip()
    )
    else "로컬 DB 직접 연결"
)

@st.cache_resource
def open_local_backend() -> LocalBackend:
    return LocalBackend()


local_backend = None
if demo_mode:
    demo_home, demo_details, demo_opinions, _demo_framings = demo_payload()

today = datetime.now(ZoneInfo("Asia/Seoul")).date()
query_day = st.query_params.get("date")
if "briefing_date" not in st.session_state or query_day != st.session_state.get("date_url_seen"):
    try:
        selected_day = date.fromisoformat(st.query_params.get("date", today.isoformat()))
        st.session_state.briefing_date = min(selected_day, today)
    except ValueError:
        st.session_state.briefing_date = today
    st.session_state.date_url_seen = query_day
st.session_state.menu = st.query_params.get("menu", "top")
if st.query_params.get("slot"):
    st.session_state.slot = st.query_params["slot"]


@screen_component("data_read")
def load_page_home() -> dict:
    global local_backend
    day = st.session_state.briefing_date
    if demo_mode:
        rows = [dict(row) for group in demo_home["categories"].values() for row in group]
        for i, row in enumerate(rows):
            # Virtual publication times cover the four periods on the selected day.
            row["published_at"] = datetime.combine(day, datetime.min.time(), ZoneInfo("Asia/Seoul")) + timedelta(hours=1 + 6 * (i % 4))
        daily = {category: sorted([r for r in rows if r["category"] == category
                    and r["published_at"] <= datetime.now(ZoneInfo("Asia/Seoul"))],
                    key=lambda r: r["published_at"], reverse=True) for category in demo_home["categories"]}
        return {**demo_home, "feed_date": day.isoformat(), "all_categories": daily,
                "menu_order": category_menu_order(demo_home["categories"]),
                "briefings": build_editions(rows, day, "Asia/Seoul")}
    if connection_mode == "로컬 DB 직접 연결":
        with trace_read(ui_settings, source="ui", transport="local", operation="home") as span:
            with read_stage("backend_open"):
                local_backend = open_local_backend()
            if span is not None:
                observe_factory(local_backend.factory, local_backend.settings)
            with read_stage("cache_read"):
                return local_backend.home(top_limit=5, category_limit=100, ready_only=True, briefing_date=day)
    with trace_read(ui_settings, source="ui", transport="api", operation="home"):
        return api_get(api_url, f"/home?top_limit=5&category_limit=100&ready_only=true&briefing_date={day.isoformat()}")


refresh_seconds = ui_settings.home_auto_refresh_seconds


def render_page_body(screen=None) -> None:
    if not st.query_params.get("date"):
        current_day = datetime.now(ZoneInfo("Asia/Seoul")).date()
        if st.session_state.briefing_date != current_day:
            st.session_state.briefing_date = current_day
            st.session_state.pop("slot", None)
    st.markdown(theme_css(st.session_state.ui_theme), unsafe_allow_html=True)
    try:
        if demo_mode:
            st.caption("가상 데이터 데모 · 기사·댓글·주장·수치는 실제 분석 결과가 아닙니다.")
        query_topic = st.query_params.get("topic")
        if query_topic:
            topic_id = int(query_topic)
            with screen_part("data_read"):
                if demo_mode:
                    topic = demo_details[topic_id]
                    opinion = demo_opinions[topic_id]
                elif connection_mode == "로컬 DB 직접 연결":
                    with trace_read(ui_settings, source="ui", transport="local", operation="topic_page") as span:
                        with read_stage("backend_open"):
                            backend = open_local_backend()
                        if span is not None:
                            observe_factory(backend.factory, backend.settings)
                        with read_stage("cache_read"):
                            page = backend.page(topic_id)
                    topic, opinion = page["topic"], page["opinion"]
                else:
                    with trace_read(ui_settings, source="ui", transport="api", operation="topic_page"):
                        page = api_get(api_url, f"/topics/{topic_id}/page")
                    topic, opinion = page["topic"], page["opinion"]
            if opinion is None:
                if screen is not None:
                    screen.outcome = "incomplete"
                st.info("분석을 준비 중인 이슈입니다.")
                return
            render_detail(topic, opinion)
        else:
            home = load_page_home()
            render_home(home)
        checked_at = datetime.now(ZoneInfo("Asia/Seoul")).strftime("%m-%d %H:%M:%S")
        st.caption(f"{refresh_seconds}초마다 확인 · 마지막 확인 {checked_at}")
    except (ApiError, SQLAlchemyError, ValueError, KeyError, RuntimeError, OSError) as exc:
        if screen is not None:
            screen.outcome = "error"
        logging.getLogger(__name__).exception("UI page request failed (%s)", connection_mode)
        if isinstance(exc, ProgrammingError) and missing_database_table(exc):
            show_missing_database_table()
        else:
            st.error("게시물을 불러올 수 없습니다. 잠시 후 다시 시도해 주세요.")
        st.button("다시 불러오기", key="retry_page")
        st.caption(f"{refresh_seconds}초마다 자동으로 다시 확인합니다.")
    finally:
        # Home can resolve an implicit/default slot while rendering. Build both
        # links and button target metadata from that final state, so the public
        # target matches the callback's date/slot/theme even on the first visit.
        # The fixed header stays visible for empty/error/incomplete pages too.
        render_navigation({})


@st.fragment(run_every=f"{refresh_seconds}s")
def render_page() -> None:
    global _prefix_claimed
    if ui_settings.progcons_ui_session_navigation and st.query_params.get("topic"):
        # Detail has no date widget. Detach its value from widget cleanup so the
        # next in-session callback still has the same public date target.
        st.session_state.briefing_date = st.session_state.briefing_date
    prefix_ms = None if _prefix_claimed else (time.perf_counter() - _script_began) * 1000
    _prefix_claimed = True
    page = {"menu": st.session_state.menu, "date": st.session_state.briefing_date.isoformat(),
            "topic": st.query_params.get("topic", "")}
    with trace_screen(ui_settings, page=page, mode="demo" if demo_mode else connection_mode,
                      prefix_ms=prefix_ms,
                      navigation_mode="session" if ui_settings.progcons_ui_session_navigation else "links",
                      runtime_version=st.__version__) as screen:
        render_page_body(screen)
        if screen is not None:
            screen.page.update(menu=st.session_state.menu,
                               date=st.session_state.briefing_date.isoformat(),
                               topic=st.query_params.get("topic", ""),
                               slot=st.session_state.get("slot", "morning"),
                               theme=st.session_state.ui_theme)
    if screen is not None:
        st.markdown(screen.marker(), unsafe_allow_html=True)


render_page()
