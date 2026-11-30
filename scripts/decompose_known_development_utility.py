#!/usr/bin/env python3
"""Decompose a preserved known-development As-Is→To-Be utility result.

Gross gains explain useful additions; signed losses and net change remain
separate. This script never upgrades development data to confirmation or
participant outcomes.
"""
from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path


def _load(path: Path) -> tuple[dict, str]:
    raw = path.read_bytes()
    return json.loads(raw), hashlib.sha256(raw).hexdigest()


def _decompose(summary: dict) -> dict:
    baseline = float(summary["equal_issue_asis"])
    to_be = float(summary["equal_issue_tobe"])
    gross_gain = float(summary["gross_gains"])
    gross_loss_signed = float(summary["gross_losses_signed"])
    net = float(summary["net_delta"])
    if abs((gross_gain + gross_loss_signed) - net) > 1e-7:
        raise ValueError("gross gain/loss do not reconcile to the reported net delta")
    return {
        "as_is_score": baseline,
        "to_be_score": to_be,
        "legacy_scale_score_needed_for_70_percent_net_change": baseline * 1.7 if baseline else None,
        "legacy_scale_points_remaining_to_70_percent_net_change": (
            baseline * 1.7 - to_be if baseline else None
        ),
        "gross_gain_points": gross_gain,
        "gross_loss_points_signed": gross_loss_signed,
        "net_change_points": net,
        "gross_gain_over_as_is_percent": gross_gain / baseline * 100 if baseline else None,
        "gross_loss_over_as_is_percent_signed": gross_loss_signed / baseline * 100 if baseline else None,
        "net_relative_change_percent": net / baseline * 100 if baseline else None,
        "interpretation": (
            "gross gain is a separate contribution decomposition; only net relative change "
            "is comparable to the 70% net-improvement target"
        ),
        "issue_results": summary.get("issue_results", []),
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--result", type=Path, required=True)
    parser.add_argument("--sensitivity", type=Path)
    args = parser.parse_args()
    result, result_hash = _load(args.result)
    if not result.get("known_development_only") or result.get("fresh_confirmation"):
        raise ValueError("input must be explicitly marked known-development, not confirmation")
    output = {
        "artifact": "known-development-gain-loss-decomposition-v1",
        "fresh_confirmation": False,
        "human_understanding_measured": bool(result.get("human_understanding_measured")),
        "source_result_sha256": result_hash,
        "source_role": result.get("role"),
        "primary_comparison": result.get("primary_comparison"),
        "strict_task_decomposition": {
            row["viewport"]: _decompose(row) for row in result["viewport_summary"]
        },
    }
    if args.sensitivity:
        sensitivity, sensitivity_hash = _load(args.sensitivity)
        output["sensitivity_result_sha256"] = sensitivity_hash
        output["field_equal_sensitivity_decomposition"] = {
            row["viewport"]: _decompose({
                "equal_issue_asis": row["AsIs"],
                "equal_issue_tobe": row["ToBe"],
                "gross_gains": row["gain"],
                "gross_losses_signed": row["loss_signed"],
                "net_delta": row["net"],
                "issue_results": row.get("issue_results", []),
            }) for row in sensitivity["field_equal_summary"]
        }
        output["sensitivity_is_posthoc_known_development"] = True
    print(json.dumps(output, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
