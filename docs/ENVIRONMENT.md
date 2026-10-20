# 환경변수 설정

## 0.16.63 검증된 동거형 조회·탐색 설정

공유 홈 스냅샷 true, UI_FORCE_API false, LOCAL_BACKEND_LAZY true, UI_SESSION_NAVIGATION true가 현재 `.env.example`의 적용값입니다. READ_TRACE_FILE/RUN과 SCREEN_TRACE_FILE은 빈 값입니다. 미설정 상태의 코드 fallback과 배포 환경파일의 명시값은 구분합니다.

기존 `.env`를 예제로 덮어쓰지 말고 [0.16.63 적용](OPTIMIZATION_APPLY_0_16_63.md)의 백업·선택 병합을 사용하세요. DB/비밀키/모델/일정은 보존합니다. 별도 호스트 UI는 FORCE_API=true가 필요할 수 있습니다. [검증 범위와 전체 기록](PERFORMANCE_END_TO_END_20261017.md)을 함께 확인하세요.


현재 고정 일정은 `MANAGER_CYCLE_HOURS=6`, `MANAGER_FIXED_BRIEFING_SCHEDULE=true`입니다. 03·09·15·21시 준비와 06·12·18·익일00시 주요 공개를 분리합니다. 기존 환경에는 [일정만 적용](FIXED_BRIEFING_SCHEDULE.md)하고 기존 .env를 예제로 덮어쓰지 않습니다. 공개·연구 분석 기본은 Luna, Manager 편집은 Sol입니다.

0.16.42의 두 분석 슬롯·키 전체 TPM/RPM·서버 한도와 적용은 [15·16회차 수정](CYCLE15_16_PARALLEL_ANALYSIS.md)을 따른다.

0.16.41의 빈 기사 비교란·본문 보완·날짜별 복구는 [기사 관점 보완](ARTICLE_FRAMING_RECOVERY.md)에 정리했습니다.

0.16.40의 입력 변경·댓글 ID·정책 거부와 `retry-feed --refresh-inputs`, `inspect-feed --brief`, `prompt-audit`는 [프롬프트 검토·복구](PROMPT_REVIEW_AND_RETRY.md)에 정리했습니다.
> `.env.example`의 `RIGHTS_PROFILE=research`는 기존 비공개 수집·분석을 실행합니다. 외부 공개 전에는 [출처별 이용 조건](PORTFOLIO_RIGHTS.md)과 [임시 데이터 보관 정책](DATA_RETENTION.md)을 확인하세요. 가상 데모는 `RIGHTS_PROFILE=portfolio`입니다.


신규 설치에서만 프로젝트 루트의 [`.env.example`](../.env.example)을 `.env`로 복사합니다. `src/progcons/config.py`의 `Settings`가 이 파일을 읽으며, 실제 OS 환경변수는 `.env` 값보다 우선합니다. `.env`에는 실제 비밀값이 들어가므로 Git에 올리지 않습니다. 키를 채우지 않은 수집 소스는 `config/sources.yaml`에서 비활성화하거나 필요한 키를 발급받으세요.

## 처음 실행할 때 바꿀 값

| 변수 | 역할과 입력 방법 |
| --- | --- |
| `DATABASE_URL` | 앱이 실제 사용할 PostgreSQL URL. 로컬 Compose의 `POSTGRES_PASSWORD`, 포트와 일치시킵니다. `python -m progcons.cli db-info`로 연결 대상을 먼저 확인합니다. |
| `POSTGRES_USER`, `POSTGRES_PASSWORD`, `POSTGRES_DB`, `POSTGRES_BIND_ADDRESS`, `POSTGRES_PORT` | Compose DB 계정, 비밀번호, DB명, 호스트 바인딩 주소·포트. 기본 바인딩은 `127.0.0.1`; DB 서버 분리 시 사설 IP에만 바인딩하고 접근을 제한합니다. 이미 생성된 볼륨에는 환경변수 변경만으로 비밀번호가 변경되지 않습니다. |
| `OPENAI_API_KEY` | GPT 분석·게시 및 선택적 Agent 진단에 필요합니다. 일반 수집·샘플 UI에는 필요하지 않습니다. API 호출에는 비용이 발생합니다. |
| `NAVER_CLIENT_ID`, `NAVER_CLIENT_SECRET` | NAVER API HUB 뉴스 검색 인증 정보. NAVER Developers의 일반 검색 API 키와 구분합니다. |
| `KAKAO_REST_API_KEY` | 활성화된 Daum 검색 소스용 Kakao REST API 키. |
| `USER_AGENT` | 수집 요청의 연락처 식별자. 운영 시 실제 연락 가능한 주소로 바꿉니다. |

