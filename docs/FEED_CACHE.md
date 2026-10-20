# 공개 피드 캐시 운영

> 0.16.46: 과거 날짜는 최대 1시간 캐시하고 게시·복구 시 generation으로 무효화한다. 현재 날짜는 기본 60초 갱신을 유지한다. 상세 페이지는 `/topics/{topic_id}/page`에서 통합 조회한다. [적용 안내](READER_LOADING_AND_CREDIT_RECOVERY.md)
실제 PostgreSQL 테이블 조회 SQL, `psql`·pgAdmin 사용법, Redis 키 조회 명령은
[`DATA_INSPECTION.md`](DATA_INSPECTION.md)에 정리했다.

피드는 PostgreSQL을 원본으로 사용하고, Redis에는 **공개 홈 스냅샷과 상세 화면 응답**을 저장한다. 0.16.54의 홈은 공통 스냅샷을 읽어 요청의 표시 개수를 적용한다.
Redis 데이터는 언제든 다시 만들 수 있다. `compose.yaml`의 Redis는 기본적으로
`127.0.0.1:6379`에만 바인딩된다. Redis가 없거나 연결되지
않으면 API와 로컬 Streamlit은 PostgreSQL에서 직접 읽는다.
[Redis 사전 준비 가이드](https://redis.io/docs/latest/develop/use-cases/prefetch-cache/)에서
설명하듯 첫 요청 전에 결과를 채워야 복원 직후의 첫 사용자도 느린 조회를 피할 수 있다.

```mermaid
flowchart TD
    Read["화면 요청"] --> Redis["Redis: 홈·상세 캐시"]
    Redis -->|캐시 적중| UI["화면 표시"]
    Redis -->|없음 또는 장애| DB[("PostgreSQL 18")]
    DB --> UI
    Publish["READY 게시 또는 복원 완료"] --> Invalidate["캐시 세대 변경"]
    Invalidate --> Warm["홈 데이터 미리 준비"]
    Warm --> DB
    Warm --> Redis
```

## 활성화

로컬 Docker PostgreSQL과 Redis를 함께 실행한다.

```powershell
docker compose up -d db redis
```

Windows PostgreSQL을 직접 설치해 사용한다면 DB 컨테이너는 켜지 않고 Redis만 실행할 수
있다: `docker compose up -d redis`. `.env`에는 실제 PostgreSQL 접속 URL과
`REDIS_URL=redis://127.0.0.1:6379/0`을 설정한다. Redis를 사용하지 않으려면
`REDIS_URL=`로 둔다. EC2 한 서버 테스트도 같은 호스트의 `127.0.0.1` 주소를 사용한다.
서버 분리 시에는 앱과 worker가 함께 접속할 수 있는 보호된 Redis를 별도로 사용한다.
호스트의 6379가 사용 중이라면 `.env`의 `REDIS_PORT`와 `REDIS_URL` 포트를 함께 바꾼다.

## 갱신과 복원

- `prepare-feed` 또는 `work-feed`로 READY 릴리스가 확정되면 이전 캐시 세대를 폐기하고
  홈 공통 스냅샷 하나를 미리 만든다. `HOME_SHARED_SNAPSHOT_ENABLED=false`에서는 이전처럼 카테고리당 5개·6개·100개 응답 세 개를 예열한다. CLI 게시 정리와 backfill도
  공개 내용이 달라질 때 갱신한다.
- 0.16.31부터 분야 Agent가 통합 브리핑 작성을 생략해도 READY 확정 직후 캐시를 갱신한다. 0.16.35는 실패 Topic이 남은 부분 READY 릴리스도 Agent 종료·시간 초과 정리 때 확정하고 같은 갱신 경로를 사용한다.
  분야 글은 Agent 완료 후 표시하고 주요 이슈는 Manager의 공개 시각을 따른다.
  선택 날짜는 데이터 범위로만 사용하고 공개 여부는 실제 현재 시각으로 판단한다.
  0.16.36의 캐시 버전은 `home-v12-live-categories`다. 분야의 날짜 전체 목록·실시간 개요와 Manager 전용 주요 편집을 반영한다. 이전 정오 조회·메뉴 고정 수정은 유지하고,
  게시 수로 메뉴를 정렬하던 이전 캐시 응답도 재사용하지 않는다. 기존 Redis 전체를 비울 필요는 없다.
- `restore-postgres` CLI 성공 뒤에는 `.env DATABASE_URL`과 복원 대상이 같음을 확인한
  다음 새 캐시를 만든다. DB 서버 복원 스크립트는 앱 가상환경을 찾으면 갱신을 시도한다. 실패한 복원은
  기존 캐시를 갱신하지 않는다.
- pgAdmin 등으로 직접 복원했다면 새 데이터가 보이기 전에 앱 서버에서
  `python -m progcons.cli warm-feed-cache`를 실행한다. 앱과 worker의
  `DATABASE_URL`이 복원 대상과 같은지 확인한다.
- Redis를 재시작하거나 캐시가 제거된 뒤에도 서비스는 DB 조회로 동작한다. 첫 요청을
  빠르게 하려면 앱 공개 전에 위 준비 명령을 실행한다.

캐시 키에는 DB 연결 식별자(설정했다면 `FEED_CACHE_NAMESPACE`), 복원·게시마다 달라지는
세대 값, 서울 기준 날짜·시간대, 조회 주기별 구간, 화면 목록 개수와 캐시 형식 버전이 들어간다. 앱과 worker가
서로 다른 URL로 **같은 PostgreSQL**에 접속할 때만 같은 `FEED_CACHE_NAMESPACE`를
사용한다. 다른 DB에 같은 namespace를 주면 캐시가 섞일 수 있으므로 DB마다 다른 값을
사용한다. namespace가 비어 있으면 접속 URL별로 캐시가 분리될 수 있다.
namespace 값을 변경한 뒤에는 API·UI·worker를 다시 시작하고
`python -m progcons.cli warm-feed-cache`를 실행한다.
상세 페이지는 처음 열 때만 DB에서 읽고 다음부터 Redis 결과를 사용한다. 상세 캐시
만료 시간은 1시간이다. 홈 캐시는 `HOME_AUTO_REFRESH_SECONDS`에 맞춰 기본 60초만 유지하고 조회 주기별 키를 사용한다. 게시 세대 변경이 없거나 이전 캐시가 남아 있어도 다음 구간에는 DB에서 다시 읽는다. 확정 게시와 복원 갱신은 만료를 기다리지 않는다. [자동 갱신 안내](CONTINUING_ISSUES_AND_REFRESH.md)를 참고한다.

## 초기 로딩 속도

API·Streamlit은 시작할 때 전체 테이블 검사를 실행하지 않는다. 새 빈 DB를 만든 뒤
화면을 실행하려면 먼저 `python -m progcons.cli init-db`로 테이블을 준비한다.
기존 데이터를 사용하려면 먼저 `python -m progcons.cli db-info`로 현재 연결 대상을 확인하고
해당 PostgreSQL에 백업을 복원한다. `init-db`는 기사·댓글·게시물을 복원하지 않는다.
앱 테이블이 없는 상태에서 Streamlit을 실행하면 복원 또는 초기화 방법을 화면에 안내한다.
백업 없이 새로 시작할 때는 `.env`에 수집 API 키와 `OPENAI_API_KEY`를 설정하고
`python -m progcons.cli init-db` 다음 `python -m progcons.cli pipeline --analyze`를
실행한다. 기본 `AUTO_ANALYZE_TOPICS=false`이면 단순 `pipeline`은 분석·게시를 생략한다.
이미 이슈 탐지 snapshot이 있다면 `python -m progcons.cli prepare-feed`로 분석·게시한다.
최소 댓글 수 등 게시 조건을 채운 이슈가 없으면 실행 직후에도 피드가 비어 있을 수 있다.
Streamlit의 DB 자원은 재실행 사이에 재사용하고, 홈 화면에서 카드마다 실행하던 댓글·
플랫폼 집계도 묶어서 읽는다. 캐시를 사용할 수 없는 순간에도 읽기 속도를 개선한다.
Windows Docker Desktop 사용자는 [Windows·WSL 성능 안내](WINDOWS_WSL_PERFORMANCE.md)의 호스트·DB 위치와 Redis 경로를 점검하고 `bench-db`로 연결 지연과 홈 조회 시간을 각각 측정한다. 현재 배포는 단일 `compose.yaml`과 호스트 Python 구성을 사용한다.

Redis의 결과는 게시 데이터의 사본이다. Redis 오류나 빈 캐시가 게시물·댓글을 삭제하거나
GPT 분석을 시작하지 않는다. `.env`에서 URL을 바꾼 뒤 이미 떠 있던 Streamlit과
scheduler/API 프로세스는 재시작한다.

0.16.54의 새 홈 키는 `:snapshot-v1`로 끝난다. 기존 topic 캐시와 generation 키는 유지하고, 이전 한도별 홈 키를 공통 스냅샷으로 읽지 않는다. 과거 날짜 3,600초 및 현재 날짜 갱신 버킷/TTL은 유지한다. `warm-feed-cache`의 `warmed` 값은 공유 모드 1, 이전 모드 3이다. [구현·검증·양쪽 재측정](PERFORMANCE_HOME_CACHE_OPTIMIZATION.md)을 참고한다.
