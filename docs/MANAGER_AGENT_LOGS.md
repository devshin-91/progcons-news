# Manager·분야별 Agent 로그와 백그라운드 실행

0.16.40의 입력 변경·댓글 ID·정책 거부와 `retry-feed --refresh-inputs`, `inspect-feed --brief`, `prompt-audit`는 [프롬프트 검토·복구](PROMPT_REVIEW_AND_RETRY.md)에 정리했습니다.
현재 코드 기준: 0.16.39 / 문서 정리 2026-10-03. Ubuntu와 Windows PowerShell의 Python 명령은 같다.

이전 버전은 `manager_cycles.report_json`, `category_agent_runs.report_json`에 보고서를 저장하고 예약 실행의 출력을 `logs/schedule.log`에 함께 남겼다. 0.16.28부터는 실행 방법과 관계없이 Manager 자체 로그와 7개 분야 Agent 자체 로그를 파일로도 저장한다. DB 보고서와 `/admin`은 그대로 유지한다.

## 실제 실행 코드·설정 확인

```bash
python -m progcons.cli runtime-info
```

DB 없이 버전·Python/모듈 경로·OpenAI SDK·3시간 주기·실행 그룹·API 제한을 확인한다. 기본값은 `execution_mode=sequential`, `max_parallel_agents=1`이다. Manager의 `runtime_info` 이벤트와 Agent의 `agent_start.runtime`·DB 보고서 `runtime`에는 실제 실행 프로세스의 버전과 경로가 남는다. API 키·DB 접속 정보·암호는 출력하지 않는다. `.env` 변경은 이미 실행 중인 프로세스에 반영되지 않으므로 적용 후 재시작한다.

## 현재 로그 조회

프로젝트 폴더에서 가상환경을 활성화한 뒤 실행한다.

```bash
# Manager: 마지막 100줄을 표시하고 반환
python -m progcons.cli manager-logs

# 새 로그를 실시간으로 계속 표시
python -m progcons.cli manager-logs --follow
python -m progcons.cli agent-logs politics --follow

# 조회 줄 수 지정
python -m progcons.cli agent-logs culture --lines 200

# /admin 또는 manager-status에서 확인한 회차 ID로 조회
python -m progcons.cli manager-logs --cycle-id 12 --lines 200
python -m progcons.cli agent-logs politics --cycle-id 12

# DB에 저장된 Manager·7개 분야의 상태와 보고서를 함께 조회
python -m progcons.cli manager-status
```

`--follow`의 `Ctrl+C`는 로그 조회만 종료한다. 파일이 아직 없으면 생성될 때까지 기다린다. `--follow` 없이 없는 파일을 조회하면 새 버전으로 작업을 시작한 뒤 생성된다는 안내를 출력한다. 이 로그 조회 명령은 DB에 접속하지 않으므로 DB 연결 장애 중에도 파일이 있으면 읽을 수 있다.

0.16.30부터 Windows의 조회 핸들은 읽기·쓰기·삭제 공유를 허용한다. 파일을 읽는 동안에도 다른 작업이 로그를 추가하거나 이름을 바꿀 수 있고, `--follow`는 같은 경로에 생성된 새 파일을 이어서 읽는다. [WinError 32 수정과 확인 명령](WINDOWS_LOG_FOLLOW_FIX.md)을 참고한다.

| 분야 | 조회 명령 |
| --- | --- |
| 정치 | `python -m progcons.cli agent-logs politics` |
| 국제 | `python -m progcons.cli agent-logs international` |
| 사회 | `python -m progcons.cli agent-logs society` |
| 경제 | `python -m progcons.cli agent-logs economy` |
| 문화 | `python -m progcons.cli agent-logs culture` |
| 스포츠 | `python -m progcons.cli agent-logs sports` |
| IT·과학 | `python -m progcons.cli agent-logs tech_science` |

`agent-logs 정치`, `agent-logs 문화`, `agent-logs 'IT·과학'`처럼 한글 분야명도 사용할 수 있다. 각 명령에 `--follow`, `--cycle-id`, `--lines`를 붙일 수 있다.

## 개별 보고서 조회

```bash
python -m progcons.cli manager-report
python -m progcons.cli manager-report --cycle-id 12
python -m progcons.cli agent-report international
python -m progcons.cli agent-report 국제 --cycle-id 12
python -m progcons.cli agent-report international --cycle-id 12 --output data/international-cycle-12.json
```

