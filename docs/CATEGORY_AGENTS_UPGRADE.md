# Manager와 7개 분야 Agent 적용 안내

> 0.16.51 현재 기본: 03·09·15·21시 작업과 06·12·18·익일00시 주요 공개를 분리합니다. 기존 .env에서 일정 두 키만 변경하는 [적용 안내](FIXED_BRIEFING_SCHEDULE.md)를 먼저 보세요. 나머지 worker·API 예산·연구 설정은 유지합니다.

> 2026-10-06 / 0.16.46: 기본 운영 주기는 6시간(KST 00·06·12·18시)입니다. 기존 `.env`에 3이 있으면 직접 6으로 갱신해야 합니다. 최신 적용·실패 복구·페이지 진단은 [안내](READER_LOADING_AND_CREDIT_RECOVERY.md)를 따릅니다.

0.16.45는 사회 171번 로그의 API 호출 전 SQLite 잠금 경합을 보완합니다. 제어 DB 저장·커밋에도 제한된 재시도를 적용하고 잠금 단계를 기록합니다. [수정·적용·171 복구](API_STATE_SQLITE_LOCK_RECOVERY.md)를 확인하세요.

0.16.42는 15·16회차 로그의 시간 병목을 보완하고 두 분야 분석을 병렬 실행합니다. 기존 기사 관점 보완도 포함합니다. [원인·공유 TPM/RPM·적용·168 복구](CYCLE15_16_PARALLEL_ANALYSIS.md)를 먼저 확인하세요.
현재 코드: **0.16.45 / 2026-10-05**. 현재 시간 제한·12회차 로그·이전 코드 비교는 [시간초과 원인과 복구](CYCLE12_TIMEOUT_ANALYSIS.md), 10회차 기록은 [이전 실행·API 복구 안내](AGENT_EXECUTION_AND_API_RECOVERY.md), 검증 결과는 [검증 기록](CATEGORY_AGENTS_VALIDATION.md)에 있다.

## 실행 순서와 역할

기본 수집은 최대 두 분야 병렬이다. 전 분야 수집·댓글 적재·군집이 끝나면 Manager가 family를 한 번 등록한다. `CATEGORY_AGENT_EXECUTION_MODE=rolling_two`는 정치·국제부터 최대 두 분야 분석을 시작하고, 하나가 완료 보고하면 다음 분야를 재개한다. 두 분야를 묶어서 기다리지 않는다. 다음 분석 슬롯을 먼저 재개하고 Manager가 분야 브리핑을 편집한다. 편집 중 들어온 완료 보고는 편집 종료 후 처리한다. 자세한 원인과 공유 예산은 [15·16회차 수정](CYCLE15_16_PARALLEL_ANALYSIS.md)을 따른다.

| 역할 | 담당 |
| --- | --- |
| Manager | 분야별 사전 검색 지시, 실행 순서·예산·실패 관리, 전 분야 수집 후 한 번 family 등록, 각 분야 완료 직후 통합 브리핑 갱신, 전 분야 주요 이슈 순위·문단·공개 시각 확정 |
| 분야 Agent | 자기 분야의 추가 탐색·수집·댓글 갱신·군집·기사/댓글 분석·글 게시와 상세 로그·완료 보고 |

주요 이슈와 메뉴 통합 브리핑을 편집하는 함수는 Agent 런타임에서 호출할 수 없다. Agent별 이슈 글 안의 사실·관점 설명은 해당 Agent의 분석 결과다. Manager가 Agent를 중지하면서 Agent 로그에 남긴 이벤트에는 `actor=manager`를 표시한다.

이전 모드는 명시적으로 선택할 때만 사용한다. `sequential_then_parallel`은 네 분야 순차 후 문화·스포츠·IT·과학 병렬, `parallel`은 전 분야 병렬이다. `CATEGORY_AGENT_WORKERS`는 작업 슬롯 상한이며 기본 rolling_two 모드의 동시 분석 분야 수는 최대 2이며 수집 동시 수는 `CATEGORY_COLLECTION_WORKERS`로 별도 제한한다.

