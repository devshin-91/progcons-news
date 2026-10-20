"""Discover real published IDs once; save one GET plan for both load tools."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import httpx
from loadtest_common import HEADERS, make_plan, topic_ids
from simulation_model import home_path, validate_base_url


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", required=True, help="API URL including /api")
    parser.add_argument("--briefing-date", required=True)
    parser.add_argument("--workload", choices=("mixed", "cache-pressure"), default="mixed")
    parser.add_argument("--rate", type=float, default=10)
    parser.add_argument("--duration", type=float, default=180)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    try:
        # Validate limits/date before making any network request.
        make_plan(args.base_url, args.briefing_date, args.workload, args.rate, args.duration,
                  ids=[1], seed=args.seed)
        validate_base_url(args.base_url)
        with httpx.Client(base_url=args.base_url.rstrip("/") + "/", timeout=10,
                          trust_env=False, follow_redirects=False, headers=HEADERS) as client:
            response = client.get(home_path(args.briefing_date))
            response.raise_for_status()
            home = response.json()
            if not isinstance(home, dict):
                raise TypeError("expected home object")
            if not any(k in home for k in ("all_categories", "briefings", "top_issues")):
                raise ValueError("expected home fields")
            ids = topic_ids(home)
        plan = make_plan(args.base_url, args.briefing_date, args.workload, args.rate,
                         args.duration, ids=ids, seed=args.seed)
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("x", encoding="utf-8") as handle:
            handle.write(json.dumps(plan, ensure_ascii=True, indent=2) + "\n")
    except (ValueError, TypeError, KeyError, OSError, httpx.HTTPError) as exc:
        print("Plan preparation failed: " + type(exc).__name__)
        return 2
    print(json.dumps({"plan_id": plan["plan_id"], "workload": plan["workload"],
                      "requests": len(plan["requests"]), "published_topics": len(ids),
                      "discovery_excluded": True, "discovery_warms_home": True,
                      "output": str(args.output)}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
