# Ubuntu·AWS 배포 가이드

> 2026-10-20: SEC 보안 패치 및 systemd/CD가 적용된 기존 호스트의 이름 변경은 [전용 이전 안내](PROJECT_RENAME_20261020.md)를 따른다. 아래 일반 설치·교체 절차를 해당 호스트에 그대로 실행하지 않는다.
> 2026-10-15 문서 개정 / 코드 0.16.53 유지. 처음 설치할 때는 [Ubuntu·WSL 전체 설치 순서](UBUNTU_SETUP.md)를 먼저 따른다. 현재 예약·공개 시각은 [고정 브리핑 시간표](FIXED_BRIEFING_SCHEDULE.md)를 따른다.

> `.env.example`의 `RIGHTS_PROFILE=research`는 기존 비공개 수집·분석을 실행합니다. 외부 공개 전에는 [출처별 이용 조건](PORTFOLIO_RIGHTS.md)과 [임시 데이터 보관 정책](DATA_RETENTION.md)을 확인하세요. 가상 데모는 `RIGHTS_PROFILE=portfolio`입니다.


애플리케이션 코드는 실행 장소와 관계없이 같다. `compose.yaml`에는 PostgreSQL·Redis·Nginx만
있으며 API·Streamlit·수집·분석은 호스트 Python 프로세스로 실행한다. EC2도 테스트 환경이면
로컬 Ubuntu와 같은 방식으로 한 서버에서 실행할 수 있다. 운영에서 부하를 분리해야 하면
같은 코드를 앱 서버와 수집·분석 서버에 배치하고 PostgreSQL을 DB 서버에 둔다.
[배치 방식과 주소 표](DEPLOYMENT_TOPOLOGIES.md)에서 역할별 환경변수를 확인한다.
버전 교체 전에 [코드와 누적 데이터 구분](UPGRADE_DATA_PRESERVATION.md)을 확인한다.

## 기존 EC2에서 압축본 교체 (PostgreSQL 데이터 유지)

다음은 **한 서버 테스트 구성**, 기존 프로젝트 경로
`/home/ubuntu/progcons-news`, Docker PostgreSQL·Redis, 호스트 Python API·UI를
가정한다. 새 `progcons-news.zip`을 `/home/ubuntu`에 업로드한 뒤 진행한다.
DB 서버를 분리했다면 DB 서버의 파일과 볼륨은 건드리지 않고 앱·worker 서버의 코드만
각각 교체한다. 기존 DB를 새로 만들거나 복원하는 절차가 아니다.

### 1. 기존 작업 중지·대상 기록·백업

이미 중지한 작업은 다시 중지하지 않아도 된다. `status all`에서 실행 중인 작업을
확인하고 `pipeline`, `prepare-feed`, `research`가 남아 있으면 해당 작업도 종료한다.
`schedule`이 켜져 있으면 예약 실행을 막기 위해 먼저 중지한다. DB 컨테이너는 계속
실행한다.

```bash
cd /home/ubuntu/progcons-news
source venv/bin/activate
python -m progcons.cli background status all
python -m progcons.cli background stop schedule
python -m progcons.cli background stop api
python -m progcons.cli background stop ui
python -m progcons.cli db-info
docker compose ls
docker compose ps db
docker inspect progcons-postgres --format '{{range .Mounts}}{{println .Name .Destination}}{{end}}'
python -m progcons.cli backup-postgres --backend docker \
  --output-dir /home/ubuntu/progcons-db-backups
```

DB가 호스트 설치 또는 별도 서버라면 Docker 방식 대신
[백업 가이드](LOCAL_POSTGRES_BACKUP.md)의 해당 백엔드로 백업한다. `db-info`의
연결 대상, Compose 프로젝트 이름, 컨테이너의 볼륨 이름을 메모한다. PostgreSQL
볼륨과 서버는 이 교체 과정에서 중지·삭제하지 않는다.

### 2. 새 파일을 준비하고 동일한 프로젝트 경로로 교체

아래 명령은 **같은 SSH 셸에서 연속 실행**한다. 압축본의 최상위 디렉터리는
`progcons-news/`이다. 기존 폴더를 남겨 둬 설정과 로컬 입력을 보존한다.
WinSCP로 **동일 경로에 파일을 병합·덮어쓴 경우**에는 이동·복사 명령을 실행할 필요가
없다. 다만 원격 폴더를 삭제하거나 동기화의 ‘대상에만 있는 파일 삭제’ 기능을 사용하면
`.env`, `data/`, `logs/`, `backups/`를 잃을 수 있다. 덮어쓰기 전에 DB 백업과 파일 목록을
확인한다.

