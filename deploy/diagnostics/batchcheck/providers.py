"""Current free-provider checks in isolated state, one tiny call per model."""
from __future__ import annotations

import json
import time
from datetime import UTC, datetime, timedelta

import httpx

from .common import error_details, readonly_state
from .provider_evidence import at_kst, classify, identifier, number, response_evidence
from .smoke import BatchProbeOutput, probe_options

PROVIDERS = ("openrouter", "groq", "gemini")


class CaptureHTTP:
    def __init__(self, http):
        self.http, self.last = http, None

    def get(self, *args, **kwargs):
        return self.http.get(*args, **kwargs)

    def post(self, *args, **kwargs):
        self.last = self.http.post(*args, **kwargs)
        return self.last


def history_snapshot(settings, hours):
    from progcons.llm_state import digest

    path = settings.llm_state_file.resolve()
    result = {p: {"failures": {}, "last_success": None, "app_cooldowns": []} for p in PROVIDERS}
    if not path.is_file():
        return result
    with readonly_state(path) as db:
        tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "llm_events" in tables:
            for row in db.execute("SELECT kind,at,details FROM llm_events WHERE at>=? AND kind IN "
                                  "('free_error','free_completed') ORDER BY id DESC LIMIT 10000",
                                  (time.time()-hours*3600,)):
                details = json.loads(row["details"])
                provider, model = details.get("provider"), identifier(details.get("model"))
                if provider not in result or not model:
                    continue
                item = result[provider]
                if row["kind"] == "free_completed":
                    if item["last_success"] is None:
                        item["last_success"] = {"model": model, "at_kst": at_kst(row["at"])}
                elif model not in item["failures"]:
                    item["failures"][model] = {k: details[k] for k in (
                        "reason", "http_status", "provider_error_code", "error_type") if k in details}
                    item["failures"][model]["at_kst"] = at_kst(row["at"])
                    item["failures"][model]["interpretation_from_saved_fields"] = classify(provider, {
                        "http_status": details.get("http_status"), "provider_code": details.get("provider_error_code")},
                        details.get("reason"))
        for provider in PROVIDERS:
            key = getattr(settings, provider + "_api_key")
            if not key:
                continue
            prefix = "cool:" + provider + ":" + digest(key)[:16]
            rows = db.execute("SELECT key,value FROM routing_state WHERE key=? OR key LIKE ?",
                              (prefix, prefix + ":%"))
            for row in rows:
                until = number(json.loads(row["value"]))
                if until is not None and until > time.time():
                    result[provider]["app_cooldowns"].append({
                        "model": row["key"][len(prefix)+1:] or None, "until_kst": at_kst(until),
                        "source": "local_router_policy_not_live_quota_measurement"})
    return result


def openrouter_quota(http, key):
    response = http.get("https://openrouter.ai/api/v1/key", headers={"Authorization": "Bearer " + key}, timeout=20)
    evidence = response_evidence(response)
    if response.status_code != 200:
        return {"state": classify("openrouter", evidence), "evidence": evidence}
    data = response.json().get("data", {})
    quota = data.get("free_model_daily_requests") or {}
    daily = {k: number(quota.get(k)) for k in ("used", "limit", "remaining")}
    daily = {k: v for k, v in daily.items() if v is not None}
    next_utc_day = datetime.now(UTC).replace(hour=0, minute=0, second=0, microsecond=0)+timedelta(days=1)
    return {"state": "KEY_METADATA_ACCESSIBLE", "free_model_daily_requests": daily,
            "free_daily_quota_visibility": "exposed" if daily else "not_exposed",
            "free_daily_reset_schedule_kst": at_kst(next_utc_day.timestamp()) if daily else None,
            "limit_remaining_usd": number(data.get("limit_remaining")),
            "is_free_tier": data.get("is_free_tier") if isinstance(data.get("is_free_tier"), bool) else None}


