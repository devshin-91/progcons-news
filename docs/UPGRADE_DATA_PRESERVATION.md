# 버전 교체 시 코드와 누적 데이터 구분

압축본의 파일을 새 버전으로 바꿀 때에는 **코드/기본 설정**과 **서버에서 생성한 상태**를
구분한다. 서버에서 실행한 DB와 작업 결과는 새 ZIP에 들어 있지 않다. 기존 데이터를 지키는
교체 절차는 [Ubuntu·AWS 배포 가이드](UBUNTU_AWS_DEPLOYMENT.md#기존-ec2에서-압축본-교체-postgresql-데이터-유지)를 따른다.

이 버전의 `.env.example`은 비공개 `research` 수집과 72시간 원문 정리를 선택한다.
기존 `.env`는 자동 갱신되지 않는다. 이전 `RIGHTS_PROFILE=portfolio`나
`AUTO_COLLECT_NAVER_COMMENTS=false`, `AUTO_DISCOVER_NAVER_COMMENT_CANDIDATES=false`를
계속 사용 중이라면 원하는 모드에 맞게 직접 수정한다. `SOURCE_CACHE_RETENTION_HOURS=72`,
`DECISION_CACHE_RETENTION_DAYS=7`, `LOCAL_POSTGRES_BACKUP_RETENTION_DAYS=3`도
확인한다. 첫 정리 전에 오래된 DB의 기사·댓글 원문이 삭제될 수 있으므로
[보관 정책](DATA_RETENTION.md)과 기존 백업을 살펴본다.

| 종류 | 예시 | 새 버전으로 교체할 때 |
| --- | --- | --- |
| 코드·문서·기본 설정 | `src/`, `streamlit_app.py`, `deploy/`, `docs/`, `compose.yaml`, `.env.example`, `config/sources.yaml` 기본본 | 새 압축본을 적용한다. 직접 수정한 수집 소스·Nginx 설정 등은 이전 파일과 비교해 필요한 값만 새 형식에 옮긴다. |
| 운영 환경 설정 | `.env`, OS 환경변수, 서버별 Compose 프로젝트 이름·볼륨 설정 | 기존 `.env`를 보존하고 새 옵션만 수동 반영한다. 서버별 비밀값을 `.env.example`로 덮지 않는다. |
| 원본 DB | Compose의 `progcons-postgres-18-data` 볼륨(실제 이름에 프로젝트 접두사 포함 가능) 또는 별도 PostgreSQL 서버 | 기존 DB/볼륨을 계속 사용한다. 새 폴더에서 `docker compose up -d db`하기 전에 프로젝트명·실제 볼륨명·`DATABASE_URL`을 확인한다. `down -v`를 실행하지 않는다. |
| DB 백업 | 프로젝트 `backups/`, `/home/ubuntu/progcons-db-backups`, 외장 드라이브 | 프로젝트 안의 백업은 복사하고 외부 경로의 백업은 그 자리에 유지한다. 백업은 현재 DB의 대체물이 아니다. |
| 로컬 입력·출력 | `data/comment_inbox/*.json(l)`, `data/research-report.json`, `data/research-family-audit.json`, 별도로 저장한 코호트 판정/보고서 JSON·CSV | 기존 `data/`와 사용자 지정 출력 경로를 보존한다. 보고서 파일은 DB 조회 결과의 스냅샷이며 DB 행으로 자동 재적재되지 않는다. |
| 실행 기록 | `logs/*.log`, `logs/archive/`, `logs/manager/`, `logs/agents/` 또는 `MANAGER_AGENT_LOG_DIR` 경로 | 작업을 중지하고 이전 로그를 보관한다. 새 버전의 `background start/restart`는 같은 이름의 이전 실행 출력을 `logs/archive/`로 옮긴 뒤 새 파일을 만든다. Manager·분야별 자체 로그와 회차별 로그는 누적 보존한다. Ubuntu의 `logs/*.pid`와 Windows의 `logs/*.pid.json`은 이전 실행 값이므로 새 폴더의 활성 PID로 복사하지 않는다. |
| 실행 환경 | `venv/`, `.venv/` | 새 소스 경로에 맞춰 다시 설치하거나 가상환경을 재생성한다. 실행 환경은 연구 결과를 저장하는 곳이 아니다. |
| 재생성 가능한 캐시 | Redis 피드 캐시 | DB가 원본이다. Redis 구성은 휘발성이므로 캐시 손실은 DB·코호트 결과 손실과 다르다. |

## 0.16.26 분야별 Agent 적용

기존 `.env`를 유지한 채 `python scripts/configure_category_agents.py --write --set-admin-password`로 새 공개 모델·Agent 옵션만 반영한다. `python -m progcons.cli upgrade-schema`는 Manager/Agent 테이블만 추가한다. DB 초기화·기존 연구 판정 변경은 필요 없다. Nginx의 `/admin` 경로도 반영하고 API·UI·schedule을 재시작한다. [명령어와 적용 순서](CATEGORY_AGENTS_UPGRADE.md)를 따른다.

위 명령은 0.16.26의 최초 Agent 도입 예시이며 모델 등 Agent 기본 설정도 함께 갱신한다. 현재 운영 설정을 보존하며 적용하려면 최신 [기존 환경 적용](CATEGORY_AGENTS_UPGRADE.md#기존-windowsubuntu-환경에-적용)과 [운영자 비밀번호 설정](CATEGORY_AGENTS_UPGRADE.md#운영자-비밀번호-설정)을 따른다. 최신 비밀번호 입력 예시는 `--runtime-only --set-admin-password --write`이며, 함께 변경되는 런타임 설정과 비밀번호만 수정하는 방법도 해당 안내에 명시했다.

## 연구 코호트의 원본과 JSON 파일

코호트가 **DB에 없는 구조가 아니다.** 기사·댓글 원자료는 `articles`, `topics`,
`topic_articles`, `comments`에 있고, 등록된 Topic은 `research_cohort_topics`, 중복을
합친 독립 이슈는 `research_topic_families`, 판정 작업은 `research_analysis_jobs`,
댓글별 판정은 `comment_analyses.result_json`, Division·Severity·복합 점수는
`topic_polarization_metrics`와 `components_json`에 있다. `data/research-report.json`은
`research-report`를 실행해 이 데이터를 조회해서 만든 **시점별 보고서**다. 분석을
아직 실행하지 않았다면 판정·점수 행이 0건인 것이 정상일 수 있다. 연구 테이블 자체가
없다면 별도의 스키마 확인이 필요하다.

새 연구 판정 버전은 기존 판정·지표 행을 지우지 않는다. 버전과 입력 해시가 다르면 새 행을
저장하며, 현재 버전 집계에는 그에 맞는 행만 사용한다. 예전 JSON 보고서는 비교·증거용으로
보존하되 이를 새 판정 결과로 간주하지 않는다. DB 백업에는 해당 DB에 **그 시점까지
저장된** 연구 행이 포함된다. JSON 파일은 별도 백업 대상이다.

보고서 이력을 남길 때는 같은 `data/research-report.json`에 반복 출력하지 말고
날짜가 들어간 새 파일로 저장한다. `>`로 같은 경로에 다시 출력하면 이전 JSON 파일이
덮어써진다. Ubuntu Bash 예시:

```bash
python -m progcons.cli research-report > "data/research-report-$(date -u +%Y%m%dT%H%M%SZ).json"
```

## 교체 전후 확인

1. 수집·분석·연구와 API·UI를 중지하고 `background status all`을 확인한다.
2. `python -m progcons.cli db-info`, `docker compose ls`, `docker compose ps db`와
   `docker inspect progcons-postgres --format '{{range .Mounts}}{{println .Name .Destination}}{{end}}'`로
   DB 대상과 볼륨을 기록한다. 별도 DB 서버라면 그 서버의 백업 절차를 사용한다.
3. DB 덤프를 프로젝트 폴더 **밖**에 만들고, `.env`, `data/`, `backups/`, `logs/` 및
   사용자 지정 상대·절대 경로의 파일 목록을 확인한다. `.env`의 경로 설정과
   `data/` 밖에 저장한 보고서도 포함한다.
4. 같은 경로에 WinSCP로 덮어쓰는 경우에도 새 ZIP에 없는 `.env`, `data/`, `logs/`,
   `backups/`를 지우거나 새 폴더로 대체하지 않는다. 폴더를 통째로 교체한다면 이 항목을
   이전 폴더에서 새 폴더로 옮기고, 활성 `*.pid`·`*.pid.json`은 옮기지 않는다.
5. 새 버전에서 `db-info`, [테이블·행 수 확인 SQL](DATA_INSPECTION.md#기존-postgresql과-코드의-테이블-확인),
   `research-status`, `show-home`을 실행해 **같은 DB**와 기존 결과를 확인한 뒤 작업을 재개한다.

Windows에서 프로젝트 폴더나 가상환경의 절대 경로가 바뀌었다면
[`poc` 바로가기](TERMINAL_SHORTCUTS.md)의 경로를 고치고,
[로그인 자동 시작 작업](BACKGROUND_JOBS.md#windows-powershell-백그라운드와-작업-스케줄러)을
이전 위치에서 제거한 뒤 새 위치에 다시 등록한다.

`init-db`는 **누락된 테이블 생성**에만 사용한다. 이미 있는 테이블에 컬럼을 추가하지
않는다. `migrate-postgres`는 SQLite에서 PostgreSQL로 복사하는 명령이지 PostgreSQL의
구버전 스키마 업그레이드가 아니다. 연구 테이블이나 행이 보이지 않으면 먼저 DB 주소와
볼륨, 테이블 존재, 각 테이블의 행 수를 확인한다. 빈 DB에 성급하게 복원하거나 연구를
재실행하면 원인을 놓칠 수 있다. 구체적인 조회는 [데이터 조회 가이드](DATA_INSPECTION.md#연구-코호트family지표)를 따른다.

## 같은 경로에 덮어쓴 직후: 코호트 DB 확인 명령

다음은 Ubuntu 한 서버·Docker PostgreSQL 예시다. `.env`와 Compose의 기존 프로젝트명,
DB 볼륨이 유지된 경우를 전제로 한다. `db-info`는 **설정된 주소만 출력**하며 DB에
접속하지 않는다. 주소와 `docker compose ps db`의 기존 컨테이너를 함께 확인한다.

```bash
cd /home/ubuntu/progcons-news-poc
source venv/bin/activate
python -m pip install --no-cache-dir -e ".[ui,api,embedding,browser]"
python -m progcons.cli db-info
docker compose ls
docker compose ps db
docker inspect progcons-postgres --format '{{range .Mounts}}{{println .Name .Destination}}{{end}}'
docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB"' <<'SQL'
SELECT to_regclass('public.research_cohort_topics') AS cohort,
       to_regclass('public.research_topic_families') AS families,
       to_regclass('public.research_analysis_jobs') AS jobs,
       to_regclass('public.comment_analyses') AS judgements,
       to_regclass('public.topic_polarization_metrics') AS metrics;
SQL
```

다섯 칸이 모두 테이블명이라면 연구 테이블은 이미 있다. 이 경우 `init-db`는 필요 없다.
기존 값과 진행 상태를 확인한다. 연구를 아직 실행하지 않았다면 판정·점수 0건은 정상이다.

```bash
python -m progcons.cli research-status
```

어느 칸이 `NULL`이면 **기존 DB가 맞고 기존 테이블의 컬럼도 현재 코드와 맞는지**
[스키마 확인 SQL](DATA_INSPECTION.md#기존-postgresql과-코드의-테이블-확인)로 먼저 확인한다.
누락 테이블만 생성하면 되는 경우 DB를 백업한 후 아래 명령을 실행한다.

```bash
python -m progcons.cli backup-postgres --backend docker --output-dir /home/ubuntu/progcons-db-backups
python -m progcons.cli init-db
python -m progcons.cli research-status
```

`research-status` 등 일반 연구 CLI는 내부적으로 SQLAlchemy `create_all`을 호출하므로
**누락 테이블을 만들 수 있다.** 위의 테이블 확인보다 먼저 실행하지 않는다.
기존 테이블의 컬럼 자체가 다르면 `init-db`는 이를 수정하지 못하므로 백업과
컬럼 차이를 확인한 뒤 별도 업그레이드를 검토한다. `migrate-postgres`는 사용하지 않는다.

기존에 수집한 최신 Topic을 **이제 연구 코호트에 등록하려는 경우에만** 다음을 실행한다.
등록·중복 병합에는 GPT 호출이 없고 DB에 연구 등록 행을 쓴다. 실제 댓글 판정은
`analyze-research`를 명시적으로 실행할 때 시작하며 API 비용이 발생한다.

```bash
python -m progcons.cli register-research
python -m progcons.cli reconcile-research
python -m progcons.cli research-status
# 연구를 시작할 때만: python -m progcons.cli analyze-research --limit 1
```

## 0.16.29 운영 오류 수정

DB 스키마 변경은 없다. `.env`·DB/볼륨·백업·기존 로그를 유지하고 코드를 교체한 뒤 API·UI·schedule을 다시 시작한다. 새 API 옵션은 생략해도 기본값이 적용되지만 기존 검색 제한 60초를 120초로 올리려면 해당 `.env` 값을 수정한다. `logs/openai-state/`는 API 공유 대기열·60초 추정 예산이며 키 원문이나 뉴스·보고서를 담지 않는다. 새 버전은 같은 이슈의 다른 시간대 게시 이력을 보존한다. 이미 이전 중복 정리로 제거된 공개 연결은 자동 복구하지 않는다. [적용 순서](MANAGER_RUNTIME_FIXES.md)를 참고한다.

## 0.16.30 Windows 로그 추적 오류 수정

로그 조회 코드와 회귀 검사를 수정한 패치다. 기존 `.env`·DB·로그를 보존하고 같은 프로젝트 경로에 코드를 덮어쓴다. 의존성 설치·DB 초기화·마이그레이션·데이터 재수집은 필요 없다. 이미 열린 로그 조회 명령은 `Ctrl+C`로 종료한 뒤 다시 실행해 새 코드를 사용한다. [오류 원인·확인 명령](WINDOWS_LOG_FOLLOW_FIX.md)을 참고한다.

## 0.16.31 분야별 게시 조회 수정

선택 날짜와 실제 공개 시각을 분리하는 조회 코드·Agent 완료 후 캐시 갱신을 수정한다. 현재 회차 완료 후 작업을 중지하고 같은 경로에 코드를 덮어쓴다. 기존 `.env`·DB·로그·보고서·백업을 보존하고 API·UI와 다음 작업을 새 코드로 실행한다. DB 스키마·의존성·필수 환경변수 변경은 없다. 기존 READY 게시 연결은 재분석 없이 해당 날짜·시간대에 표시한다. 새 캐시 버전은 기존 잘못된 홈 응답을 재사용하지 않으며 `warm-feed-cache`로 수동 갱신할 수도 있다. [적용 명령](CATEGORY_VISIBILITY_FIX.md)을 참고한다.