로컬 Compose DB는 `127.0.0.1:5432`에만 공개됩니다. Windows에 이미 PostgreSQL이 5432 포트를 쓴다면 `.env`의 `POSTGRES_PORT`를 예컨대 `5433`으로 바꾸고 `DATABASE_URL`과 `POSTGRES_DATABASE_URL`도 같은 포트로 변경합니다. 빈 DB에서는 `init-db` 후 `pipeline`으로 시작합니다. 별도의 기존 데이터가 있다면 [백업·복원](LOCAL_POSTGRES_BACKUP.md)을 참고하세요.

단일 `compose.yaml`에서 DB·Redis를 실행하고, 필요한 경우에만 Nginx를 추가합니다. [README의 한 서버 실행](../README_OPERATIONS.md#한-서버에서-시작하기)을 참고하세요.

### Streamlit에서 FastAPI 사용

| 변수 | Ubuntu 호스트에서 API·UI 실행 | 역할 |
| --- | --- | --- |
| `PROGCONS_API_URL` | `http://127.0.0.1:8000` | Streamlit 서버가 FastAPI에 접속할 주소. 브라우저나 Nginx 공개 주소가 아닙니다. |
| `PROGCONS_UI_FORCE_API` | `true` | `true`는 FastAPI, `false`는 API 주소 유무와 무관하게 DB 직접 연결. 미설정은 API 주소가 있으면 API, 없으면 직접 연결. 0.16.38부터 명시적 `false`를 우선합니다. |
| `PROGCONS_UI_DEMO_MODE` | `false` | 로컬 화면 검토용 샘플 데이터를 표시합니다. 공개 서비스에서는 `false`로 둡니다. |

API와 Streamlit을 모두 Ubuntu 호스트에서 실행하고 `compose.yaml`로 DB·Redis만 띄운다면
`.env`에 다음 두 줄을 추가합니다. 먼저 FastAPI를 8000번 포트에서 시작해야 합니다.

```dotenv
PROGCONS_API_URL=http://127.0.0.1:8000
PROGCONS_UI_FORCE_API=true
```

Streamlit은 프로젝트 `.env`에서 이 두 값을 읽으며, 별도로 지정한 OS 환경변수가 우선합니다.
공개 UI에는 연결 방식, API 주소, DB 주소, 샘플 전환 버튼을 표시하지 않습니다. 설정을 바꿨다면 UI 프로세스를 재시작합니다.
앱 서버에 API와 UI를 함께 실행하면 AWS에서도 `PROGCONS_API_URL`은
`http://127.0.0.1:8000`입니다. API가 다른 서버에 있으면 사설 DNS 주소를 씁니다.
Nginx를 추가해도 Streamlit → FastAPI의 내부 주소는 공개 Nginx 주소로 바꾸지 않습니다.
배치 방식별 차이는 [배치 방식 안내](DEPLOYMENT_TOPOLOGIES.md)를 참고하세요.
설정 방법은 [Ubuntu·AWS 배포 안내](UBUNTU_AWS_DEPLOYMENT.md#1-한-서버-테스트-ubuntu-pc-또는-ec2)를 참고하세요.

### Nginx 연결 대상과 공개 주소

| 변수 | 기본값 | 의미 |
| --- | --- | --- |
| `PROGCONS_API_UPSTREAM` | `host.docker.internal:8000` | Nginx → 호스트 FastAPI 주소. 서버가 다르면 사설 DNS 이름과 포트. |
| `PROGCONS_UI_UPSTREAM` | `host.docker.internal:8501` | Nginx → 호스트 Streamlit 주소. 서버가 다르면 사설 DNS 이름과 포트. |
| `PROGCONS_HTTP_PORT` | `80` | Nginx가 호스트에서 듣는 포트. |

`compose.yaml`은 `deploy/nginx/progcons.conf` 템플릿을 사용합니다. API·UI는
호스트 Python 프로세스이므로 Compose 서비스 이름이 없습니다.
외부에서는 `http://127.0.0.1/`이나 `http://EC2_PUBLIC_IP/`로 **Nginx에** 접속하며,
퍼블릭 IP를 `PROGCONS_*_UPSTREAM`에 넣지 않습니다. 서로 다른 서버에 배치할 때에는
서비스를 찾을 수 있는 사설 DNS 이름으로 바꿉니다.
외부 API는 `/api/health`와 `/api/docs` 경로를 사용합니다. Swagger 문서가
`/api/openapi.json`을 가져오도록 Nginx 뒤의 API는 `background start api --root-path /api`로
실행합니다. 이는 Streamlit의 내부 `PROGCONS_API_URL`을 바꾸지 않습니다.

## 실행 모드와 피드

| 변수 | 기본 예시 | 의미 |
| --- | --- | --- |
| `RIGHTS_PROFILE` | `research` (`.env.example`) | 비공개 개발의 기존 수집·분석. `portfolio`는 가상 화면, `licensed`는 출처별 허가 조건을 확인한 입력입니다. 코드 자체 기본값은 `portfolio`입니다. |
| `RIGHTS_DATASET_CONFIRMED`, `RIGHTS_COMMENTS_CONFIRMED` | `false` | `licensed` 전용 확인 플래그. `research`의 면책 또는 권리 확보를 뜻하지 않습니다. |
| `SOURCE_CACHE_RETENTION_HOURS`, `DECISION_CACHE_RETENTION_DAYS` | `72`, `7` | 수집 원문·댓글 본문의 임시 보관 및 판정 원장 보관. 실행 조건과 남는 메타데이터는 [보관 정책](DATA_RETENTION.md)을 참고하세요. |
| `AUTO_ANALYZE_TOPICS` | `false` | 수동 `pipeline`의 기본 GPT 분석·게시 여부. `schedule`은 이 값과 별개로 KST 00·03·06·09·12·15·18·21시에 Manager와 분야 Agent의 전체 주기를 실행합니다. |
| `AUTO_ANALYZE_RESEARCH_TOPICS` | `false` | 공개 피드와 분리된 연구 worker의 자동 판정 여부. |
| `MIN_COMMENTS_PER_ARTICLE` | `50` | 공개 분석 후보의 기사당 최소 댓글 수. |
| `MIN_COMMENTS_BY_CATEGORY` | `{"culture":0,"sports":0,"tech_science":0}` | 해당 분야의 공개 댓글 최소값을 별도로 설정합니다. 연구 코호트 기준과는 별개입니다. |
| `TOPICS_PER_CATEGORY` | `10` | 카테고리당 탐지할 최대 이슈 후보 수. |
| `PUBLISHED_TOPICS_PER_CATEGORY` | `8` | 카테고리당 분석·게시할 최대 적격 이슈 수. |
| `REQUIRE_BOTH_PERSPECTIVES` | `false` | 근거와 이슈 가치가 있으면 한쪽·중립·비정치적 이슈도 게시합니다. `true`일 때만 양측 주장을 필수로 요구합니다. |
| `FEED_TIMEZONE` | `Asia/Seoul` | 오늘의 피드 날짜와 예약 시각 기준. |
| `HOME_AUTO_REFRESH_SECONDS` | `60` | 로컬 DB·API UI의 자동 조회 및 홈 캐시 재사용 주기. `.env` 적용. 상세 캐시는 1시간 유지. |
| `TOPIC_REFRESH_HOURS` | 사용 안 함 | 예약은 `MANAGER_CYCLE_HOURS`에 따른 정각 cron이며 기존 `.env`에 이 변수가 남아 있어도 무시합니다. |
| `REDIS_URL`, `REDIS_PORT`, `FEED_CACHE_NAMESPACE` | 로컬 Redis URL, `6379`, 빈 값 | `REDIS_URL`은 캐시 연결 주소입니다. namespace가 비어 있으면 `DATABASE_URL`별로 캐시 키가 자동 분리됩니다. 같은 DB에 앱·worker가 서로 다른 URL로 접속할 때만 양쪽에 동일한 고유 namespace를 설정하세요. 서로 다른 DB에는 같은 값을 쓰지 마세요. Redis가 없으면 DB에서 읽습니다. |

## 소스와 댓글

| 변수 | 역할 |
| --- | --- |
| `SOURCES_FILE` | 수집 목록 YAML 경로 (`config/sources.yaml`). `enabled`, 검색어, `max_items`, 본문 수집 여부는 이 파일에서 설정합니다. |
| `GOOGLE_NEWS_LANGUAGE`, `GOOGLE_NEWS_COUNTRY`, `GOOGLE_NEWS_EDITION` | Google News 검색 언어·국가·에디션. |
| `COMMENT_INBOX_DIR`, `AUTO_IMPORT_COMMENT_FILES` | 허용된 JSON/JSONL 댓글 파일의 입력 경로와 자동 적재 여부. |
| `AUTO_COLLECT_NAVER_COMMENTS`, `AUTO_DISCOVER_NAVER_COMMENT_CANDIDATES` | NAVER 댓글 수집과 랭킹 기반 후보 확보 여부. |
| `NAVER_COMMENT_RANKING_URL`, `NAVER_COMMENT_TEMPLATE_ID` | 댓글 후보 페이지와 댓글 수집 템플릿. |
| `NAVER_COMMENT_CANDIDATE_MAX_ARTICLES`, `NAVER_COMMENT_MAX_ARTICLES_PER_RUN` | 실행당 후보·댓글 수집 기사 수 상한. |
| `NAVER_COMMENT_PAGE_SIZE`, `NAVER_COMMENT_MAX_PER_ARTICLE` | API 페이지 크기와 기사당 수집 상한. |
| `NAVER_COMMENT_CHECK_TTL_MINUTES`, `NAVER_COMMENT_REQUEST_DELAY_SECONDS` | 재확인 간격과 요청 지연. 정치·국제·사회·경제 Agent는 회차마다 댓글을 다시 확인하므로 TTL 대기를 생략합니다. 자동 수집을 끄는 설정은 유지합니다. |
| `REQUEST_TIMEOUT_SECONDS`, `LOOKBACK_HOURS` | 수집 네트워크 제한과 수동 수집·탐지 시간창. 네 분야 Agent도 최근 시간창(기본 24시간)을 사용하며 원문 보관 기간 이내로 제한합니다. 다른 분야는 해당 회차의 짧은 범위를 사용합니다. |

소스별 수집 설정은 [멀티 플랫폼 수집](MULTI_PLATFORM_COLLECTION.md)에, 댓글 처리 단계는 [파이프라인](PIPELINE.md)에 설명되어 있습니다.

## LLM 분석

| 변수 | 역할 |
| --- | --- |
| `OPENAI_EXTRACT_MODEL`, `OPENAI_SYNTHESIS_MODEL`, `OPENAI_VERIFY_MODEL` | 기사 정보 추출, 이슈 종합, 근거 검증 모델. |
| `OPENAI_STANCE_MODEL`, `OPENAI_COMMENT_MODEL` | 주장 관점 및 댓글 분석 모델. |
| `ANALYSIS_PROMPT_VERSION`, `OPINION_PROMPT_VERSION` | 프롬프트 변경을 추적하고 캐시를 구분하는 버전 문자열. |
| `MAX_ARTICLE_CHARS`, `ANALYSIS_MAX_ARTICLES` | 기사 입력 길이와 이슈당 분석 기사 수 제한. |
| `COMMENT_BATCH_SIZE`, `COMMENT_RELEVANCE_THRESHOLD` | 댓글 처리 묶음 크기와 관련도 기준. |
| `MAX_COMMENTS_SENT_TO_GPT_PER_TOPIC` | 여러 기사에서 모은 댓글 중 이슈당 GPT로 보내는 최대 개수. DB 저장 상한과 다릅니다. |
| `ANALYSIS_JOB_TIMEOUT_MINUTES` | 분석 작업 선점 만료 시간. |

모델 이름은 계정에서 사용 가능한 것으로 설정합니다. 입력량을 늘리면 호출 비용과 시간이 늘어납니다.
공개 기사·관점·댓글의 기본 모델은 `gpt-6-luna`이며 구조화 분석은 `none`으로 호출합니다.
Manager는 `MANAGER_MODEL=gpt-6-sol`, `MANAGER_REASONING_EFFORT=medium`으로 탐색·주요 편집을 수행합니다.
Agent의 웹 탐색은 `AGENT_SEARCH_MODEL=gpt-6-luna`, `AGENT_SEARCH_REASONING_EFFORT=medium`입니다.
`status --agent`도 Manager 모델을 사용합니다. 연구 모델·판정 버전은 별도 설정을 유지합니다.
운영자 암호 `ADMIN_PASSWORD`, 분야별 동시 실행 수·시간 예산·검색 확장 및 공개 댓글 기준은
[분야별 Agent 설정과 적용](CATEGORY_AGENTS_UPGRADE.md)에 정리했습니다.
모델 선택과 재분석 절차는 [모델 비교와 전환](MODEL_EVALUATION.md)을 참고하세요.

## Manager·분야 Agent

| 변수 | 기본값 | 역할 |
| --- | --- | --- |
| `CATEGORY_AGENTS_ENABLED` | `true` | 정기 예약과 조건에 맞는 수동 pipeline의 Manager 경로 |
| `CATEGORY_AGENT_WORKERS` | `7` | 작업 슬롯 상한. rolling_two 기본 모드의 실제 동시 분석은 min(값, 2) |
| `CATEGORY_COLLECTION_WORKERS` | `2` | 전 분야 수집·댓글·군집의 병렬 수. worker 상한 이내. 0이면 기존 순차/혼합 모드는 수집부터 분야별 실행. rolling_two에서는 수집 슬롯 1·전 분야 수집 장벽 유지 |
| `COLLECTION_PROVIDER_INTERVAL_SECONDS` | `0.25` | 같은 호스트·로그 경로의 NAVER/Daum/Google별 HTTP 요청 시작 간격. 429/503 Retry-After도 공유. 0이면 비활성 |
| `MANAGER_CYCLE_HOURS` | `6` | KST 00·06·12·18시 예약. 값 2·3·6을 지원한다. 기존 `.env`의 3은 직접 6으로 변경해야 한다 |
| `CATEGORY_AGENT_EXECUTION_MODE` | `rolling_two` | 전 분야 수집 종료 후 최대 두 분석 슬롯 유지·완료 시 다음 분야 투입. sequential/혼합/전체 parallel도 명시적 선택 가능 |
| `CATEGORY_AGENT_TIMEOUT_MINUTES` | `165` | 실제 Manager 시작부터 전체 회차 예산. 분야별 배분·구간 끝 조기 종료 없음. 종료 정리 최대 15초, 마지막 주요 편집은 예산 종료 후 최대 120초 |
| `MANAGER_MODEL`, `MANAGER_REASONING_EFFORT` | `gpt-6-sol`, `medium` | 사전 탐색·주요 이슈 및 분야 실시간 브리핑 편집 |
| `AGENT_SEARCH_MODEL`, `AGENT_SEARCH_REASONING_EFFORT` | `gpt-6-luna`, `medium` | 분야별 웹 탐색 |
| `AGENT_WEB_SEARCH_ENABLED` | `true` | Manager·Agent 웹 탐색 사용 |
| `AGENT_SEARCH_TIMEOUT_SECONDS` | `120` | Agent 검색 제한 및 Manager 7개 분야 사전 탐색의 공통 시간 예산 |
| `AGENT_SEARCH_MAX_TOOL_CALLS` | `2` | 한 웹 탐색 요청의 도구 호출 상한. 검색 문맥은 low |
| `AGENT_MAX_EXTRA_QUERIES` | `3` | 실행 중 기본 검색어에 더할 분야별 추가 검색어 상한 |
| `MANAGER_AGENT_LOG_DIR` | `logs` | 프로젝트 루트 기준의 자체 로그·공통 요청 대기열 경로 |
| `ADMIN_PASSWORD` | 빈 값 | 운영자 페이지 암호. 빈 값이면 접근 비활성. [비밀번호 설정 명령](CATEGORY_AGENTS_UPGRADE.md#운영자-비밀번호-설정) |

예약 시각은 기본 6시간 정각이며 `.env`의 `TOPIC_REFRESH_HOURS`로 바꾸지 않는다. 시간대 버튼은 주요 메뉴에만 ✦ 새벽 → ☀ 아침 → ◷ 오후 → ☾ 저녁 순서다. 분야는 날짜 전체 누적·실시간 브리핑이다. 주요·분야 게시 시각은 [시간표](LIVE_BRIEFING_UPDATE.md)를 따른다. 설정 변경 뒤에는 해당 설정을 읽는 실행 프로세스를 재시작한다. 로그와 보고서는 [조회 명령](MANAGER_AGENT_LOGS.md)을 참고한다.

실행 순서, 단계 예산, 공유 API 제한과 기존 `.env` 적용은 [실행·API 복구 안내](AGENT_EXECUTION_AND_API_RECOVERY.md)에 있다. 기존 `.env`에 이전 모드·예산이 있으면 새 기본값보다 우선한다. `python scripts/configure_category_agents.py --runtime-only --write`는 실행 설정 다섯 개만 갱신하고 모델·암호·댓글 하한을 유지한다. `runtime-info`로 실제 적용을 확인한다.

## 연구 코호트

| 변수 | 역할 |
| --- | --- |
| `RESEARCH_COHORT_TARGET` | Division·Severity·복합 점수가 정의된 독립 issue family 목표 수 (`200`, 적격 `one_sided` 및 Severity 0 포함). |
| `RESEARCH_MIN_RAW_COMMENTS` | 본문 또는 요약이 있는 기사에서 필요한 원댓글 수 (`150`). 공개 게시의 `MIN_COMMENTS_PER_ARTICLE`과 별개입니다. |
| `RESEARCH_MIN_RELEVANT_COMMENTS`, `RESEARCH_MIN_ORIENTATION_COMMENTS`, `RESEARCH_CONFIDENCE_THRESHOLD` | 이름은 유지하지만 v4의 첫 값은 **기사 관련 댓글 수가 아닌 기사 관련도 판정이 있고 신뢰도 기준을 통과한 댓글 수** (`100`)입니다. 기사 관련도 낮은 댓글도 연구에 포함합니다. 두 번째는 각 정치 방향 경고 기준 (`20`)입니다. |
| `RESEARCH_JUDGE_MODEL`, `RESEARCH_JUDGE_PROMPT_VERSION`, `RESEARCH_COMMENT_BATCH_SIZE` | 모델, 기사 관련도 판정이 추가된 `research-comment-judgement-v2`, 배치 크기. |
| `RESEARCH_METRIC_VERSION`, `RESEARCH_SAMPLING_VERSION`, `RESEARCH_BOOTSTRAP_SAMPLES` | `division-severity-v4`, 표본 방법 버전, 토픽 내부 bootstrap 횟수. 기존 v3 점수를 v4와 합치지 않습니다. |
| `RESEARCH_TOPICS_PER_RUN`, `RESEARCH_MAX_RUNTIME_MINUTES`, `RESEARCH_JOB_TIMEOUT_MINUTES` | 연구 worker의 한 번 실행 상한과 작업 만료. |
| `RESEARCH_REFRESH_HOURS`, `RESEARCH_SCHEDULE_MINUTE` | 연구 worker 예약 간격과 분. |
| `RESEARCH_FAMILY_DEDUP_VERSION`, `RESEARCH_FAMILY_WINDOW_HOURS` | 이슈 family 중복 판정 버전과 시간창. |
| `RESEARCH_FAMILY_SIMILARITY_THRESHOLD`, `RESEARCH_FAMILY_REVIEW_THRESHOLD`, `RESEARCH_FAMILY_CROSS_CATEGORY_SIMILARITY_THRESHOLD` | 유사도 임계값. 검토 임계값은 자동 일치 임계값 이하여야 합니다. |
| `RESEARCH_COMMENT_ENGAGEMENT_FRACTION` | 연구 댓글 표본의 반응 기반 구성 비율. |

[코호트 운영](RESEARCH_COHORT.md)과 [지표 정의](DIVISION_SEVERITY_SCORE.md)에 표본과 산식이 있습니다. 코호트 200개는 목표치이며 현재 완료한 통계 결과가 아닙니다.
기존 `.env`에 v1 judge 또는 v3 지표 값이 적혀 있다면 두 버전 값을 명시적으로 v2/v4로 변경해야 합니다. v1 판정에는 기사 관련도 값이 없어 단순 지표 재계산으로 v4를 만들 수 없습니다. 먼저 `analyze-research --limit 1`로 새 판정과 비용을 확인하세요.

## 중복 판정, 이전, 백업

| 변수 | 역할 |
| --- | --- |
| `DECISION_LEDGER_ENABLED`, `DECISION_LEDGER_VERSION` | 후보 반려·보류 및 중복 판정의 재사용 여부와 판정 버전. |
| `DECISION_TITLE_SIMILARITY_THRESHOLD`, `DECISION_TITLE_REVIEW_THRESHOLD` | 제목 자동 유사·검토 임계값. 검토 값은 자동 유사 값 이하여야 합니다. |
| `DECISION_EMBEDDING_ENABLED`, `DECISION_EMBEDDING_MODEL`, `DECISION_EMBEDDING_SIMILARITY_THRESHOLD` | 로컬 임베딩 중복 검사 활성화, 모델과 임계값. 사용 시 `.[embedding]` 의존성을 설치합니다. |
| `DECISION_CANDIDATE_LIMIT` | 중복 비교 후보 상한. |
| `DECISION_INSUFFICIENT_COMMENTS_RETRY_MINUTES`, `DECISION_ONE_SIDED_RETRY_MINUTES`, `DECISION_ANALYSIS_FAILURE_RETRY_MINUTES` | 각 보류 사유의 재시도 TTL. |
| `AUTO_DEDUPE_PUBLISHED_TOPICS` | 게시된 이슈 family 중복 정리 여부. |
| `MIGRATION_SOURCE_URL`, `POSTGRES_DATABASE_URL` | SQLite 원본과 PostgreSQL 이전·관리 대상 URL. 앱에서 조회할 DB는 언제나 `DATABASE_URL`로 별도 확인합니다. |
| `LOCAL_POSTGRES_BACKUP_DIR`, `LOCAL_POSTGRES_BACKUP_RETENTION_DAYS`, `LOCAL_POSTGRES_COMPOSE_FILE` | 로컬 백업 저장소, 보존 기간(새 예시 3일), Compose 파일. 기존 `.env`의 값은 그대로 적용됩니다. |

[판정 원장](DECISION_LEDGER.md), [DB 이전](POSTGRES_MIGRATION.md), [백업·복원](LOCAL_POSTGRES_BACKUP.md)을 참고하세요.

### Hugging Face 모델 다운로드 인증 (선택)

로컬 임베딩이 활성화되어 있거나 이슈 탐지에 `embedding` 방식을 선택하면
`sentence-transformers`가 Hugging Face Hub에서 모델을 확인하거나 내려받습니다.
수집 단계에서 `unauthenticated requests` 또는 `HF_TOKEN` 경고가 보이더라도
작업 실패를 뜻하지는 않습니다. 인증 없이도 공개 모델을 사용할 수 있지만,
반복 요청이 많다면 인증해 계정의 Hub 요청 한도를 적용받는 편이 좋습니다.
이 토큰은 NAVER·Daum 기사 수집이나 OpenAI 분석용 키가 아닙니다.

Hugging Face 설정에서 **Read** 토큰을 발급한 뒤, worker를 실행하는 동일한
OS 사용자(예: Ubuntu의 `ubuntu`)로 로그인합니다. Fine-grained 토큰을
사용한다면 읽기 전용 권한을 선택합니다. Write·Inference 권한은 필요 없습니다.

```bash
hf auth login   # 안내에 따라 토큰 입력; 명령줄 인자로 토큰을 쓰지 않음
hf auth whoami  # 로그인 사용자 확인
```

`hf` 명령이 없다면 활성화된 가상환경에 `huggingface_hub`가 설치됐는지 확인합니다.
토큰을 파일에 저장하지 않고 실행 환경으로 전달하려면 worker 시작 전에
`HF_TOKEN` OS 환경변수를 설정할 수도 있습니다. 현재 `Settings`는 `.env`를
읽지만 그 내용을 OS 환경변수로 내보내지 않으므로, **`.env`에 `HF_TOKEN`만
추가하는 방법은 이 코드에서 인증을 보장하지 않습니다.** 로그인 방식이 가장
간단합니다. 이미 실행 중인 백그라운드 프로세스는 새 환경변수를 물려받지
않으므로, 이후 시작하는 작업부터 적용하세요. 토큰을 Git·로그에 남기지 마세요.

## Ubuntu와 EC2의 단일 Compose 파일

EC2에서도 같은 `.env.example`과 `compose.yaml`을 사용합니다. 한 서버 테스트에서는
DB·Redis·Nginx를 함께 띄우고, 분리 운영에서는 서버 역할에 필요한 Compose 서비스만
선택합니다. `PROGCONS_HTTP_PORT`는 Nginx가 듣는 포트입니다.
[Ubuntu·AWS 배포](UBUNTU_AWS_DEPLOYMENT.md)를 참고하세요.

## Manager·Agent 공통 API 요청 조절 (0.16.36)

| 변수 | 기본값 | 역할 |
| --- | --- | --- |
| `OPENAI_MAX_CONCURRENT_REQUESTS` | `2` | 호스트·로그 경로·API 키를 공유하는 프로세스의 전체 API 동시 호출 수. 병렬 수집의 사전 GPT 탐색에도 적용 |
| `OPENAI_TOKENS_PER_MINUTE` | `180000` | 같은 키의 모든 모델·프로세스가 공유하는 60초 추정 예약 예산. 서버 모델/프로젝트 한도·잔여량도 적용. 실제 Limits보다 낮게 설정 |
| `OPENAI_REQUESTS_PER_MINUTE` | `60` | 같은 키의 모든 모델·프로세스가 공유하는 로컬 요청 상한. 서버 한도가 더 낮으면 감산 |
| `OPENAI_REQUEST_TIMEOUT_SECONDS` | `120` | 일반 구조화 API의 HTTP 응답 제한(초) |
| `OPENAI_REQUEST_WAIT_SECONDS` | `600` | 구조화 요청 한 건의 대기열·호출·재시도 전체 예산(초) |
| `OPENAI_MAX_OUTPUT_TOKENS` | `12000` | 사용자 전체 출력 상한. Luna 분석은 스키마별 제한, 댓글은 1000+500×개수, Manager 브리핑/주요 선택은 최대 8000. 일반 분석의 상한 부족 시 한 번 확장 가능 |
| `OPENAI_COMMENT_REQUEST_BATCH_SIZE` | `10` | 댓글 실제 API 요청 크기. 공개 분석은 실제 배치마다 캐시 저장, 실패 배치만 축소하고 모든 ID·맥락·원래 요청 시간 예산 보존 |
| `AGENT_SEARCH_TIMEOUT_SECONDS` | `120` | 분야 탐색의 대기·HTTP·재시도 전체 예산. Manager 사전 탐색은 7개 분야 공통 120초 |

한도는 서버가 강제하는 값과 다를 수 있다. 다른 앱·호스트의 사용량은 이 호스트의 SQLite 대기열에 포함되지 않는다. 요청 조절은 `OpenAIResponsesGPT`를 사용하는 Manager·Agent·수동 공개 분석·연구 경로에 적용된다. `status --agent`의 복구 제안은 별도의 직접 SDK 호출이다. 429 대기 시간은 공유하며 재시도 시 토큰 소비도 예산에 남긴다. 현재 수집·분석·시간 예산과 적용은 [15·16회차 병렬 분석](CYCLE15_16_PARALLEL_ANALYSIS.md), 기존 공유 상태·Windows 오류 처리는 [이전 API 복구 안내](AGENT_EXECUTION_AND_API_RECOVERY.md)를 따른다.

## 홈 공통 스냅샷 (0.16.54)

`HOME_SHARED_SNAPSHOT_ENABLED=true`가 기본이다. 공개 홈의 표시 개수 조합이 날짜·generation·시간 경계가 같은 스냅샷을 공유한다. `false`는 이전의 한도별 키/세 가지 예열 방식으로 돌아간다. Redis URL/용량/TTL/DB 스키마는 변경하지 않는다. 설정 변경 후 API와 UI를 재시작하며, 모델/수집/연구 정책에는 영향을 주지 않는다. [양쪽 비교·적용·되돌리기](PERFORMANCE_HOME_CACHE_OPTIMIZATION.md)를 참고한다.


## 검증된 로컬 조회 초기화 (0.16.57)

PROGCONS_LOCAL_BACKEND_LAZY=true가 코드 기본값이다. 캐시 적중 시 DB 의존성 준비를 미루며 미스·Redis 장애 시 기존 DB 경로로 초기화한다. false는 비교·복귀용으로 지원한다. 같은 서버의 Streamlit에는 PROGCONS_UI_FORCE_API=false, HOME_SHARED_SNAPSHOT_ENABLED=true를 사용한다. API/DB 접근이 분리된 원격 UI에서는 FORCE_API=true를 유지한다.

[0.16.57 적용 도구](OPTIMIZATION_APPLY_0_16_57.md)는 기존 .env를 백업한 뒤 위 세 항목과 빈 실험용 PROGCONS_READ_TRACE_FILE/RUN을 병합한다. 다른 항목은 보존한다. .env.example만 교체해서는 기존 .env가 바뀌지 않는다. 셸 export·서비스 환경변수는 .env보다 우선하므로 적용 안내의 해제·재시작 절차를 따른다. [A/B/B/A 결과](LOCAL_READER_INIT_ABBA_RESULTS_20261017.md)는 실제 0.16.56 측정이다.


## 선택 화면 지연 계측 (0.16.58)

PROGCONS_SCREEN_TRACE_FILE은 기본 빈 값이다. 설정하면 Streamlit 화면 구성 시간을 JSONL에 기록하고 숨겨진 완료 마커를 보낸다. PROGCONS_READ_TRACE_RUN과 부하기 --run-label을 동일하게 설정하고, 읽기 연결은 PROGCONS_READ_TRACE_FILE도 켠다. 부하기 --screen-timing은 새 마커를 기다리고 browser-timing.jsonl을 저장한다. [범위·한계·양쪽 실행 절차](PERFORMANCE_SCREEN_TIMING.md)를 따른다. 운영용 .env의 기본 값은 비워 두고 진단 때만 셸에서 켠다.


## 실험용 세션 유지 탐색 (0.16.59)

PROGCONS_UI_SESSION_NAVIGATION=false가 기본이다. true는 기존 Streamlit 메뉴·관점 보기 버튼의 콜백으로 공개 URL과 세션 상태를 함께 변경하는 후보이며 운영 성능 개선은 아직 검증 전이다. [기능 smoke·A/B 적용](PERFORMANCE_SESSION_NAVIGATION_AB.md)을 따른다. 기존 세 최적화는 유지한다. 업데이트 도구는 .env의 SESSION_NAVIGATION=false와 빈 SCREEN_TRACE_FILE도 병합하므로 총7개 관리 키를 갱신하고 다른 설정은 보존한다. B 실험의 export=true가 .env보다 우선하므로 종료 시 UI 중지·export 해제·재시작을 수행한다.