생략하면 최신 실행을 조회하고 `--cycle-id`는 특정 회차를 지정한다. `--output`은 UTF-8 JSON 파일로 저장한다. 이 명령은 DB에 저장된 해당 역할의 보고서만 읽는다. `manager-status`는 모든 Agent 보고서까지 함께 읽는다. 과거 DB 보고서도 조회할 수 있지만 이전에 저장하지 않은 상세 이벤트를 소급 복구하지는 않는다.

0.16.29부터 Manager 화면과 자체 파일에는 분야 단계 전환·후보 보고·완료·오류·시간초과만 전달한다. `collection_source_start/done`, `naver_comments_progress`, 기사·댓글·분석 세부 진행은 해당 Agent 파일에 남긴다. Agent의 보고서 이벤트를 Manager가 자기 이벤트로 덮어쓰지 않는다. `/admin`은 실행 중 상태만 5초, 전체 보고서는 60초 자동 갱신이며 열린 보고서와 위치를 유지한다. 자동 갱신을 끄고 보고서를 읽거나 `지금 갱신`을 누를 수 있다. 0.16.34부터 탭 복귀·연결 복구 시 즉시 조회하고 20초 시간초과 후에도 다음 자동 조회를 계속한다. [자동 갱신 안내](CONTINUING_ISSUES_AND_REFRESH.md)를 참고한다.

0.16.31은 날짜를 선택한 분야 화면에서 오후·저녁 글이 사라지던 정오 조회 오류를 수정한다. Agent가 READY 게시를 완료하면 Manager 전체 완료를 기다리지 않고 캐시를 갱신한다. 기존 게시물이 비어 보였던 경우의 확인 명령은 [분야 게시 누락 수정](CATEGORY_VISIBILITY_FIX.md)에 있다.

`background stop schedule` 또는 `background stop manager`는 실제 프로세스 트리 종료 확인 뒤 해당 Manager·미완료 Agent를 DB에 `interrupted/stopped`로 기록한다. 완료된 Agent·READY 게시물은 유지한다. 페이지의 5초 상태 조회는 보고서를 다시 만들지 않으므로 열린 보고서가 닫히지 않는다.

## 상태와 오류를 읽는 기준

| 표시 | 의미와 확인 위치 |
| --- | --- |
| `completed` | 해당 역할의 작업 종료. READY 게시 수와 주요 이슈 공개 시각은 보고서에서 별도 확인 |
| `completed_with_errors` | 일부 검색·수집·분석 오류를 남기고 작업 종료. 오류와 완료된 분야·Topic 결과를 함께 확인 |
| `waiting_for_turn` 단계 | 수집부터 순차 옵션에서 앞 분야 전체 작업 종료 대기 |
| `waiting_for_collection` 단계 | 병렬 수집 슬롯 대기. 기본 최대 두 분야 |
| `waiting_for_analysis_turn` 단계 | 전 분야 수집·family 등록 후 자신의 분석 순서 대기 |
| `deferred` | 회차 예산이 끝나 이번에 시작하지 못한 분야. 다음 정규 회차에서 다시 작업 |
| `failed`, `timeout` | 역할 또는 분야 작업 실패·시간초과. Agent 보고서와 자체 로그의 마지막 진행 확인 |
| 분야 `publishing`의 `empty`·`skipped` | 후보 없음·선정 조건 등으로 새 게시 없음. 오류 문자열과 선정 이유를 구분 |
| `background status`의 프로세스 없음 | 1회 manager·pipeline·prepare-feed·research 완료 뒤에는 정상. DB 보고서와 파일 로그는 남음 |

Manager의 단계·후보·완료 보고가 분야 로그와 함께 존재하는 것은 정상이다. 소스별 반복 progress·기사별 댓글 progress는 Agent 자체 파일에만 남긴다. API 대기는 `api_queued` → `api_waiting` → `api_admitted` → `api_request` → `api_response`로 구분한다. `api_waiting.reason`은 `request_slot`·`provider_cooldown`·`token_budget`·`queue_turn`, 승인 시 `queue_seconds`는 실제 대기 시간이다. 429 재시도는 `api_retry`로 확인하며, 최종 실패는 역할별 보고서의 `errors`에 남는다. 예전 DB 보고서의 오류는 코드 교체로 지워지지 않는다.

`/admin`과 `manager-report`·`agent-report`는 DB 보고서를 읽고, `manager-logs`·`agent-logs`는 파일 로그를 읽는다. 회차를 비교할 때 같은 `cycle_id`를 지정한다. 화면은 실행 중 상태 5초·전체 보고서 60초 갱신이며 열린 보고서를 유지한다. 전체 게시 규칙은 [시간표](LIVE_BRIEFING_UPDATE.md)를 참고한다.

