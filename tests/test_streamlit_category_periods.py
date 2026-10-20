"""Category menus show all posts for the date; time controls belong to main."""
import re
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from progcons import ui_support


def test_category_ignores_slot_and_only_main_issues_show_periods_and_ranks(monkeypatch):
    testing = pytest.importorskip("streamlit.testing.v1")
    monkeypatch.setenv("PROGCONS_UI_DEMO_MODE", "true")
    monkeypatch.setenv("RIGHTS_PROFILE", "portfolio")
    original = ui_support.demo_payload
    home, *_ = original()
    first_id = home["categories"]["politics"][0]["topic_id"]

    def demo():
        home, details, opinions, framings = original()
        first = home["categories"]["politics"][0]
        second = deepcopy(first)
        second.update(topic_id=9899, label="추가 가상 정책 이슈")
        home["categories"] = {"politics": [first, second]}
        return home, details, opinions, framings

    monkeypatch.setattr(ui_support, "demo_payload", demo)
    day = (datetime.now(ZoneInfo("Asia/Seoul")) - timedelta(days=1)).date().isoformat()
    app = testing.AppTest.from_file(str(Path(__file__).resolve().parents[1] / "streamlit_app.py"),
                                    default_timeout=30)
    app.query_params.update(date=day, menu="politics")
    for slot, label in (("morning", "아침"), ("afternoon", "오후"),
                        ("evening", "저녁"), ("dawn", "새벽")):
        app.query_params["slot"] = slot
        app.run()
        assert not app.exception and not app.error
        markup = [m.value for m in app.markdown]
        cards = [m for m in markup if '<div id="issue-' in m]
        assert [int(re.search(r'id="issue-(\d+)"', m).group(1)) for m in cards] == [9899, first_id]
        assert not any('class="issue-rank"' in m for m in cards)
        assert any("<strong>실시간 브리핑</strong>" in m for m in markup)
        assert not any('class="time-slot ' in m for m in markup)
        assert any(c.value == "선택 날짜의 전체 게시물 · 작업 완료 시 게시 · 최신순" for c in app.caption)
    app.query_params.update(menu="top", slot="morning")
    app.run()
    assert not app.exception and not app.error
    assert any('class="time-slot ' in m.value for m in app.markdown)
    assert any('class="issue-rank" aria-label="1위">1.</span>' in m.value for m in app.markdown)