```dotenv
CATEGORY_AGENTS_ENABLED=true
MANAGER_CYCLE_HOURS=6
MANAGER_FIXED_BRIEFING_SCHEDULE=true
CATEGORY_AGENT_EXECUTION_MODE=rolling_two
CATEGORY_AGENT_TIMEOUT_MINUTES=165
CATEGORY_COLLECTION_WORKERS=2
COLLECTION_PROVIDER_INTERVAL_SECONDS=0.25
OPENAI_MAX_CONCURRENT_REQUESTS=2
OPENAI_TOKENS_PER_MINUTE=180000
OPENAI_REQUESTS_PER_MINUTE=60
OPENAI_COMMENT_REQUEST_BATCH_SIZE=10
```

공개 분석·Agent 탐색의 기본 모델은 `gpt-6-luna`, Manager는 `gpt-6-sol`이다. 연구 모델 설정은 별도다. 기본 API 동시 요청은 모든 프로세스 합계 2개다. 같은 API 키의 모든 모델·프로세스가 180,000 TPM·60 RPM 로컬 예산을 공유하고 서버 응답의 낮은 한도·잔여량·리셋을 적용한다. 공유 상태는 같은 호스트·로그 경로·API 키별 `logs/openai-state/*.sqlite3`에 저장하며 운영 PostgreSQL과 별개인 작은 제어 DB다.

## 화면과 시간대

메뉴 순서는 주요 이슈 → 정치 → 국제 → 사회 → 경제 → 문화 → 스포츠 → IT·과학으로 고정한다. 주요 메뉴만 ✦ 새벽·☀ 아침·◷ 오후·☾ 저녁의 6시간 구분과 최대 5개 순위를 사용한다. 분야 메뉴는 시간대 구분 없이 선택 날짜의 전체 글을 최신순으로 표시하고 Manager가 작성한 실시간 브리핑을 사용한다. [4회차 시간표와 게시 예시](LIVE_BRIEFING_UPDATE.md)를 참고한다.

Manager 확정본이 없는 날짜에는 분야 글을 주요 이슈에 자동으로 승격하지 않는다. 성공한 분야 글은 Agent 릴리스 확정 직후 공개하고 캐시를 갱신한다. 다른 분석 실패나 Manager 종료가 이미 성공한 아티팩트를 삭제하지 않는다.

## 한 주기의 작업과 제한

1. Manager가 분야별 웹 검색으로 힌트를 확인한다. 검색 결과의 URL·분야·발행 시각을 검증하고 미확인 결과는 `unverified`로 남긴다. 검색 실패 시 config 기본 검색어로 계속한다.
2. 공통 댓글 후보·인박스·만료 입력 처리를 수행한다.
3. 분야 Agent를 시작하고 최대 두 분야씩 탐색·수집·댓글 갱신·군집을 진행한다. config 검색어를 기본으로, 검증된 힌트에서 분야당 최대 3개 추가 검색어를 사용한다.
4. 모든 분야 수집이 끝나면 Manager가 전체 후보의 family를 한 번 등록한다. 수집 중에는 분석을 시작하지 않는다.
5. 정치·국제부터 두 분석 슬롯을 유지하고 완료 보고 시 다음 분야를 투입한다. 완료 글은 즉시 게시한다. Manager가 분야 브리핑을 편집하며 공통 API 동시 상한·TPM/RPM을 함께 지킨다.
6. 전체 분야 종료 뒤 Manager가 성공한 분야·부분 게시 결과와 최근 주요 기록을 비교해 주요 이슈를 확정한다.

전체 회차 예산은 실제 Manager 시작부터 기본 165분이다. 분야별 가중·균등 배분, 구간 종료 2분 전 제한과 별도 35분 수집 제한은 제거했다. API 클라이언트도 회차 잔여시간 안에서 작동하며, 예산 종료 후 최대 15초 정리 유예 뒤 응답 없는 프로세스를 종료한다. 완료 글은 즉시 공개하고 미착수 queued 작업은 보존한다. 마지막 주요 편집은 예산 종료 후 최대 120초 여유를 사용한다. 이 값은 각 Agent의 165분이 아니며 runtime의 `timeout_scope=cycle_from_manager_start`로 구분한다. 제공처별 HTTP 요청 시작 간격은 기본 0.25초로 모든 수집 프로세스가 공유하고 429/503 대기 지시도 공유한다.

