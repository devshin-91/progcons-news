> 기존 설치·운영 상세를 보존한 문서입니다. 현재 프론트 통합과 A/B 시작점은 [통합 실행 안내](docs/FRONTEND_INTEGRATION_AB.md)입니다.

2026-10-18 React 전환 실측은 [별도 결과 문서](docs/performance/FRONTEND_AB_20261018.md)에 정리했습니다. 아래의 기존 Streamlit 내부 개선율과 합산하지 않습니다.

# Prog & Cons 뉴스 관점 분석

**0.16.65 무료 LLM·Luna Batch·유료 비상 백업 통합판**

- [Claude·Gemini 유료 비상 백업](docs/PAID_LLM_BACKUP.md): Luna를 사용할 수 없을 때 Haiku → Flash-Lite로 이어집니다.
- [무료 LLM 순환 적용 방법](docs/FREE_FIRST_LUNA_BATCH.md): OpenRouter → Groq → Gemini → Luna Batch. 현재 버전 기본 동작이며, 실제 키와 무료 계정 설정이 필요합니다.

- [전체 시나리오·통신·도구·최적화 종합 기록](docs/PERFORMANCE_END_TO_END_20261017.md)
- [지금 32GB에 적용할 절차](docs/OPTIMIZATION_APPLY_0_16_63.md): 기존 .env 보존·검증 설정 병합·API/UI 재시작. 16GB runner 2026-10-17.3은 유지합니다.
- 공유 스냅샷·직접 읽기·지연 초기화에 더해 `.env.example`과 업데이트 도구가 `PROGCONS_UI_SESSION_NAVIGATION=true`를 설정하고 실험 trace를 끕니다.
- 탐색 ABBA의 메뉴 평균 57.02%·상세 40.46% 감소, B2 TTL 예외와 표본 한계를 함께 기록했습니다. 과거 측정 명령을 다시 실행할 필요는 없습니다.

아래 버전별 소식은 당시의 개발 이력이며 현재 적용은 위 안내를 따릅니다.


2026-10-16 중간 정리: [통신 해결·서버/생성기 역할·API 실측·원래 3단계 시나리오의 진행 상태](docs/PERFORMANCE_CHECKPOINT_20261016.md)를 기록했습니다. 통신·API 기준값에 이어 1단계 기본 UI 흐름도 확인했습니다. [2·3단계 생성기 코드·실행 안내](docs/PERFORMANCE_LIFECYCLE_SCENARIOS.md)를 추가했습니다. 이후 세 UI 단계·3B 실행과 서버 관측까지 확인했고 위 실측 결과 문서에 정리했습니다.

2026-10-16 부하 테스트 문서 정리: [아키텍처·양쪽 실행 순서·모니터 로그 해석](docs/PERFORMANCE_SIMULATION.md)을 먼저 확인합니다. 상세 설정은 `docs/PERFORMANCE_SIMULATION_REFERENCE.md`로 분리했습니다. 서버 프로그램 코드는 유지합니다.


