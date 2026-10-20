from datetime import date

from pydantic import BaseModel, ValidationError

from progcons import read_diagnostics


def test_explicit_topic_is_diagnosed_even_when_home_fails_and_input_is_redacted(monkeypatch):
    class RequiredValue(BaseModel):
        count: int

    def broken_home(*args, **kwargs):
        RequiredValue.model_validate({"count": "private article and password"})

    calls = []

    def page(factory, settings, topic_id):
        calls.append(topic_id)
        return {"topic": {"topic_id": topic_id}, "opinion": None}

    monkeypatch.setattr(read_diagnostics, "load_home_cached", broken_home)
    monkeypatch.setattr(read_diagnostics, "load_page_cached", page)
    result = read_diagnostics.diagnose_reader(None, None, date(2026, 10, 5), topic_id=42)
    assert calls == [42]
    assert result["stages"][0]["error_type"] == ValidationError.__name__
    assert result["stages"][0]["validation_errors"] == [{"field": "count", "type": "int_parsing"}]
    assert result["stages"][1]["status"] == "ok"
    assert "private" not in str(result)
    assert result["llm_calls"] == 0


def test_date_diagnosis_limits_and_deduplicates_selected_edition_topics(monkeypatch):
    monkeypatch.setattr(read_diagnostics, "load_home_cached", lambda *args, **kwargs: {
        "briefings": {"evening": {"top_issues": [
            {"topic_id": topic_id} for topic_id in [1, 1, 2, 3]
        ]}}
    })
    calls = []

    def page(factory, settings, topic_id):
        calls.append(topic_id)
        return {"topic": {}, "opinion": {}}

    monkeypatch.setattr(read_diagnostics, "load_page_cached", page)
    result = read_diagnostics.diagnose_reader(None, None, date(2026, 10, 5), limit=2)
    assert calls == result["topic_ids"] == [1, 2]
    assert all(stage["status"] == "ok" for stage in result["stages"])
