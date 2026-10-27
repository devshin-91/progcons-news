"""Read existing Batch state/results without harvesting into the production DB."""
from __future__ import annotations

import json
from collections import Counter

from .common import MODEL, TERMINAL, batch_info, error_details, field, readonly_state


def read_local(path, limit, *, group_ids=None):
    with readonly_state(path) as db:
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if group_ids is None:
            groups = [dict(r) for r in db.execute(
                "SELECT id,status,batch_id,updated,error FROM llm_batches ORDER BY updated DESC LIMIT ?",
                (limit,))]
        else:
            group_ids = list(dict.fromkeys(group_ids))
            if not group_ids or len(group_ids) > 100:
                raise RuntimeError("invalid_selected_batch_groups")
            groups = [dict(r) for r in db.execute(
                "SELECT id,status,batch_id,updated,error FROM llm_batches WHERE id IN ("
                + ",".join("?" for _ in group_ids) + ") ORDER BY updated DESC", group_ids)]
            if {row["id"] for row in groups} != set(group_ids):
                raise RuntimeError("selected_batch_group_missing")
        statuses = dict(db.execute("SELECT status,count(*) FROM llm_requests GROUP BY status"))
        total_groups = db.execute("SELECT count(*) FROM llm_batches").fetchone()[0]
        for group in groups:
            if "llm_request_meta" in tables:
                rows = db.execute(
                    "SELECT r.key,r.status,coalesce(m.schema_name,"
                    "json_extract(r.options,'$.text.format.name')) AS schema_name "
                    "FROM llm_requests r LEFT JOIN llm_request_meta m ON m.key=r.key "
                    "WHERE r.group_id=?", (group["id"],))
            else:
                rows = db.execute(
                    "SELECT key,status,json_extract(options,'$.text.format.name') AS schema_name "
                    "FROM llm_requests WHERE group_id=?", (group["id"],))
            group["requests"] = {row["key"]: dict(row) for row in rows}
    return {"request_statuses": statuses, "total_groups": total_groups, "groups": groups}


def schema_registry():
    from pydantic import BaseModel

    from progcons import analysis_schemas

    return {name: value for name, value in vars(analysis_schemas).items()
            if isinstance(value, type) and issubclass(value, BaseModel)}


def file_text(client, file_id, max_bytes):
    metadata = client.files.retrieve(file_id)
    if field(metadata, "bytes", 0) > max_bytes:
        raise RuntimeError("result_file_over_audit_size_limit")
    content = client.files.content(file_id)
    text = field(content, "text", "")
    text = text() if callable(text) else text
    if len(text.encode("utf-8")) > max_bytes:
        raise RuntimeError("result_file_over_audit_size_limit")
    return text


def check_results(client, batch, expected, schemas, max_bytes):
    """Match custom_id, completion and schema; never persist raw output text."""
    from progcons.gpt_client import _response_result

    counts = Counter()
    seen, issues, rows = set(), [], []
    for kind in ("output_file_id", "error_file_id"):
        file_id = field(batch, kind)
        if not file_id:
            continue
        for line in file_text(client, file_id, max_bytes).splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            key = row.get("custom_id")
            detail = {"request_key": key, "schema": expected.get(key, {}).get("schema_name")}
            if key not in expected or key in seen:
                issues.append({**detail, "reason": "unexpected_or_duplicate_custom_id"})
                continue
            seen.add(key)
            response = row.get("response") or {}
            body = response.get("body") or {}
            error = row.get("error") or body.get("error") or {}
            if response.get("status_code") != 200 or error:
                issues.append({**detail, "reason": "remote_request_failed",
                               "http_status": response.get("status_code"),
                               "provider_code": error.get("code")})
                counts["remote_failed"] += 1
                continue
            actual_model = body.get("model")
            if actual_model and not (actual_model == MODEL or actual_model.startswith(MODEL + "-")):
                issues.append({**detail, "reason": "unexpected_response_model", "model": actual_model})
                continue
            schema = schemas.get(detail["schema"])
            if schema is None:
                issues.append({**detail, "reason": "schema_identity_unavailable"})
                continue
            try:
                diagnostics = {}
                _response_result(body, schema, diagnostics)
                counts["schema_valid"] += 1
                counts["needs_app_harvest"] += expected[key]["status"] != "completed"
                rows.append({**detail, "status": "PASS", "usage": diagnostics.get("usage")})
            except Exception as exc:  # noqa: BLE001 - record safe validation identity only
                issues.append({**detail, **error_details(exc)})
    missing = set(expected) - seen
    if missing:
        issues.append({"reason": "terminal_batch_missing_results", "count": len(missing),
                       "request_keys": sorted(missing)})
    return {"counts": dict(counts), "issues": issues, "requests": rows}


def audit(settings, client, report, *, limit=20, max_bytes=25_000_000):
    snapshot = read_local(settings.llm_state_file, limit)
    registry = schema_registry()
    report.event("local_snapshot", request_statuses=snapshot["request_statuses"],
                 total_groups=snapshot["total_groups"], selected_groups=len(snapshot["groups"]))
    results = []
    for local in snapshot["groups"]:
        item = {"group_id": local["id"], "local_status": local["status"],
                "local_requests": dict(Counter(r["status"] for r in local["requests"].values()))}
        try:
            if not local["batch_id"]:
                item.update(status="WAIT", reason="no_remote_id_do_not_resubmit_ambiguous_work")
            else:
                remote = client.batches.retrieve(local["batch_id"])
                item.update(batch_info(remote))
                issues = []
                if not local["requests"]:
                    issues.append({"reason": "local_request_identity_unavailable"})
                if item["endpoint"] != "/v1/responses":
                    issues.append({"reason": "unexpected_endpoint"})
                if item["counts"]["total"] != len(local["requests"]):
                    issues.append({"reason": "remote_local_request_count_mismatch",
                                   "local_count": len(local["requests"])})
                if item["remote_status"] in TERMINAL:
                    checked = check_results(client, remote, local["requests"], registry, max_bytes)
                    issues.extend(checked.pop("issues"))
                    if checked["counts"].get("schema_valid", 0) != item["counts"]["completed"]:
                        issues.append({"reason": "remote_success_count_does_not_match_validated_results"})
                    if checked["counts"].get("remote_failed", 0) != item["counts"]["failed"]:
                        issues.append({"reason": "remote_failure_count_does_not_match_error_results"})
                    item["verification"] = checked
                    if item["remote_status"] != "completed":
                        errors = field(field(remote, "errors", {}), "data", []) or []
                        issues.append({"reason": "remote_terminal_not_completed",
                                       "provider_codes": [field(e, "code") for e in errors]})
                    item["status"] = "FAIL" if issues else "PASS"
                else:
                    item["status"] = "FAIL" if issues else "WAIT"
                item["issues"] = issues
        except Exception as exc:  # noqa: BLE001 - continue auditing other batches
            item.update(status="FAIL", error=error_details(exc))
        results.append(item)
        report.event("batch_audited", **{key: value for key, value in item.items()
                                       if key not in {"verification"}})
    status = ("FAIL" if any(r["status"] == "FAIL" for r in results) else
              "WAIT" if not results or any(r["status"] == "WAIT" for r in results) else "PASS")
    report.save(status, batches=results, local_request_statuses=snapshot["request_statuses"],
                total_local_groups=snapshot["total_groups"],
                scope="read_only_existing_batches_schema_check_no_app_resume_or_new_inference")
    return status