2026-10-15 설치 문서 개정 (코드 0.16.53 유지): [Ubuntu·WSL 준비부터 실행](docs/UBUNTU_SETUP.md), [init-db 이후 복원 충돌 해결](docs/LOCAL_POSTGRES_BACKUP.md#7-init-db-이후-복원-충돌-해결-ubuntu-bash)을 추가했습니다. DB·Redis → 신규 초기화 또는 백업 복원 → API·UI → Nginx → 예약 실행 순서로 진행합니다.

0.16.53 (2026-10-13 문서 수정): Nginx의 80번 포트를 기본 테스트 경로로 사용합니다. 8000·8501 직접 접속은 비교 실험입니다. 현재 로컬 실습은 32GB 노트북의 WSL2 Ubuntu를 서버로, 16GB Windows 노트북을 부하 생성기로 사용합니다. 서버 모니터는 Ubuntu용 monitor.sh를 사용하고 Windows 모니터는 별도 대안으로 유지합니다. Ubuntu용 모니터는 유지합니다. Docker 없는 전용 스탠드얼론 구성으로 전환하지 않습니다. [WSL2 서버·Windows 생성기 실행 안내](docs/PERFORMANCE_SIMULATION.md#1-아키텍처와-양쪽-역할)를 참고하세요.


0.16.52는 운영 구조에 맞춘 tmux 모니터링, 요청별 CSV·구간별 지연을 기록하는 `bench-read-api`, 읽기 전용 Playwright UI 테스트를 추가합니다. [실행 순서·PDF 예제 수정 이유·결과 해석](docs/PERFORMANCE_SIMULATION.md)을 먼저 확인하세요.

0.16.51은 KST 03·09·15·21시 작업과 06·12·18·익일00시 주요 이슈 공개를 분리합니다. 분야 글은 READY 완료 즉시 게시합니다. [기존 환경에 일정만 적용](docs/FIXED_BRIEFING_SCHEDULE.md), [댓글 정책·모델·연구 목표·확장 기술 결정](docs/OPTIMIZATION_DECISIONS_20261007.md)을 확인하세요.

0.16.50은 수집·제목 중복 검사와 중복 family 재집계를 개선한 버전입니다. [지연 요인·검증·적용](docs/SCHEDULE_PERFORMANCE_20261007.md)을 확인하세요.

호출별 연구 사용량 로그 보강판입니다. 적용 방법과 집계 명령은 [연구 사용량 기록](docs/RESEARCH_USAGE_LOGGING.md)을 확인하세요. 기존 .env와 누적 데이터를 유지합니다.


0.16.47은 같은 입력의 사이클 간 분석 재사용, 과거 게시물 링크 보존·복구, 실제 API 토큰 감사 로그와 크레딧 오류의 워커 간 일시 중단을 추가합니다. 6시간 주기와 조회 개선도 포함합니다. [사용량 분석·적용 순서](docs/USAGE_AND_HISTORY_FIXES.md)를 먼저 확인하세요.
기사·댓글을 수집하고 이슈별 관점과 근거를 분석하는 비공개 연구 PoC입니다. 기본 `research` 모드는 이전 수집·분석 흐름을 사용합니다. 공개 데모가 필요하면 `portfolio` 모드에서 가상 데이터를 사용할 수 있습니다.

## 무엇을 해결하나요?

한 이슈를 다룬 기사와 댓글은 여러 곳에 흩어져 있습니다. 이 프로젝트는 수집 입력을 이슈별로 묶고 양측의 관점을 비교합니다. 화면은 짧은 생성 요약·출처 링크·분석 결과를 보여주며 기사 본문과 댓글 원문은 제공하지 않습니다.

- 기존 NAVER·Google News·Daum 후보 발견과 댓글 수집·분석 경로 유지 (비공개 연구 환경)
- TF-IDF 기반 이슈 탐지, 선택적으로 SBERT와 HDBSCAN 사용
- 관점 분석과 내부 검증, 화면에는 출처 링크만 표시
- 분석 완료 이슈를 원자적으로 게시하고 날짜별 세로 브리핑 및 분야별 피드 표시
- 분열도·표현위험 두 점수가 정의된 독립 이슈 200개 연구 코호트 축적 (비율은 보조 지표)

**현재 상태:** `RIGHTS_PROFILE=research`에서는 기존 DB의 분석 결과가 화면에 표시됩니다. 외부 공개·상업 운영으로 전환하려면 입력 제공처별 수집·캐시·외부 LLM 전송·파생 결과 게시 조건을 따로 확인해야 합니다. 멘토의 비상업 개발 의견은 API 약관상 허락을 대신하지 않습니다. [출처별 검토](docs/PORTFOLIO_RIGHTS.md)

수집된 기사 본문·요약과 댓글 본문은 DB에서 **72시간 보관 후 삭제**합니다. 중복 판정 캐시는 7일 후 삭제합니다. 발행된 분석과 출처 메타데이터는 별도로 남으며, 저장된 워드클라우드·Knowledge Graph는 원문 만료 후에도 볼 수 있습니다. 새 원문 기반 분석·연구는 만료 전에 마쳐야 하며, 백업·과거 데이터·파일 인박스는 별도 정리가 필요합니다. [보관 정책과 실행 명령](docs/DATA_RETENTION.md)

## 기술과 구조

현재 코드 기준은 **0.16.65**, 문서 정리일은 **2026-10-17**입니다. [문서 안내](docs/README.md)에서 목적별 현재 운영 문서를 찾을 수 있습니다. 변경 이유와 이전 버전 기록은 [개발 이력](docs/DEVELOPMENT_HISTORY.md)에 모았습니다.

| 영역 | 사용 기술 |
| --- | --- |
| 언어·서버 | Python 3.11+, FastAPI (선택) |
| 화면 | Streamlit, Plotly |
| 데이터 | PostgreSQL 18, SQLAlchemy, Redis (선택적 피드 캐시) |
| 수집·분석 | httpx, RSS/HTML, scikit-learn, OpenAI Responses API |
| 선택 기능 | Playwright, sentence-transformers, HDBSCAN |
| 개발·검증 | Docker Compose, pytest, Ruff |

```mermaid
flowchart TD
    A["뉴스 후보 · 댓글"] --> B["정규화 · 중복 확인"]
    B --> C["임시 원문 캐시"]
    C --> D["이슈 탐지 · 후보 선정"]
    D --> E["LLM 관점 분석 · 내부 검증"]
    E --> F["게시 작업 · READY 릴리스"]
    F --> G["Streamlit · FastAPI"]
    C --> H["별도 연구 코호트 · 지표"]
    C --> I["기한 후 원문 삭제"]
```

| 운영 항목 | 현재 동작 |
| --- | --- |
| 주요 메뉴 시간대 버튼 | ✦ 새벽 00–06 → ☀ 아침 06–12 → ◷ 오후 12–18 → ☾ 저녁 18–00, 한국시간 |
| 메뉴 순서 | 주요 이슈 → 정치 → 국제 → 사회 → 경제 → 문화 → 스포츠 → IT·과학. 게시 수·작업 완료 순서와 무관하게 고정 |
| 주요 이슈 | Manager가 전 분야 최대 5개를 중요도순으로 확정. 03–06·09–12·15–18·21–00시 회차는 다음 브리핑 경계부터 공개 |
| 분야 목록 | Agent READY 확정 직후 표시. 선택 날짜 전체에서 최신순 누적. 시간대 버튼 없이 실시간 브리핑, Manager가 갱신 |
| 지속 이슈 | 정치·국제·사회·경제는 최근 24시간 기사의 댓글을 회차마다 갱신. 기사 또는 분석 댓글 입력이 바뀌면 재분석 |
| 작업과 API | 6시간 정각 예약. 기본 수집 최대 두 분야, 수집 종료 후 분석 최대 두 분야를 유지하며 완료 보고 시 다음 분야 투입. 공통 OpenAI 호출 최대 2·TPM/RPM 공유 |
| 모델 | 공개 분석·Agent 탐색은 gpt-6-luna, Manager는 gpt-6-sol. 연구 judge는 별도 설정 |
| 게시 기준 | 양측 관점 필수 기본값 false. 댓글 최소값은 정치·국제·경제·사회 50, 문화·스포츠·IT·과학 0 |
| 운영자 조회 | Manager·Agent 자체 로그와 개별 DB 보고서. `/admin` 상태는 실행 중 5초, 전체 보고서는 60초 갱신·열린 보고서 유지 |

스케줄러는 `research`와 권리 확인된 `licensed`에서 실행됩니다. 새 날짜의 빈 화면도 자정 직후에는 새벽을 기본 선택합니다. 상세 시간표는 [예약·게시 규칙](docs/LIVE_BRIEFING_UPDATE.md), 작업 구조와 기존 환경 적용은 [분야별 Agent 안내](docs/CATEGORY_AGENTS_UPGRADE.md), 화면과 읽기 구조는 [비즈니스 아키텍처](docs/BUSINESS_ARCHITECTURE.md)와 [화면 설계](docs/UI_UX_BRIEFING.md)를 참고하세요.

댓글 게시 하한은 연결 기사 하나의 실제 DB 댓글 수 기준입니다. 여러 기사 댓글의 합계가 아닙니다. 현재 분야별 50/0 설정과 이슈 게시·댓글 표본 조건을 분리하는 미적용 검토안은 [댓글 게시 기준](docs/COMMENT_PUBLICATION_POLICY.md)에 정리했습니다.

자동 조회는 기본 60초이며 홈 캐시도 조회 주기 안에서만 재사용합니다. 화면의 마지막 확인 시각과 실제 게시 갱신 시각은 구분됩니다. 탭 복귀 시의 운영자 조회, 네 분야의 지속 이슈 처리와 UI·API·schedule 재시작은 [자동 갱신·지속 이슈 안내](docs/CONTINUING_ISSUES_AND_REFRESH.md)를 참고하세요.

0.16.39는 12회차 로그에서 확인한 분야별 조기 종료·댓글 출력 중단·family 반복 등록을 수정합니다. [시간초과 원인·전체 inspect ID·복구](docs/CYCLE12_TIMEOUT_ANALYSIS.md)를 참고하세요. 기존 `.env`·DB를 유지하고 작업 종료·코드 교체 후 `python scripts/configure_category_agents.py --runtime-only --write`로 설정을 갱신합니다. `runtime-info`에서 버전 0.16.43·수집 2·분석 rolling_two(최대 2)·API 동시 2·공유 TPM/RPM·회차 예산 165분을 확인하고 API·UI·예약 프로세스를 다시 시작합니다.

0.16.37은 `.env`의 `MANAGER_CYCLE_HOURS=3`을 숫자로 변환하지 못해 API가 시작되지 않던 오류를 수정했습니다. 당시 3시간 운영의 설정 오류를 수정한 기록입니다. 현재 기본 주기는 6시간입니다. [설정 오류 수정과 적용](docs/API_STARTUP_CONFIG_FIX.md)

0.16.38은 DB 직접 연결을 선택해도 남아 있는 API 주소 때문에 API로 접속하던 오류를 수정했습니다. 조회 실패 시에도 상단 메뉴·재시도 버튼·60초 자동 조회를 유지합니다. [UI 연결 수정과 적용](docs/UI_CONNECTION_FIX.md)

## 한 서버에서 시작하기

`compose.yaml`은 PostgreSQL·Redis·Nginx 컨테이너를 실행한다. API·Streamlit·수집·분석은
호스트의 같은 Python 가상환경에서 실행한다. 기본 로컬 UI 확인은 8501 직접 접속,
두 노트북 부하 테스트는 Nginx 80번 진입점을 사용한다.

**순서:** OS·Docker 권한 → venv·`.env` → DB·Redis → 신규 초기화 **또는** 백업 복원
→ API·UI → Nginx → 화면 확인 → 필요한 경우 예약 실행.
Nginx 서비스에는 DB·Redis를 자동 시작하는 의존성 설정이 없다.

| 환경 | 처음부터 따를 안내 |
| --- | --- |
| Ubuntu PC·EC2·WSL2 Ubuntu | [Ubuntu 설치·Docker 권한·DB 준비·Nginx 시작](docs/UBUNTU_SETUP.md) |
| Windows PowerShell + Docker | 아래 Windows 절차 |
| 기존 서버 코드 교체 | [누적 데이터 보존](docs/UPGRADE_DATA_PRESERVATION.md), [Ubuntu·AWS 코드 교체](docs/UBUNTU_AWS_DEPLOYMENT.md) |
| 기존 백업 복원 | [백업·복원](docs/LOCAL_POSTGRES_BACKUP.md). 복원 전 `init-db` 실행 생략 |

### Windows: 가상환경·설정·DB 준비

Python 3.11 이상과 Docker Desktop·Compose를 준비한다. `.env.example`을 `.env`로
복사하고 DB 계정·암호·포트와 필요한 API 키를 편집한다. 기존 `.env`는 덮어쓰지 않는다.
Docker DB의 `POSTGRES_USER`·`POSTGRES_DB`·`POSTGRES_PASSWORD`·`POSTGRES_PORT`를
`DATABASE_URL`·`POSTGRES_DATABASE_URL`과 맞춘다.

```powershell
if (-not (Test-Path .env)) { Copy-Item .env.example .env }
if (-not (Test-Path venv)) { py -3 -m venv venv }
. .\venv\Scripts\Activate.ps1
python -m pip install -e ".[ui,api]"
docker compose -f compose.yaml config --quiet
docker compose -f compose.yaml up -d db redis
docker compose -f compose.yaml ps
python -m progcons.cli db-info
```

DB·Redis가 healthy이고 DB 연결 대상이 맞는지 확인한 뒤 **한 경로만** 선택한다.

| DB 상태 | 실행 |
| --- | --- |
| 백업 없이 신규 시작 | `python -m progcons.cli init-db` |
| 기존 `.dump` 가져오기 | [복원 명령](docs/LOCAL_POSTGRES_BACKUP.md#3-복원). 먼저 `init-db`나 앱을 실행하지 않음 |
| 기존 DB 그대로 사용 | 초기화·복원 없이 조회·앱 시작 단계로 진행 |

`init-db` 이후 `topics_pkey` 의존성 오류가 나면
[새 DB로 복원 후 교체](docs/LOCAL_POSTGRES_BACKUP.md#7-init-db-이후-복원-충돌-해결-ubuntu-bash)를 따른다
(해당 명령은 Ubuntu Bash용). Docker의 볼륨을 지워 해결하지 않는다.
Windows 자체 PostgreSQL을 사용하면 위 `up -d db redis`를 `up -d redis`로 바꾸고
기존 PostgreSQL `DATABASE_URL`을 유지한다.

### 로컬 UI 직접 확인

DB 준비를 마친 후 `.env`에 `PROGCONS_UI_FORCE_API=false`를 설정한다.
API 주소가 남아 있어도 DB 직접 연결을 우선한다.
아래 두 실행 방식 중 하나를 선택한다. **처음 설치할 때도 바로 백그라운드로 시작할 수
있으며, 포그라운드 실행을 먼저 할 필요는 없다.**

터미널에서 직접 실행하고 시작 로그를 볼 경우:

```powershell
python -m streamlit run streamlit_app.py --server.address=127.0.0.1
```

첫 실행에 `Welcome to Streamlit!`과 `Email:`이 나오면 이메일을 입력하지 않고 Enter를
눌러 진행할 수 있다. 이 안내도 생략하려면 위 명령에 `--server.headless=true`를 붙인다.

처음부터 백그라운드로 실행할 경우 (PowerShell·Ubuntu Bash 공통):

```bash
python -m progcons.cli background start ui --server.address=127.0.0.1 --server.port=8501 --server.headless=true
python -m progcons.cli background status ui
```

`--server.headless=true`는 첫 실행의 이메일 입력 안내와 브라우저 자동 열기를 생략한다.
백그라운드에는 입력할 터미널이 없으므로 이 옵션을 명시한다. 이는 UI의 웹 접속을 막는
설정이 아니다. 실행 명령의 성공·PID 존재와 HTTP 준비 완료도 구분한다. Windows는
`Invoke-RestMethod http://127.0.0.1:8501/_stcore/health`, Ubuntu는
`curl -fsS http://127.0.0.1:8501/_stcore/health`로 `ok`를 확인한다.

브라우저는 `http://127.0.0.1:8501`에서 연다. 두 실행 방식을 동시에 사용하지 않는다.
다음 Nginx 방식으로 전환하려면 포그라운드는 `Ctrl+C`, 백그라운드는
`python -m progcons.cli background stop ui`로 종료한 뒤 새 옵션으로 시작한다.
UI 확인만 할 때 수집·분석을 실행할 필요는 없다.

### Nginx 사용: DB·Redis → API·UI → Nginx

Ubuntu는 [Ubuntu용 전체 실행 순서](docs/UBUNTU_SETUP.md#5-apiui-시작-후-nginx-시작)를 사용한다.
아래는 Windows PowerShell이며, 앞의 venv·`.env`·DB 신규/복원 선택을 마친 상태에서 실행한다.
DB·Redis 시작 명령을 포함하므로 nginx만 실행해 빈 의존 서비스를 놓치지 않도록 한다.
Windows 자체 DB를 쓴다면 이 절에서도 `up -d db redis` 대신 `up -d redis`를 사용한다.

`.env` 설정:

```dotenv
PROGCONS_API_UPSTREAM=host.docker.internal:8000
PROGCONS_UI_UPSTREAM=host.docker.internal:8501
PROGCONS_API_URL=http://127.0.0.1:8000
PROGCONS_UI_FORCE_API=true
```

```powershell
docker compose -f compose.yaml up -d db redis
docker compose -f compose.yaml ps
python -m progcons.cli db-info
python -m progcons.cli background start api --host 0.0.0.0 --root-path /api
python -m progcons.cli background start ui --server.address=0.0.0.0 --server.headless=true
python -m progcons.cli background status all
Invoke-RestMethod http://127.0.0.1:8000/ready
Invoke-RestMethod http://127.0.0.1:8501/_stcore/health
docker compose -f compose.yaml up -d nginx
docker compose -f compose.yaml ps
Invoke-RestMethod http://127.0.0.1/api/ready
Invoke-RestMethod http://127.0.0.1/_stcore/health
```

시작 직후 연결이 거부되면 로그에서 준비 완료를 확인한 뒤 상태 확인 명령을 다시 실행한다.
UI 로그가 `Email:`에서 끝나고 8501 연결이 거부되면
[첫 실행 이메일 안내 해결](docs/BACKGROUND_JOBS.md#첫-실행-이메일-안내에서-ui가-시작되지-않을-때)을 따른다.
UI는 `http://127.0.0.1/`, API 문서는 `http://127.0.0.1/api/docs`에서 연다.
API·UI는 호스트 프로세스이므로 `docker compose ps`에 나오지 않는다.
Nginx 컨테이너가 호스트에 접속하므로 API·UI를 `0.0.0.0`에 바인딩한다.
EC2·LAN 방화벽에서는 8000·8501을 외부에 열지 않고 80을 테스트 PC IP에만 허용한다.
[백그라운드 작업](docs/BACKGROUND_JOBS.md)과 [두 노트북 테스트](docs/PERFORMANCE_SIMULATION.md)를 참고한다.

화면 확인 후 수집·분석을 예약할 경우에만 `python -m progcons.cli background start schedule`을 실행한다.
읽기 부하 테스트만 할 때는 schedule을 시작하지 않는다. `pipeline --analyze`·`prepare-feed`는
OpenAI API를 호출하므로 설치 확인을 위해 실행할 필요는 없다.

매번 폴더 이동과 가상환경 활성화를 반복하지 않으려면 Ubuntu Bash·Windows PowerShell의
[`news` 바로가기 설정](docs/TERMINAL_SHORTCUTS.md)을 사용하세요.

공개 발표에는 `.env`에서 `RIGHTS_PROFILE=portfolio`를 선택해 가상 데이터를 표시할 수 있습니다. 비공개 연구 환경의 원문도 화면·API에는 재게시하지 않습니다. [권리 범위와 전환 절차](docs/PORTFOLIO_RIGHTS.md)

## 외부 공개를 검토할 때

1. 별도 `DATABASE_URL`과 저장 데이터의 권리 범위를 확인합니다. 기존 비공개 연구 DB와 Redis 캐시를 그대로 공개하지 않습니다.
2. `config/sources.yaml`의 허용된 직접 제공 소스(RSS/HTML)에 권리 문서와 허용 도메인, 저장·로컬 분석·외부 LLM 입력·공개 허용 여부를 각각 기록합니다. NAVER·Daum 검색 결과의 AI 활용은 공식 정책에 제한이 있어 공개용 `licensed` 경로에서 차단됩니다.
3. `.env`의 `RIGHTS_PROFILE=licensed`, `RIGHTS_DATASET_CONFIRMED=true`를 설정합니다. 댓글 사용 권한도 확인한 경우에만 `RIGHTS_COMMENTS_CONFIRMED=true`를 설정합니다.
4. PostgreSQL을 준비하고 `python -m pip install -e ".[ui,api,embedding]"`, `python -m progcons.cli init-db`, `python -m progcons.cli pipeline`, `python -m progcons.cli prepare-feed` 순서로 실행합니다. 상세 환경과 배포 방법은 [환경변수 설명](docs/ENVIRONMENT.md)과 [Ubuntu·AWS 배포](docs/UBUNTU_AWS_DEPLOYMENT.md)를 참고하세요.

**분석 비용 및 입력 조건:** `prepare-feed`와 `pipeline --analyze`는 OpenAI API를 호출합니다. 분야별 댓글 기준과 기사 근거·이슈 가치를 확인합니다. 기본 댓글 최소값은 정치·국제·경제·사회 50개, 문화·스포츠·IT·과학 0개이며 양측 관점은 필수가 아닙니다. 적격 후보가 없으면 첫 실행 후에도 피드가 비어 있을 수 있습니다. DB를 복원할 경우 `init-db` 대신 [백업·복원 안내](docs/LOCAL_POSTGRES_BACKUP.md)를 참고하세요.

게시 후보가 없거나 기존 게시 family·활성 판정에 모두 걸리면 분석을 `skipped`로
기록하고 선별 수치와 사유를 로그에 남깁니다. 이 경우 GPT 호출은 없습니다.
`[schedule] 완료`는 예약 작업의 종료 표시이므로 바로 앞의 게시 분석 상태도 확인하세요.

공개 분석·Manager·Agent·연구의 역할별 모델 설정, 결과 비교, 기존 이슈 재분석은
[모델 비교와 전환](docs/MODEL_EVALUATION.md)을 참고하세요.

이미 분석한 릴리스가 화면에 보이지 않거나 제외된 Topic을 확인하려면
[게시 분석 점검과 복구: 먼저 할 일](docs/FEED_RECOVERY.md)의 순서대로 확인하세요.
중단된 `running` 작업이 `building` 릴리스를 막는 경우에는 해당 문서의
`resume-feed <릴리스ID>` 절차를 사용합니다.

## Ubuntu·Windows 백그라운드 실행

`pipeline`, `prepare-feed`, `schedule`, 1회 Manager(`manager`), 연구 분석(`research`), API(`api`), Streamlit(`ui`)은 같은 `background` 명령으로 시작·조회·로그 확인·종료합니다.
각 작업의 옵션은 `start <작업>` 뒤에 그대로 붙입니다.

```bash
python -m progcons.cli background start prepare-feed --limit 5
python -m progcons.cli background status all
python -m progcons.cli background logs prepare-feed
python -m progcons.cli background stop prepare-feed
python -m progcons.cli background start research --limit 5
python -m progcons.cli background logs research
python -m progcons.cli background logs api
python -m progcons.cli background logs ui
python -m progcons.cli background stop ui
python -m progcons.cli background stop api
```

Manager·분야별 자체 로그는 정기·수동 실행 모두 저장하며 아래 명령으로 조회합니다. `--cycle-id`를 붙이면 특정 회차만 읽습니다.

```bash
python -m progcons.cli manager-logs --follow
python -m progcons.cli agent-logs politics --follow
python -m progcons.cli manager-status
python -m progcons.cli manager-report
python -m progcons.cli agent-report international
```

[백그라운드 작업 가이드](docs/BACKGROUND_JOBS.md)에 작업별 옵션, PID 확인,
중복 실행, 로그 관리와 Windows 로그인 시 예약 실행 방법을 정리했습니다.
Windows PowerShell에서도 위와 같은 `background` 명령을 사용합니다. 로그는
`logs/<작업>.log`, 프로세스 식별 정보는 `logs/<작업>.pid.json`에 기록됩니다.
예약 수집·분석은 `background start schedule`로 실행하고 재로그인 시 자동 시작하려면
`python -m progcons.cli windows-task install`을 사용합니다.

## 프로젝트 구조

| 경로 | 역할 |
| --- | --- |
| `src/progcons/collectors/`, `config/sources.yaml` | 수집기와 소스 설정 |
| `src/progcons/cli.py`, `pipeline.py`, `scheduler.py` | 명령어, 파이프라인, 예약 실행 |
| `src/progcons/category_agents.py`, `runtime_logs.py` | Manager·7개 분야 Agent, 개별 진행 로그·DB 보고서 |
| `src/progcons/models.py`, `db.py` | 데이터 모델과 DB 연결 |
| `src/progcons/topics.py`, `analysis_service.py`, `opinion_service.py` | 이슈 탐지와 분석 |
| `src/progcons/publishing.py`, `feed_service.py` | 게시 및 조회 |
| `src/progcons/research_*.py` | 별도 연구 코호트와 지표 |
| `streamlit_app.py`, `src/progcons/api.py` | 웹 화면과 API |
| `tests/`, `docs/`, `deploy/` | 테스트, 상세 문서, 배포 설정 |

## 상세 문서

[문서 안내](docs/README.md)는 설치·교체·예약·화면·장애·연구별 읽을 순서와 과거 패치 기록을 구분합니다.

- 운영 시작: [환경변수](docs/ENVIRONMENT.md) · [백그라운드 실행](docs/BACKGROUND_JOBS.md) · [Manager·Agent 로그와 보고서](docs/MANAGER_AGENT_LOGS.md)
- 기존 환경 교체·점검: [누적 데이터 보존](docs/UPGRADE_DATA_PRESERVATION.md) · [Agent 적용](docs/CATEGORY_AGENTS_UPGRADE.md) · [DB·Redis 조회](docs/DATA_INSPECTION.md) · [게시 복구](docs/FEED_RECOVERY.md)
- 설계와 결과: [비즈니스 아키텍처](docs/BUSINESS_ARCHITECTURE.md) · [검증 기록](docs/CATEGORY_AGENTS_VALIDATION.md) · [개발 이력](docs/DEVELOPMENT_HISTORY.md)

## 검증

```bash
python -m pip install -e ".[dev]"
python -m pytest -q
python -m ruff check src tests scripts_run_demo.py streamlit_app.py
```

pytest는 `tests/conftest.py`에서 테스트 프로세스의 Redis 연결만 끕니다. 따라서 위 명령은
`.env`에 `REDIS_URL`이 설정되고 Redis 컨테이너가 실행 중이어도 운영 캐시를 건드리지
않습니다. 캐시 동작은 별도의 Redis 테스트 대역으로 검증합니다. 실제 앱의 Redis 연결은
`prepare-feed` 또는 `warm-feed-cache` 실행과 UI 조회로 확인할 수 있습니다.