정치·국제·사회·경제의 `continuing_issues`는 실제 기사 범위와 회차별 댓글 재확인 여부를 보여준다. 댓글 보고서의 `inserted`는 신규, `updated`는 기존 댓글 변경 수다. 같은 기사라도 분석 댓글 입력이 바뀌면 재분석하고, 두 입력이 모두 같으면 중복 사유를 남긴다. 예전 보고서에는 새 필드가 소급 추가되지 않는다.

공통 API 대기열은 `logs/openai-state/<식별자>.sqlite3`로 저장한다. 단기 SQLite 트랜잭션은 승인·완료 정리 때만 열고 HTTP 응답을 기다릴 때 DB 잠금을 유지하지 않는다. 기존 JSON은 이전 작업 종료 후 최초 전환 때 읽기만 하며 정상 응답을 받은 뒤 정리 쓰기 오류가 생겨도 분석 결과를 버리지 않는다. 요청 승인 저장 실패는 API 호출을 차단한다.

## 저장 위치와 내용

기본 경로는 프로젝트의 `logs/`다. 로그는 UTF-8 JSON Lines 형식으로, 한 줄에 한 이벤트를 저장한다. 각 줄에 한국시간(`FEED_TIMEZONE`) 시각·로그 수준·역할·PID·Manager 회차 ID·이벤트·메시지가 들어간다. Agent 로그에는 분야도 들어간다.

| 내용 | 기본 파일 |
| --- | --- |
| 모든 실행 방법의 Manager 누적 이벤트 | `logs/manager/events.log` |
| Manager 12번 회차 | `logs/manager/cycle-12.log` |
| 정치 Agent 누적 이벤트 | `logs/agents/politics.log` |
| 정치 Agent의 Manager 12번 회차 | `logs/agents/politics/cycle-12.log` |
| 다른 분야 | 위 `politics`를 해당 분야 이름으로 교체 |
| 1회 백그라운드 Manager의 터미널 출력 | `logs/manager.log` |
| 정기 스케줄러의 터미널 출력 | `logs/schedule.log` |

Manager 자체 로그는 사전 검색 성공/오류, 공통 댓글 후보 처리, 분야 프로세스 시작, Agent 단계 전환·완료 보고와 오류, 시간초과, 주요 이슈 공개 시각, 최종 상태를 기록한다. Agent 자체 로그는 탐색·추가 검색어, 수집 소스별 결과, 댓글 처리, 탐지 대상 ID, 분석 진행·제외·오류, 최종 상태를 기록한다. Agent의 Python 표준 출력·오류 출력과 라이브러리 경고도 해당 분야 파일에 담는다. 처리 중 예외는 traceback을 기록하며 API 키·관리자 비밀번호·설정에 등록된 인증값·DB 비밀번호를 로그에서 가린다.

`--no-progress`로 터미널 진행 표시를 꺼도 자체 로그는 계속 저장한다. 강제 종료나 PC 재부팅 때문에 완료 이벤트가 없는 회차는 DB 상태와 다음 회차의 복구 결과도 확인한다. 운영 로그 파일은 자동으로 삭제하지 않으며 프로젝트 폴더 교체 시 이전 `logs/`를 보존한다. 예전 회차의 파일 로그는 소급 생성하지 않는다. 기존 DB 보고서는 `manager-status`와 `/admin`에서 확인한다.

다른 경로를 쓰려면 기존 `.env`에 아래 옵션을 추가한다. 상대 경로는 현재 터미널 위치가 아니라 프로젝트 루트를 기준으로 한다. 생략하면 기본 `logs/`이므로 이 업데이트에 필수 `.env` 변경은 없다.

```dotenv
MANAGER_AGENT_LOG_DIR=logs
```

이 옵션은 Manager·Agent 자체 로그만 바꾼다. `background` 명령의 실행 출력·PID 파일은 기존 프로젝트 `logs/`에 남는다. 이 업데이트는 DB 테이블이나 기존 데이터를 변경하지 않는다.

## Manager 백그라운드 실행

정기 실행은 기존 스케줄러가 Manager를 3시간마다 호출한다. `CATEGORY_AGENTS_ENABLED=true`일 때 아래 명령 하나로 Manager와 7개 분야 Agent가 함께 운영된다.

```bash
# 즉시 현재 회차를 시작하고 이후 정기 예약도 계속 수행
python -m progcons.cli background start schedule --run-now
python -m progcons.cli background status schedule
python -m progcons.cli background logs schedule
```