```bash
cd /home/ubuntu
upgrade_stage="$(mktemp -d /home/ubuntu/progcons-stage.XXXXXX)"
previous_dir="/home/ubuntu/progcons-news-before-$(date +%Y%m%d-%H%M%S)"
unzip /home/ubuntu/progcons-news.zip -d "$upgrade_stage"
mv /home/ubuntu/progcons-news "$previous_dir"
mv "$upgrade_stage/progcons-news" /home/ubuntu/progcons-news
cp -a "$previous_dir/.env" /home/ubuntu/progcons-news/.env
if [[ -d "$previous_dir/data" ]]; then
  mkdir -p /home/ubuntu/progcons-news/data
  cp -a "$previous_dir/data/." /home/ubuntu/progcons-news/data/
fi
if [[ -d "$previous_dir/backups" ]]; then
  mkdir -p /home/ubuntu/progcons-news/backups
  cp -a "$previous_dir/backups/." /home/ubuntu/progcons-news/backups/
fi
if [[ -d "$previous_dir/logs" ]]; then
  log_archive="/home/ubuntu/progcons-news/logs/archive/pre-upgrade-$(date -u +%Y%m%dT%H%M%SZ)"
  mkdir -p "$log_archive"
  cp -a "$previous_dir/logs/." "$log_archive/"
fi
chmod 600 /home/ubuntu/progcons-news/.env
```

직접 수정한 `config/sources.yaml`, `deploy/nginx/progcons.conf` 등이 있다면
`diff -u "$previous_dir/config/sources.yaml" /home/ubuntu/progcons-news/config/sources.yaml`
등으로 비교하고 필요한 설정만 새 파일에 반영한다. 이전 `venv`는 이동된 폴더에
보존하며 새 프로젝트에는 새 가상환경을 만든다. 이전 로그는 `logs/archive/pre-upgrade-*`
아래에 보관하며 이전 `logs/*.pid`를 활성 PID 위치로 복사하지 않는다. 기존 `data`와
`backups`는 확인이 끝나기 전까지 삭제하지 않는다. 프로젝트 밖에 저장한 연구 JSON·CSV와
외부 DB 백업 경로는 별도로 보존한다. [누적 데이터 목록](UPGRADE_DATA_PRESERVATION.md)을 참고한다.

### 3. 환경 설치와 동일 DB 확인

기존 `.env`의 `DATABASE_URL`, Compose 프로젝트 이름, DB 볼륨이 바뀌지 않았는지
확인한다. 기존 `.env`에 연구 자동 실행 설정이 있었다면 연구를 시작하지 않을 동안
`AUTO_ANALYZE_RESEARCH_TOPICS=false`로 둔다. 향후 연구 실행 전
judge `research-comment-judgement-v2`, 지표 `division-severity-v4`로 설정한다.

```bash
cd /home/ubuntu/progcons-news
python3 -m venv venv
source venv/bin/activate
python -m pip install --no-cache-dir -e ".[ui,api,embedding,browser]"
docker compose -f compose.yaml config --quiet
docker compose ls
docker compose ps db
docker inspect progcons-postgres --format '{{range .Mounts}}{{println .Name .Destination}}{{end}}'
python -m progcons.cli db-info
python -m progcons.cli show-home
```