def check_providers(settings, report, *, provider="all", probe_limit=12, history_hours=24, http=None, sleep=None):
    from progcons.free_llm_router import FreeFirstRouter

    sleep = sleep or time.sleep
    selected = PROVIDERS if provider == "all" else (provider,)
    history = history_snapshot(settings, history_hours)
    isolated = settings.model_copy(update={"llm_state_file": report.path / "probe-router.sqlite3",
        "manager_agent_log_dir": report.path / "isolated-logs", "llm_paid_backup_enabled": False,
        "llm_catalog_ttl_seconds": 0})
    # This explicit synthetic diagnostic is an experiment in a separate store.
    # Never change the operations policy or enable any paid fallback here.
    from progcons.llm_state import RouterState
    from progcons.model_routing_policy import KEY, make_policy
    RouterState(isolated).set(KEY, make_policy('experiment', free_enabled=True))
    owned = http is None
    http = http or httpx.Client(timeout=20, follow_redirects=False)
    capture = CaptureHTTP(http)
    router = FreeFirstRouter(isolated, http=capture)
    results, calls = [], 0
    report.save("RUNNING", scope="free_provider_diagnostics_synthetic_input_isolated_state_no_batch_or_db_writes",
                production_state_access="read_only", probe_limit=probe_limit, history_hours=history_hours,
                limitations=["small_probe_does_not_prove_large_workload_capacity",
                             "historical_logs_without_quota_headers_cannot_reconstruct_past_remaining_quota",
                             "free_tier_operator_confirmation_is_not_billing_api_proof"])
    try:
        for name in selected:
            key = getattr(settings, name + "_api_key")
            item = {"provider": name, **history[name], "checks": [],
                    "remaining_quota_visibility": "only_if_explicitly_returned_by_provider"}
            results.append(item)
            if not key or (name == "groq" and not settings.groq_free_plan_confirmed) or (
                    name == "gemini" and not settings.gemini_unbilled_project_confirmed):
                item["state"] = "KEY_MISSING_OR_FREE_TIER_NOT_CONFIRMED"
                report.event("provider_check", **item)
                continue
            if name == "groq" and key.startswith("xai-"):
                item["state"] = "XAI_KEY_CONFIGURED_FOR_GROQ_WRONG_PROVIDER"
                report.event("provider_check", **item)
                continue
            stop = False
            if name == "openrouter":
                try:
                    item["key_quota"] = openrouter_quota(http, key)
                    remaining = item["key_quota"].get("free_model_daily_requests", {}).get("remaining")
                    stop = remaining is not None and remaining <= 0
                    if stop:
                        item["state"] = "DAILY_FREE_REQUEST_QUOTA_EXHAUSTED_NO_PROBE"
                    elif item["key_quota"]["state"] != "KEY_METADATA_ACCESSIBLE":
                        stop = True
                        item["state"] = "KEY_METADATA_FAILED_REQUIRES_REVIEW"
                except Exception as exc:  # noqa: BLE001 - safe diagnostics only
                    item.update(state="KEY_METADATA_QUERY_FAILED", error=error_details(exc))
                    stop = True
            if stop:
                report.event("provider_check", **item)
                continue
            models = router.catalog(name)
            item["verified_free_app_models"] = models
            item["catalog_diagnostics"] = [
                {"kind": e["kind"], **{k: e["details"][k] for k in ("reason", "http_status", "provider_error_code")
                                      if k in e["details"]}}
                for e in router.state.summary()["recent_events"]
                if e["details"].get("provider") == name and e["kind"] in {"catalog_unverified", "provider_skipped"}]
            item["state"] = "CATALOG_CHECKED" if models else "NO_VERIFIED_FREE_APP_MODELS_OR_CATALOG_FAILED"
            candidates = list(item["failures"])
            if item["last_success"] and item["last_success"]["model"] not in candidates:
                candidates.append(item["last_success"]["model"])
            if not candidates:
                candidates = models[:1]
            blocked = False
            for model in candidates:
                check = {"model": model}
                item["checks"].append(check)
                if model not in models:
                    check["state"] = "NOT_IN_CURRENT_VERIFIED_FREE_APP_CATALOG_NO_INFERENCE"
                elif blocked:
                    check["state"] = "DEFERRED_AFTER_PROVIDER_LIMIT_OR_ACCESS_ERROR"
                elif calls >= probe_limit:
                    check["state"] = "NOT_TESTED_PROBE_LIMIT_REACHED"
                else:
                    if calls:
                        sleep(2.1)
                    capture.last = None
                    calls += 1
                    report.event("provider_probe_started", provider=name, model=model, inference_call=calls)
                    options = {**probe_options(), "max_output_tokens": 512}
                    try:
                        response = router._call(name, model, options, timeout=20)
                        diagnostics = {}
                        result = router._validate(response, BatchProbeOutput, options, diagnostics)
                        if result.ram_gb != 8 or result.os != "Ubuntu":
                            raise RuntimeError("synthetic_probe_value_mismatch")
                        check.update(state="CALLABLE_FOR_SMALL_STRUCTURED_REQUEST", evidence=response_evidence(capture.last))
                        check["usage"] = {k: v for k, v in (response.get("usage") or {}).items()
                                          if k in {"input_tokens", "output_tokens", "total_tokens"} and number(v) is not None}
                    except Exception as exc:  # noqa: BLE001 - no raw bodies or source inputs
                        evidence = response_evidence(getattr(exc, "response", None) if
                                                     getattr(exc, "response", None) is not None else capture.last)
                        reason = getattr(exc, "reason", type(exc).__name__)
                        check.update(state=classify(name, evidence, reason), evidence=evidence,
                                     error=error_details(exc))
                        blocked = evidence.get("http_status") in {401, 402, 403, 429}
                report.event("provider_probe_result", provider=name, **check)
                report.save("RUNNING", providers=results, inference_calls=calls)
            item["callable_models"] = [c["model"] for c in item["checks"]
                                       if c["state"] == "CALLABLE_FOR_SMALL_STRUCTURED_REQUEST"]
            if name == 'openrouter' and item['checks']:
                item['key_quota_before_probe'] = item['key_quota']
                try:
                    item['key_quota'] = openrouter_quota(http, key)
                except Exception as exc:  # noqa: BLE001 - do not clear cooldown on stale quota evidence
                    item['key_quota'] = {'state': 'POST_PROBE_METADATA_QUERY_FAILED', 'error': error_details(exc)}
            report.event("provider_check_finished", provider=name, callable_models=item["callable_models"],
                         local_cooldowns_preserved=True)
        states = [check["state"] for item in results for check in item["checks"]]
        quota_unavailable = any(item['provider'] == 'openrouter' and (
            item.get('key_quota', {}).get('state') != 'KEY_METADATA_ACCESSIBLE'
            or item.get('key_quota', {}).get('free_model_daily_requests', {}).get('remaining', 1) <= 0)
            for item in results)
        status = "PASS" if states and all(s == "CALLABLE_FOR_SMALL_STRUCTURED_REQUEST" for s in states) and all(
            item.get("callable_models") for item in results) and not quota_unavailable else "WAIT"
        report.save(status, providers=results, inference_calls=calls,
                    reason="all_selected_probes_callable" if status == "PASS" else "provider_findings_require_review")
        report.event("provider_checks_finished", status=status, inference_calls=calls,
                     report=str(report.path / "report.json"))
        return status
    finally:
        router.close()
        if owned:
            http.close()