예약을 돌리지 않고 **현재 3시간 회차를 한 번만** 백그라운드로 실행하려면 새 `manager` 작업을 사용한다. 이는 기존 `manager-run`을 백그라운드에서 실행하고 완료 후 종료한다. `manager`에는 `--run-now` 옵션을 붙이지 않는다.

```bash
python -m progcons.cli background start manager
python -m progcons.cli background status manager
python -m progcons.cli background logs manager
python -m progcons.cli manager-logs --follow
python -m progcons.cli agent-logs economy --follow

# 실행 중인 1회 작업을 중단해야 할 때
python -m progcons.cli background stop manager
python -m progcons.cli background status manager
```

`background status manager`는 독립된 1회 프로세스의 상태다. `schedule` 안에서 실행 중인 Manager·Agent 상태는 `manager-status`나 `/admin`에서 확인한다. 정기 `schedule`을 이미 운영하고 있다면 추가 `manager`를 시작할 필요가 없다. 이미 처리된 같은 3시간 회차는 다시 분석하지 않는다. 자동 재시작은 API/UI 전용이므로 `background restart manager`는 지원하지 않는다.

Windows의 `stop`은 기존처럼 자식 프로세스를 포함해 종료한다. Ubuntu에서 새 버전의 `background start manager/schedule`은 독립 프로세스 그룹을 만들고 `stop`으로 Agent 자식까지 함께 종료한다. 중단 전까지 완료된 게시물·분석은 유지하며 진행 중이던 상태는 다음 회차에서 복구한다. 코드 교체는 진행 중인 회차가 끝난 뒤 스케줄러를 중지하고 수행한다.

## 검색 시간초과 확인

Manager의 `search_error`에 `APITimeoutError: Request timed out.`이 있으면 그 회차의 공통 사전 검색이 실패한 것이다. 각 분야의 `search_error`도 따로 확인한다. 이후 `collection`·`analysis`·완료 이벤트가 있으면 기본 검색어 또는 Agent 자체 탐색으로 작업이 계속된 것이다. 기사 후보 수집 완료는 분석·게시 완료와 다르며 최종 보고서를 함께 확인한다.

0.16.42 현재 동작과 로그 해석은 [15·16회차 병렬 분석](CYCLE15_16_PARALLEL_ANALYSIS.md)을 따른다. `analysis_resumed.active_categories`·capacity는 최대 두 분석 슬롯, `api_waiting.request_budget`은 RPM, `api_error.provider_limits`는 서버가 알려준 한도·잔여량을 표시한다.

검색 HTTP 응답 제한은 기본 120초다. Manager의 분야별 사전 탐색은 이 시간 예산을 모두 공유하며 검색 도구 호출 상한은 기본 2다. 기존 `.env`에 `AGENT_SEARCH_TIMEOUT_SECONDS=60`이 명시되어 있다면 그 값이 계속 우선하므로 120으로 조정할 수 있다. 검색과 구조화 분석 모두 연결 실패·시간초과·일시적 429를 최대 3회 시도하며 서버 대기 시간, 전체 요청 시간 예산, 키 전체 공통 TPM/RPM 예산을 함께 적용한다. SDK 내부 재시도는 꺼서 중첩하지 않는다. 검색 실패 시 기본 검색어로 이어가고 오류를 보고한다.

```dotenv
AGENT_SEARCH_TIMEOUT_SECONDS=120
OPENAI_MAX_CONCURRENT_REQUESTS=2
OPENAI_TOKENS_PER_MINUTE=180000
```

0.16.39는 최대 두 분야 병렬 수집 후 정치 → 국제 → 사회 → 경제 → 문화 → 스포츠 → IT·과학 분석을 순차 완료한다. API 동시 호출은 기본 1개다. `execution.stages`는 회차의 남은 예산·실제 소요시간을 기록하며 분야별 작은 시간 할당이 아니다. `family_registration_done.duration_seconds`로 DB family 정리 소요를 확인한다. Manager 강제 종료의 `agent_stopped`와 `agent_results.stop_detail`에는 종료 원인·당시 단계·활성 이슈·Agent 및 회차 경과시간·회차 예산·API 제한이 남는다. `api_error.budget_scope`는 요청 600초와 회차 잔여 예산 중 무엇이 적용됐는지 표시한다. `api_error`의 상태·스키마·사용량과 `publishing.error_details`는 출력 중단·검증·HTTP timeout·공유 대기열 예산 초과를 구분한다. 숫자 TPM 지표는 보이되 인증 정보는 가린다. [12회차 원인·ID·복구](CYCLE12_TIMEOUT_ANALYSIS.md), [이전 공유 상태 수정](AGENT_EXECUTION_AND_API_RECOVERY.md)을 참고한다.