`docker compose ps db`가 기존 컨테이너를 보여주지 않거나 볼륨 이름·`db-info` 대상이
달라졌다면 여기서 멈추고 `.env`, 프로젝트 경로와 Compose 프로젝트 이름을 확인한다.
**같은 DB를 확인하기 전에는 `init-db`, `migrate-postgres`, `restore-postgres`, `docker compose down -v`를 실행하지 않는다.**
이번 연구 v4 변경은 DB 테이블·컬럼을 추가하지 않는다. 연구 테이블이 없는 것이 확인되면
기존 테이블 컬럼을 확인한 뒤 `init-db`로 누락 테이블을 생성할 수 있다. 더 오래된 DB 구조가 의심되면
[조회 가이드의 스키마 확인 SQL](DATA_INSPECTION.md#기존-postgresql과-코드의-테이블-확인)을
실행한다.
코호트 테이블 존재 확인부터 등록·분석까지의 분기 명령은
[덮어쓴 직후 코호트 DB 확인](UPGRADE_DATA_PRESERVATION.md#같은-경로에-덮어쓴-직후-코호트-db-확인-명령)에 있다.

### 4. API·UI 확인 후 수집 재개

폴더를 이동했으므로 Nginx의 설정 파일 바인드 마운트를 새 경로로 다시 연결한다.
`--no-deps`로 DB·Redis는 재생성하지 않는다. 기존에 Nginx를 사용하지 않았다면
Nginx 명령은 건너뛴다.

```bash
python -m progcons.cli background start api --host 0.0.0.0 --root-path /api
python -m progcons.cli background start ui --server.address=0.0.0.0 --server.headless=true
curl -fsS http://127.0.0.1:8000/ready
docker compose -f compose.yaml up -d --no-deps --force-recreate nginx
python -m progcons.cli background status all
curl -fsS http://127.0.0.1/api/ready
```

기존 게시 이슈와 홈 화면을 확인한 다음에만 필요할 때
`python -m progcons.cli background start schedule`로 수집 예약을 재개한다.
`--run-now`를 붙이면 즉시 실행되므로 재개 시점에 맞춰 선택한다. 연구를 하지 않는다면
`background start research`는 실행하지 않는다.

### 확인 실패 시 코드 되돌리기

새 API·UI·schedule을 중지한 뒤, 2단계에서 남겨 둔 `previous_dir`을 원래 경로로
돌리고 그 폴더의 `venv`를 다시 활성화한다. 이전 API·UI를 시작한 뒤 Nginx를 `--no-deps --force-recreate`로 다시 생성한다. 이 과정은 DB 덤프 복원이 아니다. 코드 확인이 끝나기
전에는 수집·게시 작업을 재개하지 않는 편이 되돌리기 쉽다.

```bash
cd /home/ubuntu/progcons-news
source venv/bin/activate
python -m progcons.cli background stop api
python -m progcons.cli background stop ui
cd /home/ubuntu
mv progcons-news-poc "progcons-news-poc-failed-$(date +%Y%m%d-%H%M%S)"
mv "$previous_dir" progcons-news-poc
cd progcons-news-poc
source venv/bin/activate
python -m progcons.cli background start api --host 0.0.0.0 --root-path /api
python -m progcons.cli background start ui --server.address=0.0.0.0 --server.headless=true
curl -fsS http://127.0.0.1:8000/ready
docker compose -f compose.yaml up -d --no-deps --force-recreate nginx
```

이 예시는 `previous_dir` 변수가 2단계의 **같은 셸**에 남아 있을 때만 그대로
실행된다. 새 SSH 세션이라면 실제 백업 폴더 경로로 다시 지정한다. `schedule`을
재개했다면 되돌리기 전에 함께 중지한다. Nginx를 사용하지 않는 구성에서는 해당
Compose 명령을 건너뛴다.

## 1. 한 서버 테스트 (Ubuntu PC·EC2·WSL)

첫 설치 명령은 [Ubuntu·WSL 설치와 실행](UBUNTU_SETUP.md)을 따른다.
이 문서의 앞 절인 **기존 EC2 압축본 교체**와 혼용하지 않는다.

1. Ubuntu apt 패키지·SSH/WSL·Docker 그룹 권한 준비.
2. venv·`.env` 준비 후 `docker compose -f compose.yaml up -d db redis` 실행.
3. 신규는 `init-db`, 백업을 가져오면 초기화 없이 `restore-postgres` 중 하나 선택.
4. API·UI를 시작하고 각각 준비 상태를 확인한 뒤 nginx 시작.
5. 프록시 준비 상태·실제 데이터를 확인한 뒤 필요한 경우 schedule 재개.

`init-db` 후 구버전 백업 복원이 외래키 오류로 실패하면
[별도 빈 DB 복원·검증·교체·되돌리기](LOCAL_POSTGRES_BACKUP.md#7-init-db-이후-복원-충돌-해결-ubuntu-bash)를 따른다.
기존 `.env`·DB 볼륨은 유지하며 복원을 위해 `docker compose down -v`를 실행하지 않는다.

이 Compose의 nginx는 브리지에서 `host.docker.internal`로 호스트 API·UI에 접속한다.
따라서 API는 `--host 0.0.0.0 --root-path /api`, UI는 `--server.address=0.0.0.0`을 사용한다.
DB·Redis는 루프백 게시를 유지하고 8000·8501의 외부 접근은 방화벽·보안 그룹으로 제한한다.
UI 서버의 `PROGCONS_API_URL`은 `http://127.0.0.1:8000`이다.
외부 브라우저는 `http://서버IP/`, API 문서는 `http://서버IP/api/docs`, DB 준비 상태는
`http://서버IP/api/ready`를 사용한다. `PROGCONS_HTTP_PORT`를 바꿨으면 해당 포트를 붙인다.

### EC2 보안 그룹: 한 서버 테스트

EC2 인스턴스의 **인바운드 규칙**을 다음처럼 설정한다. 현재 비공개 연구 환경에서는
기존 시연 때와 같이 내 공인 IP(`/32`)로 제한한다. Nginx에서 TLS를 설정한
경우에만 443을 연다.

| 서비스 | 프로토콜·포트 | 소스 | 이유 |
| --- | --- | --- | --- |
| SSH | TCP 22 | 내 공인 IP/32 | SSH를 사용할 때만 |
| Nginx HTTP | TCP 80 또는 `PROGCONS_HTTP_PORT` | 내 공인 IP/32 | UI `/`, API `/api/`의 공통 진입점 |
| Nginx HTTPS | TCP 443 | 내 공인 IP/32 | TLS를 별도로 구성한 경우만 |

기본 구성에서는 8000(API), 8501(UI), 5432(PostgreSQL), 6379(Redis) 인바운드 규칙을
추가하지 않는다. 이 포트들은 같은 호스트의 프로세스 사이에서 사용한다.
현재 PoC API에는 인증되지 않은 변경 요청(POST) 경로가 있으므로 보안 그룹의
본인 IP 제한을 유지한다. 기존의 Nginx 없는 EC2 시연에서도 이 제한을 사용했으며,
그때에는 공인 IP만으로 UI/API를 구분할 수 없어 서비스 포트를 URL에 적어야 했다.
새 Nginx 구성은 접속 URL을 `/`와 `/api/`로 바꾸고, 외부 브라우저용 진입점을
80 포트 하나로 모은다.

Nginx를 사용하지 않고 API 자체를 잠깐 직접 시험할 때만
`background start api --host 0.0.0.0 --port 8000`으로 시작하고 인바운드 TCP 8000을
**내 IP/32**에서만 허용한다. 이때 접속 주소는 `http://EC2_PUBLIC_IP:8000/docs`이고
`--root-path /api`는 붙이지 않는다. Nginx 구성으로 돌아갈 때 해당 8000 규칙을 제거하고
API를 `background stop api` 후 `background start api --root-path /api`로 다시 시작한다.

## 2. 분리 운영의 배치

| 서버 | 실행 | 주소 설정 |
| --- | --- | --- |
| 앱 서버 | 호스트 FastAPI·Streamlit, `docker compose up -d nginx` | `DATABASE_URL`은 DB 사설 DNS; `PROGCONS_API_URL=http://127.0.0.1:8000`; Nginx 업스트림은 로컬 API·UI 포트 |
| DB 서버 | `docker compose up -d db` | `POSTGRES_BIND_ADDRESS`를 서버의 사설 IP로 지정; 앱·worker의 사설망만 5432 허용 |
| 수집·분석 서버 | 호스트 `schedule`, `prepare-feed`, `pipeline` | 앱과 **같은 DB**의 `DATABASE_URL`, 수집·분석 API 키 |
| Redis | 테스트 서버에서는 `compose.yaml`의 `redis`; 분리 운영에서는 접근 제어·암호화가 있는 별도 Redis 사용 가능 | 앱·worker가 같은 `REDIS_URL`을 사용하거나 둘 다 빈 값으로 두어 캐시 비활성화 |

`compose.yaml`은 모든 서버에 같은 파일을 배포하되 필요한 서비스만 지정해 시작한다.
호스트 Python도 같은 소스와 버전으로 설치한다. DB 서버에서 PostgreSQL을 사설 IP에
바인딩할 때는 해당 서버의 `.env DATABASE_URL`도 실제 접속 주소에 맞춘다.
Redis 컨테이너는 기본적으로 루프백 전용·인증 없음이므로 다른 서버에 그대로 공개하지
않는다. 앱·worker가 Redis를 쓰려면 보호된 별도 서비스와 사설망/TLS 연결을 구성한다.
Redis가 없어도 PostgreSQL 직접 조회로 동작한다. 캐시를 공유한다면 두 서버의
`FEED_CACHE_NAMESPACE`와 접속 DB가 일치해야 한다.

앱 서버와 수집·분석 서버는 같은 DB를 사용하지만 scheduler는 한 곳에서 한 개만 실행한다.
앱 서버에 `prepare-feed`를 동시에 시작하지 않는다. UI 요청과 분석 부하를 분리하려면
수집·분석 명령을 worker 서버에서 실행한다. Nginx가 다른 서버의 UI 또는 API로
프록시해야 하는 경우에는 `PROGCONS_UI_UPSTREAM`·`PROGCONS_API_UPSTREAM`에 퍼블릭 IP
대신 사설 DNS 이름과 포트를 지정한다. Compose 서비스 이름은 서버 간에 자동 전파되지
않는다. Nginx 템플릿은 시작할 때 이 주소를 치환하므로 변경 후 `docker compose up -d
--force-recreate nginx`로 다시 생성한다.

PostgreSQL의 포트를 사설 인터페이스에 게시하더라도 보안 그룹에서 앱·worker의 접근만
허용해야 한다. 서버를 같은 VPC에서 분리한다면 **인바운드**를 아래처럼 구성한다.
`sg-app`, `sg-db`, `sg-worker`는 실제 생성한 보안 그룹의 예시 이름이다. 소스에
보안 그룹을 지정하면 해당 그룹이 붙은 인스턴스의 사설망 요청만 허용한다.

| 서버/서비스 | 인바운드 TCP 포트 | 허용 소스 | 비고 |
| --- | ---: | --- | --- |
| 앱 EC2의 Nginx | 80 (`PROGCONS_HTTP_PORT`가 다르면 그 포트) | 내 공인 IP/32 | UI와 API의 공통 진입점 |
| 앱 EC2의 HTTPS | 443 | 내 공인 IP/32 | TLS 종료를 별도로 설정한 경우만; 현재 예시에는 인증서가 없음 |
| 앱 EC2의 SSH | 22 | 관리자 공인 IP/32 | SSH를 사용하는 경우 |
| DB EC2의 PostgreSQL | 5432 또는 `POSTGRES_PORT` | `sg-app`, `sg-worker` | DB의 `POSTGRES_BIND_ADDRESS`도 DB 서버 **사설 IP**로 설정 |
| DB EC2의 SSH | 22 | 관리자 공인 IP/32 또는 점프 서버 보안 그룹 | 접근 경로가 있을 때만; 사설 EC2는 SSM도 가능 |
| worker EC2의 SSH | 22 | 관리자 공인 IP/32 또는 점프 서버 보안 그룹 | 접근 경로가 있을 때만; 웹 인바운드는 없음 |

앱 EC2의 8000·8501, worker EC2의 웹 포트, DB EC2의 5432를
`0.0.0.0/0`으로 열지 않는다. 앱과 worker에서 DB 사설 주소의 5432로 나가는 연결이
필요하다. 보안 그룹 아웃바운드를 별도로 제한했다면 이 연결과 수집·분석에 필요한
외부 HTTPS(443) 등을 허용한다. 앱과 worker가 별도의 **보호된** Redis를 공유하는
경우에만 그 Redis의 6379 인바운드를 `sg-app`과 `sg-worker`에서 허용한다.
현재 `compose.yaml`의 Redis는 `127.0.0.1`에만 바인딩되고 인증이 없으므로
DB EC2에 올려 6379를 여는 방식으로 공유하지 않는다.

Nginx만 별도 EC2에 두는 구성이라면 앱 서버의 API 8000·UI 8501 인바운드는
**Nginx EC2 보안 그룹에서만** 허용하고, 두 프로세스도 앱 서버의 사설 IP에 바인딩한다.
Nginx의 `PROGCONS_API_UPSTREAM`·`PROGCONS_UI_UPSTREAM`에는 앱 서버 사설 주소를
넣는다. UI와 API까지 각각 다른 EC2로 나누면 Streamlit의 `PROGCONS_API_URL`도
API 서버의 사설 주소로 바꾸고, API 서버 8000은 Nginx와 UI 서버의 보안 그룹에서만
허용한다. 이는 기본 3서버 구성과 달리 실제로 서버를 더 나눴을 때만 적용한다.

이 문서는 서버 분리 시 연결 방법을 설명한다. 인증서, TLS 종료, DB 백업
외부 보관, 프로세스 자동 재시작은 운영 배포 시 별도로 설정한다.

## 3. 호스트 백그라운드 실행·실시간 로그·종료

명령별 옵션과 상태·로그·종료 절차는 [백그라운드 작업 가이드](BACKGROUND_JOBS.md)에
정리되어 있다. 아래는 배포 직후 실행 예시다.

Ubuntu 호스트의 프로젝트 루트에서 가상환경을 활성화한다. `background` 명령은
`deploy/scripts/background.sh`를 호출해 작업별 로그·PID·실제 프로세스를 관리한다.
`start` 뒤에 오는 옵션은 각 작업의 CLI로 그대로 전달된다.

```bash
cd /home/ubuntu/progcons-news
source venv/bin/activate
python -m progcons.cli db-info
python -m progcons.cli background status all

# 필요한 작업만 선택해 시작
python -m progcons.cli background start pipeline --top-k 10 --limit 5 --no-analyze
python -m progcons.cli background start prepare-feed --limit 5 --progress
python -m progcons.cli background start schedule --run-now --no-progress
python -m progcons.cli background start research --limit 5 --progress
python -m progcons.cli background start api --host 0.0.0.0 --root-path /api
python -m progcons.cli background start ui --server.address=0.0.0.0 --server.headless=true
```

`pipeline`, `prepare-feed`, `research`는 1회 실행 뒤 종료한다. `research`는
`analyze-research`의 별칭이며 `logs/research.log`에 기록한다. `schedule`은 계속 대기하며
예약 시각에 실행한다. 기본 `AUTO_ANALYZE_TOPICS=false`에서는 수동 `pipeline`만
분석·게시를 생략한다. 스케줄러는 현재 설정의 고정 브리핑 일정에 따라 Manager·7개 분야 Agent의 탐색·수집·탐지·분석·게시를 실행한다.
수동으로 분석하려면 `background start pipeline --analyze`를 사용한다.
연구를 시작하기 전 `.env`의 judge/metric 버전을 v2/v4로 맞춘다. 이전 v1 댓글 판정은
기사 관련도 값이 없으므로 v4 복합 점수로 단순 재계산할 수 없다. 새 judge는 기사 본문
일부 또는 요약을 함께 전송하므로 우선 `--limit 1`로 비용과 판정 품질을 확인하고
`research-status`·`research-report`로 결과를 조회한다.
`prepare-feed`는 기존 이슈 snapshot만 분석·게시한다. 옵션은 `python -m progcons.cli
pipeline --help`, `prepare-feed --help`, `schedule --help`에서 확인한다.
같은 프로젝트의 같은 작업을 중복 시작하면 거부한다.
새 버전의 `background start/restart`는 동일한 `logs/<작업>.log`가 있으면
`logs/archive/`로 옮긴 뒤 새 로그를 만든다. 이전 버전에서 업그레이드하기 전의
로그는 2단계처럼 별도로 보관한다.

```bash
python -m progcons.cli background status all
python -m progcons.cli background status prepare-feed
python -m progcons.cli background logs prepare-feed
python -m progcons.cli background stop prepare-feed
python -m progcons.cli background stop schedule
python -m progcons.cli background status research
python -m progcons.cli background logs research
python -m progcons.cli background stop research
python -m progcons.cli background logs api
python -m progcons.cli background logs ui
python -m progcons.cli background stop ui
python -m progcons.cli background stop api
```

`logs`는 마지막 100줄부터 실시간으로 보여준다. `Ctrl+C`는 로그 보기만 종료한다.
`prepare-feed`는 후보 선별 메시지가 나오기 전의 준비 단계를 로그에 표시하고,
`릴리스 처리 완료` 뒤의 게시 후 중복 정리·캐시 갱신·연구 family 동기화도 표시한다.
긴 단계에는 30초마다 경과 시간을 표시한다.
`status`는 `/proc`에서 현재 프로젝트 경로와 실제 명령을 확인하므로 오래된 PID 파일이나
다른 폴더에서 실행한 동일한 작업과 구분한다. 같은 작업의 프로세스가 여럿이면
`stop`은 임의의 하나를 종료하지 않는다. `status`로 PID를 확인한 뒤
`python -m progcons.cli background stop schedule --pid 12345`로 선택한다.
종료 직후 새 PID가 생기면 별도 프로세스 관리자의 자동 재시작 설정을 확인한다.

`schedule --run-now`는 Manager 작업을 즉시 시작하므로 설치·복원 확인을 마치기 전에는
사용하지 않는다. 이후 예약과 주요 이슈 경계 공개는 [현재 시간표](FIXED_BRIEFING_SCHEDULE.md)를 따른다.
수동 `pipeline`의 기본값은 `AUTO_ANALYZE_TOPICS=false`로 둔다.
`--no-progress`여도 스케줄 대기·실행 시각은
출력한다. 스케줄러의 분석과 수동 `prepare-feed`를 겹쳐 실행하지 않는다.
수동 `pipeline` 전에 스케줄러를 중지한다. 중간에 종료한 분석은 큐 상태와 다음
실행 로그를 확인한다.

이 명령은 `/proc`을 제공하는 Linux 호스트용이다. `nohup`으로 SSH 종료 뒤에도
실행하지만 EC2 재부팅 뒤 자동 재시작하지는 않는다. 필요한 경우 systemd로 관리한다.
현재 코드가 가상환경에 일반 설치된 구버전이라면
`python -m pip install -e ".[ui,api,embedding,browser]"`로 다시 설치한다.
호스트 Python과 `compose.yaml`의 PostgreSQL·Redis를 쓰는 Ubuntu 로컬 및 AWS
구성에서는 같은 프로젝트의 `.env`를 사용한다. 다른 버전의 프로젝트에서
`compose.yaml`을 띄웠다면 `db-info`로 실제 연결 DB를 확인한다.

## 4. 백업·복원

호스트 venv가 있으면 [백업 CLI와 충돌 해결](LOCAL_POSTGRES_BACKUP.md)을 우선 사용한다.
Docker PostgreSQL이 실행 중인 **DB 서버**에서 `deploy/scripts/backup_postgres.sh`와
`restore_postgres.sh`를 사용한다. 둘 다 같은 `compose.yaml`의 `db`를 대상으로 한다.
복원 전에 앱·worker의 쓰기 작업을 멈추고 안전 백업을 만든다. `PROGCONS_PYTHON`에 DB
서버의 앱 가상환경 Python 경로를 주면 복원 뒤 캐시 준비도 실행한다. DB 서버에 앱
가상환경이 없다면 복원 후 앱/worker 서버에서 `warm-feed-cache`를 직접 실행한다.

```bash
chmod +x deploy/scripts/*.sh
PROGCONS_BACKUP_DIR=/srv/progcons-backups deploy/scripts/backup_postgres.sh
deploy/scripts/restore_postgres.sh /srv/progcons-backups/progcons-YYYYMMDDTHHMMSSZ.dump
# 복원 뒤 앱 서버에서 (같은 DB와 Redis URL 사용):
source venv/bin/activate
python -m progcons.cli warm-feed-cache
python -m progcons.cli reconcile-research
```

기존 Windows PostgreSQL이나 로컬 Docker DB에서 가져올 때에는
[로컬 백업·복원 가이드](LOCAL_POSTGRES_BACKUP.md)의 `backup-postgres` 명령으로 custom
`.dump`를 만든 뒤 대상 DB 서버에서 복원한다. PostgreSQL 메이저 버전을 바꿀 때는
데이터 디렉터리를 바로 재사용하지 말고 논리 백업·복원을 거친다.

## 5. 점검

```bash
source venv/bin/activate
docker compose -f compose.yaml config --quiet
docker compose -f compose.yaml ps
python -m progcons.cli db-info
curl -fsS http://127.0.0.1/api/ready
```

- `.env`와 백업 파일을 공개 저장소에 포함하지 않았는가
- API·UI·worker가 같은 의도한 DB를 사용하는가
- scheduler가 중복 실행 중이지 않은가
- `/api/ready`가 200을 반환하는가
- DB·Redis 포트가 인터넷에 공개되지 않았는가
- 다른 폴더의 Compose 프로젝트가 별도 DB 볼륨을 쓰고 있지 않은가