Manager 분야 브리핑은 HTTP 최대 90초·최대 2회·전체 120초이며 회차 종료 후 기존 120초 편집 범위도 사용하되 분야 편집은 +90초까지, 마지막 30초는 주요 이슈에 남긴다. Manager 사전 탐색은 전체 120초(잔여 5초 미만은 config/Agent 탐색 fallback), 각 Agent 탐색도 대기·재시도를 포함해 120초다. API 분석 요청은 HTTP 기본 120초, 대기·재시도 전체 기본 600초를 사용한다. 일반 요청은 최대 3회 호출하며, 댓글은 기본 최대 10개 배치를 저장하고 실패 배치만 더 작게 나눈다. 각 하위 요청의 재시도 횟수는 별도로 계산하되 원래 시간 예산과 댓글 수 × 재시도 상한의 총 호출 제한을 공유한다. 이슈·기사·댓글 ID, 근거 검증과 저장 결과 캐시는 유지한다.

## 댓글 기준과 지속 이슈

정치·국제·사회·경제의 게시 최소값은 연결 기사 **하나의 저장 댓글 50개**, 문화·스포츠·IT·과학은 기본 0개다. 기사 근거와 이슈 가치 검사는 모두 유지한다. 비정치적 이슈나 중립 중심이라고 제외하지 않고 양측 입장을 만들어 채우지 않는다. `REQUIRE_BOTH_PERSPECTIVES` 기본값은 false다. [댓글 게시 정책](COMMENT_PUBLICATION_POLICY.md)을 참고한다.

네 지속 분야는 최근 24시간 기사를 회차마다 다시 확인하고, 기존 기사에서도 최신·인기 댓글을 갱신한다. 새벽 댓글 0개로 보류한 이슈라도 저녁에 관련 기사 하나가 50개 이상이면 분석 후보로 들어간다. 과거 댓글 부족 판정이나 이미 게시한 family라는 이유만으로 수집을 막지 않는다. 이전 READY의 기사와 분석 댓글 입력이 같으면 고비용 재분석을 생략하고, 새 기사·새 댓글 등 입력이 바뀌면 분석한다. [자세한 규칙](CONTINUING_ISSUES_AND_REFRESH.md)을 따른다.

## 기존 Windows/Ubuntu 환경에 적용

현재 실행 주체를 먼저 확인한다. 정기 운영이면 `schedule`, 한 번만 실행 중이면 `manager`를 중지한 뒤 새 코드를 같은 프로젝트 폴더에 교체한다. `.env`, DB/볼륨, `data/`, 로그와 백업은 유지한다. 이전 JSON 대기열을 쓰는 GPT 작업은 모두 종료한 뒤 새 버전으로 시작한다. 구버전/신버전 worker를 섞지 않는다.

```powershell
python -m progcons.cli background status all
# 정기 운영이 실행 중인 경우:
python -m progcons.cli background stop schedule
# 독립 1회 Manager를 쓰는 경우에는 대신:
# python -m progcons.cli background stop manager
# 별도 research가 실행 중이면 함께 종료한다.
# 코드 파일 교체 후 같은 가상환경에서:
python -m pip install -e ".[api,ui,dev]"
python scripts/configure_category_agents.py --runtime-only --write
python -m progcons.cli runtime-info
python -m progcons.cli background start schedule
```

`runtime-info`에서 version=0.16.43, cycle_hours=3, execution_mode=rolling_two, collection_workers=2, max_parallel_agents=2, api_concurrency=2, api_rpm_budget=사용자 값 또는 기본 60, cycle_timeout_minutes=165, timeout_scope=cycle_from_manager_start와 실제 Python·module 경로를 확인한다. OS 환경변수는 `.env`보다 우선한다. `--runtime-only`는 Agent 활성화·수집 병렬 수·HTTP 간격·분석 순서·주기·회차 예산·API 동시 수·댓글 배치를 수정하고 모델·API 키·DB·댓글 하한·TPM/RPM·HTTP/요청 예산·연구 설정을 보존한다. 원래 파일은 `.env.before-category-agents`에 보관한다.

