#!/usr/bin/env python3
"""Score frozen screen-level atom mappings; never infer participant outcomes.

Input is the two blank v2 CSV templates. This reports information-provision
proxies only. It does not produce a 70% reader-utility verdict.
"""
from __future__ import annotations

import argparse
import csv
import json
from collections import defaultdict
from pathlib import Path

VISIBLE = {"default", "one_action"}
STATES = VISIBLE | {"source_only", "withheld_or_expired", "not_displayed", "unknown", "misrepresented"}
QUALITY_FIELDS = ("meaning_correct", "attribution_correct", "condition_complete", "certainty_correct")
UNIT_TYPES = {
    "normal_fact", "background", "claim", "evidence", "condition", "counterargument",
    "uncertainty", "valid_reason", "minority_reason", "comment_attack", "comment_off_topic",
    "comment_ambiguous", "comment_scope_overreach", "keyword_context", "graph_relation",
    "mixed_unresolved", "other", "unspecified",
}
SOURCE_TYPES = {"article", "comment", "keyword", "graph", "other", "unspecified"}


def _rows(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8-sig", newline="") as stream:
        return list(csv.DictReader(stream))


def _bool(value: str, *, field: str, row_number: int) -> bool | None:
    value = (value or "").strip().lower()
    if value in {"true", "1", "yes"}:
        return True
    if value in {"false", "0", "no"}:
        return False
    if value in {"", "null", "unknown"}:
        return None
    raise ValueError(f"row {row_number}: invalid {field}={value!r}")


def _status(value: str, *, row_number: int) -> str:
    value = (value or "").strip()
    if value not in STATES:
        raise ValueError(f"row {row_number}: invalid visibility_status={value!r}")
    return value


def _nullable_ratio(numerator: float, denominator: float) -> float | None:
    return numerator / denominator if denominator else None


def _new_stratum() -> dict:
    return {
        "registry_atom_count": 0,
        "total_registry_weight": 0.0,
        "paired_known_atom_count": 0,
        "paired_known_weight": 0.0,
        "unknown_pair_atom_count": 0,
        "unknown_pair_weight": 0.0,
        "a1_correct_atom_count": 0,
        "a1_correct_weight": 0.0,
        "p_correct_atom_count": 0,
        "p_correct_weight": 0.0,
        "retained_atom_count": 0,
        "retained_weight": 0.0,
        "added_atom_count": 0,
        "added_weight": 0.0,
        "a1_known_absent_atom_count": 0,
        "a1_known_absent_weight": 0.0,
        "a1_claim_count": 0,
        "p_claim_count": 0,
        "p_correct_claim_count": 0,
        "p_visibility_weight_by_state": {state: 0.0 for state in sorted(STATES)},
    }


def _finish_stratum(stats: dict) -> dict:
    a1_coverage = _nullable_ratio(stats["a1_correct_weight"], stats["paired_known_weight"])
    p_coverage = _nullable_ratio(stats["p_correct_weight"], stats["paired_known_weight"])
    return {
        **stats,
        "a1_weighted_coverage": a1_coverage,
        "p_weighted_coverage": p_coverage,
        "absolute_coverage_change": (p_coverage - a1_coverage
                                     if p_coverage is not None and a1_coverage is not None else None),
        "relative_coverage_change": (_nullable_ratio(p_coverage - a1_coverage, a1_coverage)
                                     if p_coverage is not None and a1_coverage is not None else None),
        "p_claim_source_precision": _nullable_ratio(stats["p_correct_claim_count"],
                                                     stats["p_claim_count"]),
        "a1_information_retention": _nullable_ratio(stats["retained_weight"],
                                                     stats["a1_correct_weight"]),
        "incremental_discovery_rate": _nullable_ratio(stats["added_weight"],
                                                       stats["a1_known_absent_weight"]),
    }


def score(atom_path: Path, mapping_path: Path) -> dict:
    atom_rows = _rows(atom_path)
    mapping_rows = _rows(mapping_path)
    if not atom_rows:
        raise ValueError("atom registry has no rows; empty collection is not a passing result")
    atoms: dict[tuple[str, str], dict] = {}
    issue_weights: dict[str, float] = defaultdict(float)
    for line, row in enumerate(atom_rows, 2):
        issue, atom = row.get("issue_id", "").strip(), row.get("atom_id", "").strip()
        if not issue or not atom:
            raise ValueError(f"atom row {line}: issue_id and atom_id are required")
        key = (issue, atom)
        if key in atoms:
            raise ValueError(f"atom row {line}: duplicate atom {key}")
        try:
            weight = float(row.get("importance_weight", ""))
        except ValueError as error:
            raise ValueError(f"atom row {line}: importance_weight must be numeric") from error
        if weight <= 0:
            raise ValueError(f"atom row {line}: importance_weight must be > 0")
        unit_types = [value.strip() for value in row.get("unit_type", "").split(";")
                      if value.strip()]
        if len(set(unit_types)) != len(unit_types):
            raise ValueError(f"atom row {line}: unit_type labels must be unique")
        unknown_unit_types = set(unit_types) - UNIT_TYPES
        if unknown_unit_types:
            raise ValueError(f"atom row {line}: unknown unit_type labels {sorted(unknown_unit_types)}")
        source_type = row.get("source_type", "").strip() or "unspecified"
        if source_type not in SOURCE_TYPES:
            raise ValueError(f"atom row {line}: unknown source_type {source_type!r}")
        atoms[key] = {
            "weight": weight,
            "critical": _bool(row.get("critical", ""), field="critical", row_number=line),
            "unit_type": unit_types or ["unspecified"],
            "source_type": source_type,
            "evidence_type": row.get("evidence_type", "").strip() or "unspecified",
        }
        issue_weights[issue] += weight

    maps: dict[tuple[str, str, str], dict] = {}
    for line, row in enumerate(mapping_rows, 2):
        issue, atom = row.get("issue_id", "").strip(), row.get("atom_id", "").strip()
        condition = row.get("condition_id", "").strip()
        if (issue, atom) not in atoms:
            raise ValueError(f"mapping row {line}: atom {(issue, atom)} is absent from registry")
        if not condition:
            raise ValueError(f"mapping row {line}: condition_id is required")
        key = (issue, atom, condition)
        if key in maps:
            raise ValueError(f"mapping row {line}: duplicate atom/condition {key}")
        status = _status(row.get("visibility_status", ""), row_number=line)
        values = {field: _bool(row.get(field, ""), field=field, row_number=line)
                  for field in (*QUALITY_FIELDS, "claim_present", "source_reachable")}
        maps[key] = {"status": status, **values,
                     "misrepresentation_type": row.get("misrepresentation_type", "").strip()}

    comparisons = []
    for issue in sorted(issue_weights):
        issue_conditions = {condition for (row_issue, _, condition) in maps if row_issue == issue}
        products = [condition for condition in issue_conditions if condition == "P"]
        article_conditions = sorted(condition for condition in issue_conditions
                                    if condition.startswith("A1:"))
        if len(products) != 1 or products[0] != "P":
            raise ValueError(f"issue {issue}: exactly one condition_id=P is required")
        if not article_conditions:
            raise ValueError(f"issue {issue}: at least one A1:<article_id> condition is required")
        for a1 in article_conditions:
            p_correct_weight = a1_correct_weight = retained_weight = added_weight = 0.0
            paired_known_weight = a1_known_absent_weight = 0.0
            a1_claims = p_claims = p_correct_claims = 0
            state_weights = {state: 0.0 for state in sorted(STATES)}
            critical_losses = []
            unknown_pair_weight = 0.0
            strata = {field: defaultdict(_new_stratum)
                      for field in ("unit_type", "source_type", "evidence_type")}
            for (row_issue, atom_id), atom in atoms.items():
                if row_issue != issue:
                    continue
                weight = atom["weight"]
                a = maps.get((issue, atom_id, a1))
                p = maps.get((issue, atom_id, "P"))
                a_state = a["status"] if a else "unknown"
                p_state = p["status"] if p else "unknown"
                state_weights[p_state] += weight
                atom_strata = [(field, label) for field in strata
                               for label in (atom[field] if field == "unit_type" else [atom[field]])]
                for field, label in atom_strata:
                    strata[field][label]["registry_atom_count"] += 1
                    strata[field][label]["total_registry_weight"] += weight
                    strata[field][label]["p_visibility_weight_by_state"][p_state] += weight
                a_correct = bool(a and a_state in VISIBLE
                                 and all(a[field] is True for field in QUALITY_FIELDS))
                p_correct = bool(p and p_state in VISIBLE
                                 and all(p[field] is True for field in QUALITY_FIELDS))
                if not a or not p or a_state == "unknown" or p_state == "unknown":
                    unknown_pair_weight += weight
                    for field, label in atom_strata:
                        strata[field][label]["unknown_pair_atom_count"] += 1
                        strata[field][label]["unknown_pair_weight"] += weight
                    continue
                paired_known_weight += weight
                for field, label in atom_strata:
                    strata[field][label]["paired_known_atom_count"] += 1
                    strata[field][label]["paired_known_weight"] += weight
                if a_correct:
                    a1_correct_weight += weight
                    for field, label in atom_strata:
                        strata[field][label]["a1_correct_atom_count"] += 1
                        strata[field][label]["a1_correct_weight"] += weight
                else:
                    a1_known_absent_weight += weight
                    for field, label in atom_strata:
                        strata[field][label]["a1_known_absent_atom_count"] += 1
                        strata[field][label]["a1_known_absent_weight"] += weight
                if p_correct:
                    p_correct_weight += weight
                    for field, label in atom_strata:
                        strata[field][label]["p_correct_atom_count"] += 1
                        strata[field][label]["p_correct_weight"] += weight
                if a_correct and p_correct:
                    retained_weight += weight
                    for field, label in atom_strata:
                        strata[field][label]["retained_atom_count"] += 1
                        strata[field][label]["retained_weight"] += weight
                if p_correct and not a_correct:
                    added_weight += weight
                    for field, label in atom_strata:
                        strata[field][label]["added_atom_count"] += 1
                        strata[field][label]["added_weight"] += weight
                if p and p["claim_present"] is True:
                    p_claims += 1
                    for field, label in atom_strata:
                        strata[field][label]["p_claim_count"] += 1
                    if all(p[field] is True for field in QUALITY_FIELDS):
                        p_correct_claims += 1
                        for field, label in atom_strata:
                            strata[field][label]["p_correct_claim_count"] += 1
                if a and a["claim_present"] is True:
                    a1_claims += 1
                    for field, label in atom_strata:
                        strata[field][label]["a1_claim_count"] += 1
                if atom["critical"] is True and a_correct and not p_correct:
                    critical_losses.append(atom_id)
            a1_recall = _nullable_ratio(a1_correct_weight, paired_known_weight)
            p_recall = _nullable_ratio(p_correct_weight, paired_known_weight)
            comparisons.append({
                "issue_id": issue,
                "a1_condition": a1,
                "product_condition": "P",
                "measure_type": "screen_level_information_provision_proxy",
                "issue_atom_weight": issue_weights[issue],
                "paired_known_atom_weight": paired_known_weight,
                "unknown_pair_atom_weight": unknown_pair_weight,
                "a1_correct_weight": a1_correct_weight,
                "p_correct_weight": p_correct_weight,
                "a1_weighted_coverage": a1_recall,
                "p_weighted_coverage": p_recall,
                "absolute_coverage_change": (p_recall-a1_recall
                                             if p_recall is not None and a1_recall is not None else None),
                "relative_coverage_change": (_nullable_ratio(p_recall-a1_recall, a1_recall)
                                             if p_recall is not None and a1_recall is not None else None),
                "a1_claim_count": a1_claims,
                "p_claim_count": p_claims,
                "p_claim_source_precision": _nullable_ratio(p_correct_claims, p_claims),
                "a1_information_retention": _nullable_ratio(retained_weight, a1_correct_weight),
                "incremental_discovery_rate": _nullable_ratio(added_weight, a1_known_absent_weight),
                "p_visibility_weight_by_state": state_weights,
                "strata_by_unit_type": {key: _finish_stratum(value)
                                         for key, value in sorted(strata["unit_type"].items())},
                "strata_by_source_type": {key: _finish_stratum(value)
                                          for key, value in sorted(strata["source_type"].items())},
                "strata_by_evidence_type": {key: _finish_stratum(value)
                                            for key, value in sorted(strata["evidence_type"].items())},
                "critical_a1_atoms_missing_or_wrong_in_p": critical_losses,
                "participant_outcome": None,
                "utility_70_percent_verdict": None,
            })
    return {"protocol": "utility-evaluation-v2-screen-proxy-v1",
            "status": "computed_screen_proxy_only",
            "participant_outcomes_measured": False,
            "utility_70_percent_verdict": None,
            "comparisons": comparisons}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--atoms", type=Path, required=True)
    parser.add_argument("--mapping", type=Path, required=True)
    parser.add_argument("--output", type=Path, help="JSON output path; stdout if omitted")
    args = parser.parse_args()
    result = score(args.atoms, args.mapping)
    rendered = json.dumps(result, ensure_ascii=False, indent=2)
    if args.output:
        with args.output.open("x", encoding="utf-8") as stream:
            stream.write(rendered + "\n")
    else:
        print(rendered)


if __name__ == "__main__":
    main()
