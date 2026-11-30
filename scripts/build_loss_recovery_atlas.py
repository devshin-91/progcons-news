#!/usr/bin/env python3
"""Build a loss-priority and explicitly counterfactual recovery atlas for C55."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
BASE = ROOT / "work_products/progcons_utility_rules_20261111"
SOURCE = BASE / "C46_A1_TO_C28_DEVELOPMENT_AUDIT.json"
OUTPUT = BASE / "C57_LOSS_RECOVERY_ATLAS.json"

DOMAIN_PLAN = {
    "IC": "기사별로 잃은 핵심 사실·범위를 출처와 함께 기본 화면에 복구",
    "EJ": "주장·발화자·근거·조건을 기사별 source map과 바로 연결",
    "CU": "유효 이유·조건을 공격/혼합/미분류 원문과 분리해 같은 과제 화면에서 제공",
    "P1": "한쪽 관점을 억지 균형화하지 않고 유효 관점 주장·근거를 보존",
    "P2": "단일 입장으로 뭉개진 조건부·복합 입장을 원자별로 보존",
    "KC": "관점별 핵심어와 빈도 집계의 댓글 문맥/분모를 연결",
    "RN": "키워드 간 동시출현 연결에서 관계 댓글과 이유 문맥으로 이동",
}


def main() -> None:
    raw = SOURCE.read_bytes()
    audit = json.loads(raw)
    if audit.get("fresh_confirmation") is not False:
        raise ValueError("source must remain known-development-only")
    domains: dict[str, dict[str, int]] = {}
    rows: list[dict[str, object]] = []
    for issue, view_data in sorted(audit["views"].items()):
        for viewport, values in sorted(view_data.items()):
            baseline = values["a1_supported_reused"]
            target = 0.70 * baseline
            domain_rows = []
            for name, item in values["domains_reused"].items():
                current = domains.setdefault(name, {"loss": 0, "add": 0})
                current["loss"] += item["loss"]
                current["add"] += item["add"]
                domain_rows.append(
                    {
                        "domain": name,
                        "loss_field_pairs": item["loss"],
                        "added_field_pairs": item["add"],
                        "candidate_recovery": DOMAIN_PLAN[name],
                    }
                )
            rows.append(
                {
                    "issue": issue,
                    "viewport": viewport,
                    "baseline_supported_field_pairs": baseline,
                    "gross_add_field_pairs": values["gross_added"],
                    "gross_loss_field_pairs": values["gross_lost"],
                    "net_field_pairs": values["net"],
                    "current_net_percent": 100 * values["net"] / baseline,
                    "target_70_net_field_delta": target,
                    "additional_net_field_pairs_to_target": max(0, math.ceil(target - values["net"])),
                    "article_loss_rows": [
                        {
                            "article_id": row["article_id"],
                            "a1_supported": row["a1"],
                            "tobe_supported": row["p"],
                            "gross_added": row["added"],
                            "normal_information_lost": row["lost"],
                            "net": row["net"],
                        }
                        for row in values["articles"]
                    ],
                    "domain_rows": domain_rows,
                }
            )
    loss_total = sum(item["loss"] for item in domains.values())
    domain_summary = [
        {
            "domain": name,
            "loss_field_pairs": item["loss"],
            "loss_share_percent": 100 * item["loss"] / loss_total if loss_total else None,
            "candidate_recovery": DOMAIN_PLAN[name],
            "measured_recovery": None,
        }
        for name, item in sorted(domains.items(), key=lambda pair: (-pair[1]["loss"], pair[0]))
    ]
    result = {
        "artifact": "known-development-loss-recovery-atlas-v1",
        "source": str(SOURCE.relative_to(ROOT)),
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "known_development_only": True,
        "fresh_confirmation": False,
        "human_understanding_measured": False,
        "candidate_recovery_measured": False,
        "unit": "reused article-task field-pair opportunities; not unique outputs or people",
        "loss_total": loss_total,
        "domain_priority": domain_summary,
        "issue_viewport_rows": rows,
        "interpretation": "measured_recovery is zero because no valid atom-level pre/post mapping is available; candidate recovery actions and C55 upper bounds are planning diagnostics, not score credit",
        "limitations": [
            "Two previously reviewed development issues only.",
            "The source audit has aggregate domain and article counts, but no field-level frozen atom text or mapping.",
            "Historical screenshot/source state cannot be relabeled as the C54 candidate display.",
            "No human understanding, accuracy, misinterpretation, or causal effect was measured.",
        ],
    }
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