같은 가상환경의 API와 UI도 재시작한다. 백그라운드 관리 중이면 `background restart api`, `background restart ui`로 기존 옵션을 유지한다. 포그라운드 실행이면 기존 명령으로 재시작한다. `/admin`을 한 번 다시 열어 새 갱신 스크립트를 받는다. 즉시 새 작업을 시작하려면 `background start schedule --run-now`를 사용하되 같은 구간의 실행 이력은 보존된다.

0.16.35 이후에는 DB 스키마 변경이나 `init-db`가 필요 없다. 이전 버전에 Manager 운영 테이블이 없다면 기존 `upgrade-schema` 안내를 따른다. `manager`와 `schedule`을 함께 시작하지 않는다.

## 운영자 비밀번호 설정

API의 `/admin`을 사용하려면 기존 `.env`가 있는 프로젝트 폴더에서 가상환경을 활성화한 뒤 다음 명령을 실행한다. 처음 설정할 때와 비밀번호를 바꿀 때 같은 명령을 쓴다.

```powershell
python scripts/configure_category_agents.py --runtime-only --set-admin-password --write
```

`새 운영자 비밀번호:`에 **12자 이상** 입력한다. 입력 중 글자가 표시되지 않는 것이 정상이다. `--write`가 있어야 `.env`의 `ADMIN_PASSWORD`에 저장된다. 비밀번호는 출력하지 않고, 기존 `.env` 백업이 없으면 `.env.before-category-agents`에 보관한다.

이 명령은 비밀번호와 함께 Agent 활성화·수집 동시 2·제공처 요청 간격 0.25초·분석 최대 두 분야·6시간 주기·전체 165분 예산·API 동시 2·댓글 요청 배치 10개도 적용한다. 모델·API 키·DB·댓글 하한·연구 설정은 보존한다. **비밀번호만 변경하려면** `.env`의 `ADMIN_PASSWORD`만 직접 수정한다. OS의 같은 이름 환경변수가 `.env`보다 우선한다.

설정 후 API를 다시 시작한다. 백그라운드 API가 하나 실행 중이면 다음 명령을 사용한다.

```powershell
python -m progcons.cli background restart api
```

API가 꺼져 있으면 `python -m progcons.cli background start api`로 시작한다. 포그라운드 API는 Ctrl+C로 종료한 뒤 기존 명령으로 다시 실행한다. API 주소·포트·Nginx root-path 옵션은 기존 환경을 유지한다.

직접 접속 주소는 `http://127.0.0.1:8000/admin`, Nginx를 쓰면 `http://사이트IP/admin`이다. 사용자명은 **admin**, 비밀번호는 방금 저장한 값이다. `ADMIN_PASSWORD`가 비어 있으면 운영자 접근이 비활성화된다. Streamlit이 DB를 직접 읽는 구성에서도 `/admin`은 API 서버가 제공한다.

## 상태·로그와 복구

```powershell
python -m progcons.cli manager-status
python -m progcons.cli manager-logs --follow
python -m progcons.cli agent-logs politics --follow
python -m progcons.cli manager-report --cycle-id 10
python -m progcons.cli agent-report international --cycle-id 10
```

Manager는 단계·완료·오류·편집을, Agent는 소스·댓글·분석 세부 진행을 기록한다. `runtime_info`, `execution.groups`, `execution.stages`, `api_waiting.reason`, `api_error`, `publishing.error_details`로 배포 버전과 병목을 구분한다. [전체 조회 명령](MANAGER_AGENT_LOGS.md)을 참고한다.

`background stop schedule/manager`는 프로세스 트리가 종료된 것을 확인한 뒤 DB의 미완료 Agent를 `interrupted`로 기록하고 진행 중 작업을 실패로 정리한다. 완료 Agent와 READY 분석은 보존한다. 운영자 화면은 실행 중 상태를 5초마다 확인하며 보고서 본문은 60초 갱신한다. 확인 가능한 Manager PID가 사라진 경우 읽기 화면에서도 중단 상태를 표시한다.

이전 보고서의 오류는 소급 삭제하지 않는다. 기존 릴리스 복구는 [12회차 ID·분석·복구](CYCLE12_TIMEOUT_ANALYSIS.md), [게시 복구](FEED_RECOVERY.md)를 따른다. 실서버 GPT·Windows·PostgreSQL 부하는 운영에서 새 로그로 확인해야 한다.
