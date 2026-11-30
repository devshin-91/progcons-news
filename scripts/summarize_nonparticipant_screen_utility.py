#!/usr/bin/env python3
"""Reproduce known-development screen information gains without claiming user outcomes."""
from __future__ import annotations

import hashlib
import json
import math
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "work_products/progcons_utility_rules_20261111/C46_A1_TO_C28_DEVELOPMENT_AUDIT.json"
OUTPUT = ROOT / "work_products/progcons_utility_rules_20261111/C55_NONPARTICIPANT_SCREEN_INFORMATION_GAIN.json"


def main() -> None:
    raw = SOURCE.read_bytes()
    audit = json.loads(raw)
    if audit.get("fresh_confirmation") is not False:
        raise ValueError("source is not pinned as known-development-only")
    views = audit["views"]
    rows: list[dict[str, object]] = []
    loss_by_domain: dict[str, int] = {}
    for issue, view_data in sorted(views.items()):
        for viewport, values in sorted(view_data.items()):
            baseline = values["a1_supported_reused"]
            to_be = values["p_supported_reused"]
            gain = values["gross_added"]
            loss_signed = -values["gross_lost"]
            net = gain + loss_signed
            target_fields = 0.70 * baseline
            current_gap = max(0, math.ceil(target_fields - net))
            loss_count = -loss_signed
            domains = values["domains_reused"]
            for domain, detail in domains.items():
                loss_by_domain[domain] = loss_by_domain.get(domain, 0) + detail["loss"]
            article_map_target_loss = domains["IC"]["loss"] + domains["EJ"]["loss"]
            minimum_loss_recovery = max(0, math.ceil(loss_count - (gain - target_fields)))
            additional_gross_needed_if_all_existing_loss_recovered = max(
                0, math.ceil(target_fields - gain)
            )
            rows.append(
                {
                    "issue": issue,
                    "viewport": viewport,
                    "matched_article_rows": len(values["articles"]),
                    "A1_supported_field_pair_sum": baseline,
                    "P_supported_field_pair_sum": to_be,
                    "gross_added_field_pair_sum": gain,
                    "gross_lost_A1_field_pair_sum": -loss_signed,
                    "net_field_pair_sum": net,
                    "gross_add_over_A1_percent": 100 * gain / baseline if baseline else None,
                    "net_change_over_A1_percent": 100 * net / baseline if baseline else None,
                    "70_percent_net_target_field_delta": target_fields,
                    "net_field_gap_to_70_percent_target": current_gap,
                    "minimum_existing_A1_loss_fields_to_recover_if_no_new_gross": minimum_loss_recovery,
                    "additional_valid_gross_fields_needed_even_if_all_existing_loss_recovered": additional_gross_needed_if_all_existing_loss_recovered,
                    "IC_EJ_article_map_targeted_loss_fields": article_map_target_loss,
                    "net_if_every_IC_EJ_loss_were_restored_percent_counterfactual": 100 * (net + article_map_target_loss) / baseline if baseline else None,
                    "remaining_net_gap_to_70_if_every_IC_EJ_loss_were_restored_fields": max(0, math.ceil(target_fields - (net + article_map_target_loss))),
                    "critical_reversal_rows": values["critical_reversal_rows"],
                }
            )

    # Equal weight per issue × viewport cell; article rows are paired opportunities,
    # not independent ProgCons outputs. Preserve gross and net as separate estimands.
    gross_rates = [row["gross_add_over_A1_percent"] for row in rows]
    net_rates = [row["net_change_over_A1_percent"] for row in rows]
    total_losses = sum(loss_by_domain.values())
    result = {
        "artifact": "known-development-nonparticipant-screen-information-gain-v1",
        "source_path": str(SOURCE.relative_to(ROOT)),
        "source_sha256": hashlib.sha256(raw).hexdigest(),
        "source_role": audit["role"],
        "known_development_only": True,
        "fresh_confirmation": False,
        "human_understanding_measured": False,
        "human_causal_effect_measured": False,
        "unit": "matched article-task field support in an instrumented screen, not human comprehension",
        "aggregation": "equal-weight mean of two known-development issues × desktop/mobile cells; repeated article pairs are within-issue opportunities, not independent ProgCons outputs",
        "formula_gross": "positive paired field support delta / matched As-Is supported fields × 100",
        "formula_net": "(positive additions - lost As-Is supported fields) / matched As-Is supported fields × 100",
        "equal_cell_mean_gross_add_over_A1_percent": sum(gross_rates) / len(gross_rates),
        "equal_cell_mean_net_change_over_A1_percent": sum(net_rates) / len(net_rates),
        "cells_at_or_above_70_percent_gross": sum(value >= 70 for value in gross_rates),
        "cell_count": len(rows),
        "cells_at_or_above_70_percent_net": sum(value >= 70 for value in net_rates),
        "total_A1_information_loss_field_pair_sum": total_losses,
        "loss_field_pair_sum_by_domain": loss_by_domain,
        "loss_share_percent_by_domain": {key: 100 * value / total_losses for key, value in loss_by_domain.items()},
        "IC_EJ_article_map_scope_only_counterfactual": "assumes every historical IC/EJ field-pair loss is restored; upper-bound scenario, not C54 measured score",
        "net_70_percent_goal_demonstrated": False,
        "issue_viewport_rows": rows,
        "limitations": [
            "Two already-reviewed development issues only; this is not new confirmation.",
            "The A1 screen is an instrumented reader, not the original publisher interface.",
            "Gross added information does not subtract normal information lost elsewhere and is not net improvement.",
            "Neither screen support nor source links establish human understanding, factual truth, or causal benefit.",
            "Comments are collected-corpus observations, not representative public opinion.",
        ],
    }
    OUTPUT.write_text(json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(result, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
