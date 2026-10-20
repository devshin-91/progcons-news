"""Apply only the requested agent settings, preserving other .env values."""
from __future__ import annotations

import argparse
import getpass
import re
from pathlib import Path

VALUES = {
    "OPENAI_EXTRACT_MODEL": "gpt-6-luna", "OPENAI_SYNTHESIS_MODEL": "gpt-6-luna",
    "OPENAI_VERIFY_MODEL": "gpt-6-luna", "OPENAI_STANCE_MODEL": "gpt-6-luna",
    "OPENAI_COMMENT_MODEL": "gpt-6-luna", "MANAGER_MODEL": "gpt-6-sol",
    "MANAGER_REASONING_EFFORT": "medium", "AGENT_SEARCH_MODEL": "gpt-6-luna",
    "AGENT_SEARCH_REASONING_EFFORT": "medium", "CATEGORY_AGENTS_ENABLED": "true",
    "CATEGORY_AGENT_WORKERS": "7", "CATEGORY_AGENT_TIMEOUT_MINUTES": "165",
    "MANAGER_CYCLE_HOURS": "6", "CATEGORY_AGENT_EXECUTION_MODE": "rolling_two", "AGENT_SEARCH_MAX_TOOL_CALLS": "2",
    "MANAGER_FIXED_BRIEFING_SCHEDULE": "true",
    "CATEGORY_COLLECTION_WORKERS": "2", "COLLECTION_PROVIDER_INTERVAL_SECONDS": "0.25",
    "OPENAI_MAX_CONCURRENT_REQUESTS": "2",
    "OPENAI_COMMENT_REQUEST_BATCH_SIZE": "10",
    "AGENT_WEB_SEARCH_ENABLED": "true", "AGENT_MAX_EXTRA_QUERIES": "3",
    "AGENT_SEARCH_TIMEOUT_SECONDS": "120", "REQUIRE_BOTH_PERSPECTIVES": "false",
    "OPINION_PROMPT_VERSION": "opinion-analysis-v5-korean-context",
    "MIN_COMMENTS_BY_CATEGORY": '{"culture":0,"sports":0,"tech_science":0}',
}


def update_env(text: str, values: dict[str, str]) -> str:
    lines = text.splitlines()
    seen = set()
    output = []
    for line in lines:
        match = re.match(r"^\s*(?:export\s+)?([A-Z][A-Z0-9_]*)\s*=", line)
        key = match.group(1) if match else None
        if key in values:
            # Remove duplicate assignments for these exact keys only.
            if key not in seen:
                output.append(f"{key}={values[key]}")
            seen.add(key)
        else:
            output.append(line)
    output.extend(f"{key}={value}" for key, value in values.items() if key not in seen)
    return "\n".join(output) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--env-file", type=Path, default=Path(__file__).resolve().parents[1] / ".env")
    parser.add_argument("--write", action="store_true")
    parser.add_argument("--runtime-only", action="store_true", help="수집 병렬 수·분석 순서·주기·예산·API 동시 호출·댓글 배치만 변경")
    parser.add_argument("--briefing-schedule-only", action="store_true", help="6시간 간격·03/09/15/21 시작·정시 주요 이슈 공개만 변경")
    parser.add_argument("--set-admin-password", action="store_true")
    args = parser.parse_args()
    if args.runtime_only and args.briefing_schedule_only:
        parser.error("--runtime-only와 --briefing-schedule-only는 함께 사용할 수 없습니다.")
    if not args.env_file.is_file():
        parser.error("기존 .env 파일을 찾을 수 없습니다. .env.example에서 새 설정을 준비하세요.")
    values = dict(VALUES)
    if args.runtime_only:
        keys = {"CATEGORY_AGENTS_ENABLED", "CATEGORY_AGENT_EXECUTION_MODE", "CATEGORY_AGENT_TIMEOUT_MINUTES",
                "MANAGER_CYCLE_HOURS", "MANAGER_FIXED_BRIEFING_SCHEDULE", "OPENAI_COMMENT_REQUEST_BATCH_SIZE", "CATEGORY_COLLECTION_WORKERS",
                "COLLECTION_PROVIDER_INTERVAL_SECONDS", "OPENAI_MAX_CONCURRENT_REQUESTS"}
        values = {key: value for key, value in values.items() if key in keys}
    if args.briefing_schedule_only:
        values = {key: VALUES[key] for key in ("MANAGER_CYCLE_HOURS", "MANAGER_FIXED_BRIEFING_SCHEDULE")}
    if args.set_admin_password:
        password = getpass.getpass("새 운영자 비밀번호: ")
        if len(password) < 12:
            parser.error("운영자 비밀번호는 12자 이상으로 입력하세요.")
        values["ADMIN_PASSWORD"] = '"' + password.replace("\\", "\\\\").replace('"', '\\"') + '"'
    text = args.env_file.read_text(encoding="utf-8-sig")
    updated = update_env(text, values)
    if args.write:
        # Accumulated settings are backed up; never print their values or a password.
        backup = args.env_file.with_name(args.env_file.name + ".before-category-agents")
        if not backup.exists():
            backup.write_text(text, encoding="utf-8")
            backup.chmod(0o600)
        temporary = args.env_file.with_name(args.env_file.name + ".category-agents.tmp")
        temporary.write_text(updated, encoding="utf-8")
        temporary.chmod(0o600)
        temporary.replace(args.env_file)
        print("분야별 Agent 설정 적용 완료. DB·API 키·연구 설정은 보존했습니다.")
    else:
        print("적용할 설정 키: " + ", ".join(values))
        print("실제 적용: --write (운영자 비밀번호 입력: --set-admin-password)")


if __name__ == "__main__":
    main()
