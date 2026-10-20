from datetime import datetime
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from progcons.analysis_schemas import CommentStanceResult
from progcons.briefing import build_editions, comment_balance, display_keywords, make_list_brief
from progcons.opinion_aggregation import aggregate_comment_keywords

TZ = ZoneInfo("Asia/Seoul")


def test_six_hour_boundaries_and_midnight_date_are_unambiguous():
    day = datetime(2026, 10, 1, tzinfo=TZ).date()
    rows = [{"topic_id": i, "category": "politics", "published_at": datetime(2026, 10, 1, hour, tzinfo=TZ)}
            for i, hour in enumerate((0, 5, 6, 11, 12, 17, 18, 23), 1)]
    before = build_editions(rows, day, "Asia/Seoul", datetime(2026, 10, 1, 5, 59, tzinfo=TZ))
    assert [r["topic_id"] for r in before["dawn"]["top_issues"]] == [1, 2]
    assert before["dawn"]["available"]
    assert not before["morning"]["available"]
    at_six = build_editions(rows, day, "Asia/Seoul", datetime(2026, 10, 1, 6, tzinfo=TZ))
    assert [r["topic_id"] for r in at_six["dawn"]["top_issues"]] == [1, 2]
    assert [r["topic_id"] for r in at_six["morning"]["top_issues"]] == [3]
    assert at_six["morning"]["available"]
    midnight = build_editions(rows, day, "Asia/Seoul", datetime(2026, 10, 2, 0, tzinfo=TZ))
    assert [r["topic_id"] for r in midnight["evening"]["top_issues"]] == [7, 8]
    next_day = build_editions(rows, datetime(2026, 10, 2, tzinfo=TZ).date(),
                              "Asia/Seoul", datetime(2026, 10, 2, 0, tzinfo=TZ))
    assert not any(e["available"] for e in next_day.values())


def test_edition_top_five_uses_every_candidate_and_category_keeps_all():
    day = datetime(2026, 10, 1, tzinfo=TZ).date()
    rows = [{"topic_id": i, "category": "politics", "base_issue_score": i / 10,
             "published_at": datetime(2026, 10, 1, 1, tzinfo=TZ)} for i in range(1, 9)]
    editions = build_editions(rows, day, "Asia/Seoul", datetime(2026, 10, 1, 7, tzinfo=TZ))
    assert [r["topic_id"] for r in editions["dawn"]["top_issues"]] == [8, 7, 6, 5, 4]
    assert len(editions["dawn"]["categories"]["politics"]) == 8
    assert not editions["morning"]["available"]
    assert [r["topic_id"] for r in editions["dawn"]["categories"]["politics"]] == list(range(8, 0, -1))


def test_publications_accumulate_and_reorder_before_the_slot_closes():
    from progcons.briefing import edition_fingerprint

    day = datetime(2026, 10, 1, tzinfo=TZ).date()
    rows = [{"topic_id": 1, "category": "politics", "base_issue_score": .2,
             "briefing_lead": "첫 번째 이슈의 쟁점을 설명한다.",
             "published_at": datetime(2026, 10, 1, 0, 45, tzinfo=TZ)},
            {"topic_id": 2, "category": "politics", "base_issue_score": .9,
             "briefing_lead": "두 번째 이슈에서 새로 확인된 쟁점을 설명한다.",
             "published_at": datetime(2026, 10, 1, 2, 50, tzinfo=TZ)}]
    first = build_editions(rows, day, "Asia/Seoul", datetime(2026, 10, 1, 1, tzinfo=TZ))["dawn"]
    second = build_editions(rows, day, "Asia/Seoul", datetime(2026, 10, 1, 3, tzinfo=TZ))["dawn"]
    assert [r["topic_id"] for r in first["top_issues"]] == [1]
    assert [r["topic_id"] for r in second["top_issues"]] == [2, 1]
    assert [r["topic_id"] for r in second["categories"]["politics"]] == [2, 1]
    assert edition_fingerprint(first["top_issues"]) != edition_fingerprint(second["top_issues"])
    assert first["summary"] != second["summary"]
    assert second["updated_at"] == rows[1]["published_at"]


def test_late_completion_enters_morning_and_evening_is_visible_before_midnight():
    day = datetime(2026, 10, 1, tzinfo=TZ).date()
    rows = [{"topic_id": 1, "category": "politics",
             "published_at": datetime(2026, 10, 1, 6, 7, tzinfo=TZ)},
            {"topic_id": 6344, "category": "politics",
             "published_at": datetime(2026, 10, 1, 21, 27, 13, tzinfo=TZ)}]
    editions = build_editions(rows, day, "Asia/Seoul", datetime(2026, 10, 1, 21, 30, tzinfo=TZ))
    assert not editions["dawn"]["available"]
    assert [r["topic_id"] for r in editions["morning"]["top_issues"]] == [1]
    assert editions["evening"]["available"]
    assert [r["topic_id"] for r in editions["evening"]["top_issues"]] == [6344]


def test_polarized_balance_and_neutral_majority_are_distinct():
    assert comment_balance({"progressive": 50, "conservative": 50})["label"] == "균형"
    assert comment_balance({"progressive": 30, "conservative": 5})["label"] == "진보 우세"
    assert comment_balance({"neutral": 90, "conservative": 10})["label"] == "중립 중심"
    assert comment_balance({"progressive": 2})["label"] == "판단 유보"
    assert comment_balance({"mixed": 80, "progressive": 10, "conservative": 10})["label"] == "혼합 입장 중심"
    assert comment_balance({"unclear": 80, "progressive": 10, "conservative": 10})["label"] == "판단 유보 다수"


def test_word_from_opponent_quote_stays_with_author_and_invented_words_are_removed():
    comment = SimpleNamespace(id=1, body="공공 책임이라는 말을 비판한다", like_count=0, reply_count=0)
    result = CommentStanceResult(comment_id=1, issue_relevance=.9, orientation="conservative",
                                confidence=.9, target="정책", stance="criticize", theme="책임",
                                keywords=["공공 책임", "자유 시장"])
    impacts, _ = aggregate_comment_keywords([(comment, result)])
    assert [(r.keyword, r.orientation) for r in impacts] == [("공공 책임", "conservative")]
    comment.body = ""
    assert aggregate_comment_keywords([(comment, result)]) == ([], [])


def test_card_summary_uses_actual_comment_theme_and_clean_keyword_tags():
    framing = SimpleNamespace(neutral_claims=[SimpleNamespace(claim="정부가 정책을 발표했다.")],
                              comparison_summary="다른 해석", progressive_claims=[], conservative_claims=[])
    result = SimpleNamespace(issue_relevance=.9, orientation="progressive", theme="지원 범위", stance="concern")
    brief = make_list_brief(framing, [(None, result)])
    assert "정부가 정책을 발표했다." in brief and "지원 범위에 대한 우려" in brief
    assert display_keywords(["음모론을 부추기면서", "책임", "일이 없었으면", "안보"]) == ["책임", "안보"]
