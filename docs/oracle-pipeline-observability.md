# Oracle 무료 우선 탐색과 분석 모니터

`LLM_ROUTING_MODE=free_first_batch`에서 탐색과 분석은 다음처럼 동작합니다.

- 탐색: 설정된 RSS/Google News RSS/NAVER API에서 시각이 확인된 후보를 가져와 OpenRouter → Groq → Gemini 무료 모델로 이슈와 후속 검색어를 고릅니다. 모델은 후보 ID만 선택하며 URL·발행시각은 수집 결과에서 붙입니다. 분야당 최대 20개 후보, 최대 5개 이슈를 사용합니다. 탐색 예산의 1/3은 후보 수집, 나머지는 무료 추론에 배정합니다.
- 무료 후보 탐색이 불가능하면 `search.status=fallback`과 구체적인 `reason`, 소스별 진단을 남기고 설정 검색어로 수집합니다. 비동기 결과를 재개하는 소비자가 없는 탐색 요청은 유료 Batch에 넣지 않습니다. `AGENT_WEB_SEARCH_ENABLED=false`는 이 탐색 전체를 생략합니다.
- 기사·댓글 분석의 무료 모델 → Luna Batch → 설정된 유료 비상 백업 순서는 유지합니다. 기존 요청 키와 대기 중인 Batch를 유지하며 새 Manager 회차를 자동 실행하지 않습니다.

## Oracle에서 상태 확인

```bash
cd /home/ubuntu/progcons-news-cloud
venv/bin/python deploy/scripts/monitor_cloud_pipeline.py
```

30초마다 현재 토픽 작업, 분석 단계, 요청 상태·변경 시각, 릴리스 준비·게시 상태, Batch 마지막 조회·완료·실패 건수, 공급자 시도와 오류 코드를 표시합니다. Ctrl+C로 끝납니다. 조회는 원격 API나 분석을 호출하지 않습니다. JSON 스냅샷은 아래처럼 저장합니다.

```bash
venv/bin/python deploy/scripts/monitor_cloud_pipeline.py --once --json > logs/cloud-pipeline-status.json
```

원격 Batch 상태의 수집은 기존 `progcons-cloud-batch.timer`가 담당합니다. 패치 적용 이전에는 원격 건수를 저장하지 않았으므로 첫 정상 회수 tick 전에는 `아직 기록 없음`으로 표시됩니다. 원격 `in_progress`와 성공 0건만으로 정지 여부나 정확한 종료 시각을 알 수 없습니다. 마지막 조회 시각이 계속 갱신되는지, 조회 오류가 있는지 함께 봅니다.

## 기록의 위치와 의미

- PostgreSQL의 `ManagerCycle.report_json`, `CategoryAgentRun.report_json`은 실행 당시 보고서입니다. 이전 회차의 잘못된 키 경고는 역사 기록으로 남습니다. 새 회차부터 무료 탐색을 키 미설정 오류로 기록하지 않습니다.
- 대시보드의 `현재 분석`과 토픽 작업은 `AnalysisJob`에서 매번 조회합니다. Agent 프로세스가 끝난 뒤에도 Batch 대기·재개·실패 상태를 볼 수 있습니다. 보호된 기존 운영 대시보드 접근 방식을 유지합니다.
- worker 전용 `LLM_STATE_FILE`의 `llm_request_meta`는 스키마·모델·작업 식별자를 보존합니다. 완료 후 `options=NULL`은 정상입니다. 이미 입력이 지워진 오래된 요청의 단계는 복구할 수 없어 `unknown_legacy`로 표시합니다.
- 같은 파일의 `llm_events`에 무료 시도·쿨다운·자격 확인 실패·HTTP 상태·공급자 오류 코드·요청 ID·오류 스택 위치와 Batch 수거 이벤트를 저장합니다. 원문 프롬프트, 응답 본문, 인증 헤더는 이 진단에 저장하지 않습니다. 무료 추론의 사용량은 기존 `logs/api_usage`에도 남습니다.
- 개별 Agent의 전체 예외 traceback은 기존 `logs/agents/<category>/cycle-<id>.log`에 남습니다. 모니터의 최근 이벤트는 60건이며, 이전 상세는 SQLite에 보존됩니다.

특정 요청의 모든 이벤트를 조회하려면 worker 환경에서 아래를 실행합니다. `REQUEST_KEY`는 모니터에 표시된 요청 키입니다.

```bash
REQUEST_KEY=여기에_요청_키 venv/bin/python - <<'PY'
import json, os, sqlite3
from pathlib import Path
from dotenv import load_dotenv
load_dotenv('.env.worker', override=True)
from progcons.config import Settings
path = Path(Settings().llm_state_file).resolve()
with sqlite3.connect(path.as_uri() + '?mode=ro', uri=True) as db:
    for row in db.execute('SELECT at,kind,details FROM llm_events WHERE request_key=? ORDER BY id',
                          (os.environ['REQUEST_KEY'],)):
        print(row[0], row[1], json.dumps(json.loads(row[2]), ensure_ascii=False))
PY
```

## 설정 확인

무료 자격 확인은 기존 정책을 따릅니다. OpenRouter는 가격이 검증된 `:free` 모델만 사용합니다. Groq/Gemini는 키와 함께 각각 `GROQ_FREE_PLAN_CONFIRMED=true`, `GEMINI_UNBILLED_PROJECT_CONFIRMED=true`가 필요합니다. 미설정·확인되지 않은 무료 자격·쿨다운·가격 검증 실패는 서로 다른 이벤트로 남습니다. 이 확인 값을 실제 계정 상태와 다르게 켜지 마세요.

이 변경은 Postgres 스키마를 수정하지 않습니다. SQLite에 진단 테이블만 추가합니다. 새 무료 탐색은 다음 Manager/Agent 실행부터 적용되며 이미 제출된 Batch의 기사 탐색을 다시 돌리지 않습니다.

무료 탐색의 주요 `reason`은 아래처럼 구분합니다.

| reason | 확인할 부분 |
| --- | --- |
| `free_credentials_not_configured` | 무료 공급자 키와 Groq/Gemini 무료 계정 확인 값 |
| `no_timestamped_candidates` | `source_details`의 소스 오류·건수, 해당 시간 범위의 기사 존재 여부 |
| `free_providers_unavailable` | `llm_events`의 가격 검증 실패, HTTP 오류, 쿨다운, 시도 시간 한도 |
| `free_discovery_in_progress` | 같은 후보에 대한 다른 프로세스의 무료 탐색 진행 여부 |
| `agent_web_search_disabled` | 운영자가 꺼 둔 `AGENT_WEB_SEARCH_ENABLED` 설정 |

무료 탐색을 포기한 요청은 `discovery_fallback`으로 남기고 입력 후보 원문은 즉시 지웁니다. 같은 후보의 재시도는 120초 후 허용합니다. 이 상태를 Batch 대기나 게시 실패로 취급하지 않습니다.
