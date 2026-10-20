from types import SimpleNamespace

from progcons.analysis_schemas import CommentStanceResult
from progcons.opinion_aggregation import aggregate_comment_keywords


def test_keyword_caps_preserve_both_viewpoints_and_graph_edges():
    rows = []
    for index in range(35):
        orientation = "conservative" if index < 25 else "progressive"
        comment = SimpleNamespace(id=index + 1, like_count=0, reply_count=0,
                                  body=" ".join(f"{orientation}{index}-{word}" for word in range(8)))
        result = CommentStanceResult(
            comment_id=comment.id,
            issue_relevance=0.9,
            orientation=orientation,
            confidence=0.9,
            target="이슈",
            stance="support",
            theme="쟁점",
            keywords=[f"{orientation}{index}-{word}" for word in range(8)],
        )
        rows.append((comment, result))

    impacts, relations = aggregate_comment_keywords(rows)
    assert len(impacts) == 90
    assert {item.orientation for item in impacts} == {"progressive", "conservative"}
    assert len(relations) == 120
    assert {item.orientation for item in relations} == {"progressive", "conservative"}
    visible = {(item.orientation, item.keyword) for item in impacts}
    assert all(
        (item.orientation, item.source) in visible
        and (item.orientation, item.target) in visible
        for item in relations
    )
