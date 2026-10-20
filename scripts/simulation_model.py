"""Deterministic client-side workload plans; no network or service mutations."""
from __future__ import annotations

import math
import random
from collections import Counter
from dataclasses import asdict, dataclass
from urllib.parse import urlencode, urlsplit

RUNNER_VERSION = "2026-10-16.1"
WEIGHTS = {"early": {"friend": 80, "explorer": 20},
           "growth": {"office": 30, "deep_reader": 20, "lurker": 40, "explorer": 10},
           "burst": {"hot_issue_reader": 80, "explorer": 20}}
DWELL = {"friend": (30, 60), "office": (8, 12), "deep_reader": (65, 90),
         "lurker": (5, 12), "explorer": (15, 30), "hot_issue_reader": (10, 20)}


def validate_base_url(value: str) -> None:
    parts = urlsplit(value)
    if (parts.scheme not in {"http", "https"} or not parts.netloc or parts.username
            or parts.password or parts.query or parts.fragment):
        raise ValueError("Use an http(s) base URL without credentials, query or fragment.")


def percentile(values: list[float], p: int) -> float:
    return round(sorted(values)[max(0, math.ceil(len(values) * p / 100) - 1)], 2) if values else 0.0


def latency_summary(values: list[float]) -> dict:
    return {"samples": len(values), **{f"p{p}": percentile(values, p) for p in (50, 95, 99)}}


def hourly_weight(persona: str, hour: float) -> float:
    """Relative arrivals per virtual hour, not measured real-world demand."""
    hour %= 24
    if persona == "office":
        return 8 if (7 <= hour < 9 or 11 <= hour < 13 or 17 <= hour < 19) else 1
    if persona == "deep_reader":
        return 6 if (14 <= hour < 18 or hour >= 22 or hour < 2) else 1
    if persona == "explorer":
        return 2 if 12 <= hour < 24 else 1
    return 1


def persona_counts(profile: str, visits: int) -> dict[str, int]:
    exact = {name: visits * weight / 100 for name, weight in WEIGHTS[profile].items()}
    result = {name: math.floor(count) for name, count in exact.items()}
    remaining = visits - sum(result.values())
    order = sorted(exact, key=lambda name: exact[name] - result[name], reverse=True)
    for name in order[:remaining]:
        result[name] += 1
    return result


@dataclass(frozen=True)
class Visit:
    visit: int
    persona: str
    planned_seconds: float
    virtual_hour: float
    dwell_seconds: float
    refreshes: int = 0


def ui_plan(profile: str, visits: int, timeline_seconds: float, seed: int = 42,
            *, virtual_start: float = 6, virtual_hours: float = 24,
            dwell_override: float | None = None, refreshes: int = 3) -> list[Visit]:
    if profile not in {"growth", "burst"} or visits < 1 or timeline_seconds <= 0:
        raise ValueError("growth/burst, visits >= 1, timeline > 0 required")
    if not 0 < virtual_hours <= 72:
        raise ValueError("virtual hours must be in (0, 72]")
    rng = random.Random(seed)
    pool = [name for name, count in persona_counts(profile, visits).items() for _ in range(count)]
    rows = []
    bins = max(1, math.ceil(virtual_hours * 4))
    for persona in pool:
        if profile == "growth":
            weights = [hourly_weight(persona, virtual_start + (i + .5) * virtual_hours / bins)
                       for i in range(bins)]
            slot = rng.choices(range(bins), weights=weights)[0]
            fraction = (slot + rng.random()) / bins
        else:
            # 20% warmup, 40% surge, 40% recovery wall time; 70% of visits arrive in surge.
            phase = rng.choices([0, 1, 2], weights=[15, 70, 15])[0]
            bounds = [(0, .2), (.2, .6), (.6, 1)][phase]
            fraction = rng.uniform(*bounds)
        low, high = DWELL[persona]
        dwell = dwell_override if dwell_override is not None else rng.uniform(low, high)
        rows.append((fraction * timeline_seconds, persona, dwell))
    rows.sort(key=lambda row: row[0])
    return [Visit(i, persona, round(at, 6), round((virtual_start + at / timeline_seconds * virtual_hours) % 24, 4),
                  round(dwell, 3), refreshes if profile == "burst" else 0)
            for i, (at, persona, dwell) in enumerate(rows)]


def ui_plan_document(plan: list[Visit], profile: str, timeline_seconds: float,
                     virtual_start: float, virtual_hours: float, seed: int) -> dict:
    return {"runner_version": RUNNER_VERSION, "scenario": profile, "seed": seed,
            "timeline_seconds": timeline_seconds, "virtual_start_hour": virtual_start,
            "virtual_hours": virtual_hours, "time_model": "shared wall clock; only arrivals are compressed",
            "dwell_model": "real seconds; persona-specific unless explicitly overridden",
            "planned_personas": dict(Counter(row.persona for row in plan)),
            "visits": [asdict(row) for row in plan]}


@dataclass(frozen=True)
class ReadRequest:
    request: int
    phase: str
    planned_seconds: float
    route: str
    path: str
    cache_variant: str


def home_path(day: str, top: int = 5, categories: int = 100) -> str:
    return "home?" + urlencode({"briefing_date": day, "top_limit": top,
                                "category_limit": categories, "ready_only": "true"})


def read_plan(day: str, rate: float, duration: float, seed: int = 42) -> list[ReadRequest]:
    """3B: warm baseline, diverse valid home keys, then warm baseline recovery.

    rate is PEAK total RPS. Key diversity is not proof of an actual cache miss.
    No random query salts, invalid IDs, cache flush, auth bypass, or write routes.
    """
    if not math.isfinite(rate) or rate <= 0 or not math.isfinite(duration) or duration <= 0:
        raise ValueError("positive finite rate and duration required")
    variants = [(top, count) for top in range(1, 21) for count in range(1, 101)
                if (top, count) != (5, 100)]
    random.Random(seed).shuffle(variants)
    low_rate = rate / 5
    phases = [("warmup", 0, duration * .2, low_rate),
              ("pressure", duration * .2, duration * .6, rate),
              ("recovery", duration * .6, duration, low_rate)]
    rows, diverse = [], 0
    for phase, start, end, rps in phases:
        for i in range(math.floor((end - start) * rps + 1e-9)):
            top, categories = 5, 100
            route = "home-baseline"
            if phase == "pressure" and i % 5 != 4:
                top, categories = variants[diverse % len(variants)]
                diverse += 1
                route = "home-diverse-key"
            rows.append(ReadRequest(len(rows), phase, round(start + i / rps, 6), route,
                                    home_path(day, top, categories), f"{day}:1:{top}:{categories}"))
    return rows
