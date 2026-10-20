"""Public query targets shared by links and session-preserving widget callbacks."""
from __future__ import annotations

from urllib.parse import urlencode


def navigation_target(state, **changes):
    target = {"menu": state.get("menu", "top"),
              "date": state["briefing_date"].isoformat(),
              "slot": state.get("slot", "morning"), "theme": state["ui_theme"]}
    target.update({key: str(value) for key, value in changes.items()})
    return target


def navigation_href(state, **changes):
    return "?" + urlencode(navigation_target(state, **changes))


def apply_navigation(state, query, **changes):
    target = navigation_target(state, **changes)
    query.from_dict(target)
    state["menu"] = target["menu"]
    state["slot"] = target["slot"]
    state.pop("selected_topic_id", None)
    return target
