# 실행 위치와 서버 배치

> `.env.example`의 `RIGHTS_PROFILE=research`는 기존 비공개 수집·분석을 실행합니다. 외부 공개 전에는 [출처별 이용 조건](PORTFOLIO_RIGHTS.md)과 [임시 데이터 보관 정책](DATA_RETENTION.md)을 확인하세요. 가상 데모는 `RIGHTS_PROFILE=portfolio`입니다.


수집·분석·FastAPI·Streamlit은 동일한 Python 소스에서 실행한다. 기존 `compose.yaml`은
PostgreSQL·Redis·Nginx 인프라만 정의한다. Docker Compose 명령에 서비스를 지정해
서버 역할에 필요한 컨테이너만 시작한다. Python 앱의 연결 주소는 각 서버의 `.env`로
결정한다.

**한 서버 테스트**는 [README의 한 서버 실행](../README_OPERATIONS.md#한-서버에서-시작하기)을 사용한다. 아래 표는 기존 호스트 Python 프로세스 방식의 배치를 설명한다.

| 환경 | 서버 배치 | Compose 명령 | Python 프로세스 |
| --- | --- | --- | --- |
| 로컬 또는 EC2 테스트 | 한 서버 | DB 준비 전 `docker compose up -d db redis`, API·UI 준비 후 `docker compose up -d nginx` | 같은 서버에서 API·UI·scheduler·수동 분석 |
| 운영 앱 서버 | UI와 API 서버 | `docker compose up -d nginx` | API·UI |
| 운영 DB 서버 | 독립된 DB 서버 | `docker compose up -d db` | 백업 도구만 필요할 수 있음 |
| 운영 worker 서버 | 독립된 수집·분석 서버 | 필요한 Compose 서비스 없음 | scheduler·수동 분석 |

테스트에서 Nginx는 `host.docker.internal:8000`의 API와 `host.docker.internal:8501`의 UI를 바라본다.
브라우저는 `http://127.0.0.1/` 또는 `http://EC2_PUBLIC_IP/`로 Nginx에 접속한다.
이는 브라우저 → Nginx 주소이고 `PROGCONS_API_URL`과는 별개다. 호스트 Python
프로세스는 Compose 서비스가 아니므로 Nginx 업스트림에 Docker 서비스 이름
`api`·`ui`를 사용할 수 없다.
API 주소는 `http://EC2_PUBLIC_IP/api/health`이며, Nginx 뒤에서 문서까지 쓰려면
`background start api --host 0.0.0.0 --root-path /api`로 실행하고 `/api/docs`에 접속한다.
이 구성에서 UI도 `--server.address=0.0.0.0`으로 실행한다. Linux 브리지 nginx에서
호스트에 접속하므로 두 앱을 루프백에만 바인딩하지 않는다. 보안 그룹 8000과 8501은
외부에 열지 않는다. 전체 실행 순서는 [Ubuntu 설치 안내](UBUNTU_SETUP.md)를 따른다.

## 분리 운영 시 연결 주소

| 프로세스 | `.env`의 핵심 설정 |
| --- | --- |
| 앱 서버 API | `DATABASE_URL=postgresql+psycopg://USER:PASSWORD@db.internal:5432/DB` |
| 앱 서버 UI | `PROGCONS_API_URL=http://127.0.0.1:8000`, `PROGCONS_UI_FORCE_API=true` |
| 앱 서버 Nginx | `PROGCONS_API_UPSTREAM=host.docker.internal:8000`, `PROGCONS_UI_UPSTREAM=host.docker.internal:8501` |
| DB 서버 | `POSTGRES_BIND_ADDRESS=<DB_서버_사설_IP>`, `POSTGRES_USER`·`POSTGRES_PASSWORD`·`POSTGRES_DB` |
| worker 서버 | 앱 서버 API와 같은 DB의 `DATABASE_URL`, 수집·분석 API 키 |

Redis 캐시를 서버 간 공유하려면 앱·worker가 동일한 보호된 Redis와
`FEED_CACHE_NAMESPACE`를 사용한다. 현재 `compose.yaml`의 Redis는 루프백으로만
게시되고 인증이 없어 다른 서버에 그대로 공개하지 않는다. Redis 없이 운영하면 각
서버의 `REDIS_URL=`로 두며 DB에서 직접 조회한다.

Nginx와 API·UI를 서로 다른 서버에 둘 경우 `PROGCONS_*_UPSTREAM`에 사설 DNS
이름과 포트를 지정한다. 퍼블릭 IP를 내부 업스트림에 넣지 않는다. 서비스마다 호스트
이름이 필요하며 Docker Compose의 서비스 이름은 다른 서버에 전파되지 않는다.

## 같은 DB를 유지하려면

Compose의 named volume은 프로젝트 이름에 따라 구분된다. 압축을 새 폴더에 풀고
실행하면 기존 DB가 아닌 빈 볼륨을 사용할 수 있다. 현재 실행 중인 폴더와 Compose
프로젝트를 `docker compose ls`로 확인하고, `python -m progcons.cli db-info`로 실제
DB 접속 주소를 확인한다. 기존 데이터 보존이 필요하면 [백업·복원](LOCAL_POSTGRES_BACKUP.md)을
먼저 진행한다. `docker compose down -v`는 PostgreSQL 데이터 볼륨을 삭제하므로
사용하지 않는다.

[Ubuntu·AWS 배포 안내](UBUNTU_AWS_DEPLOYMENT.md)에 한 서버 설정, 서버별 실행,
보안 그룹 인바운드 표, 백그라운드 작업과 백업 절차가 있다.
