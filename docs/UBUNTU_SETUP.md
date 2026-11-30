# Ubuntu·WSL 첫 설치와 실행

> 2026-10-20: SEC 보안 패치 및 systemd/CD가 적용된 기존 호스트의 이름 변경은 [전용 이전 안내](PROJECT_RENAME_20261020.md)를 따른다. 아래 일반 설치·교체 절차를 해당 호스트에 그대로 실행하지 않는다.
2026-10-15 문서 개정 / 애플리케이션 0.16.53 기준.

Ubuntu PC·EC2·WSL2 Ubuntu에서 **DB·Redis·Nginx는 Docker, API·UI는 같은 Ubuntu의
Python 가상환경**으로 실행한다. 아래 명령은 Ubuntu Bash에서 프로젝트 루트를 기준으로
한 단계씩 실행한다. 오류가 나면 다음 단계로 넘어가지 않는다.
기존 서버의 코드 교체는 [Ubuntu·AWS 배포](UBUNTU_AWS_DEPLOYMENT.md)를 따른다.

## 1. OS와 실행 도구 준비

Python 3.11 이상과 Docker Engine·Compose 플러그인 설치 자체는 공식 안내를 따른다.

- [Python Unix 안내](https://docs.python.org/3/using/unix.html)
- [Docker Engine Ubuntu 설치](https://docs.docker.com/engine/install/ubuntu/)
- [Docker Compose 플러그인 설치](https://docs.docker.com/compose/install/linux/)

프로젝트 설치·원격 작업·진단에 사용할 Ubuntu 패키지를 준비한다.

```bash
sudo apt update
sudo apt install -y net-tools build-essential openssh-server unzip curl ca-certificates git procps util-linux
```

| 패키지 | 용도 |
| --- | --- |
| `net-tools` | `ifconfig`, `netstat`로 IP·포트 진단 (`ip`, `ss`도 사용 가능) |
| `build-essential` | 선택 의존성에 사전 빌드 wheel이 없을 때 컴파일 도구 제공 |
| `openssh-server` | 다른 PC의 SSH·SFTP 접속을 받을 때 사용 |
| `unzip` | 배포 ZIP 압축 해제 |
| `curl`, `ca-certificates` | HTTP 준비 상태·TLS 연결 확인 |
| `git` | 소스 관리·변경 비교 |
| `procps`, `util-linux` | 백그라운드 스크립트의 `ps`, `flock`, `setsid` 제공 |

가상환경 생성이 실패하면 설치한 Python 버전에 맞는 venv 패키지(예: Ubuntu 기본
Python의 `python3-venv`)를 추가한다. 소스 빌드에서 `Python.h`가 없다는 오류가 나면
동일 버전의 개발 헤더(예: `python3-dev`)도 설치한다. `build-essential`만으로 Python
개발 헤더까지 설치되는 것은 아니다.

### SSH와 WSL

SSH로 접속받을 때만 서버를 활성화한다. EC2는 기존 SSH 설정을 먼저 확인한다.

```bash
sudo systemctl enable --now ssh
systemctl status ssh --no-pager
```

WSL에서 systemd 관련 오류가 나면 [Microsoft systemd 안내](https://learn.microsoft.com/en-us/windows/wsl/systemd)를
따라 기존 `/etc/wsl.conf`를 보존하며 `[boot]`의 `systemd=true`를 설정한다.
작업을 저장한 뒤 Windows PowerShell에서 `wsl --shutdown`을 실행하고 Ubuntu를 다시 연다.
이 명령은 실행 중인 WSL 배포판과 그 안의 앱도 종료한다.
SSH 설치만으로 다른 노트북에서 WSL에 접속할 수 있는 것은 아니다. WSL 네트워크 방식,
Windows의 SSH 포트 사용 여부와 방화벽·포트 전달을 별도로 확인한다.

아래 Docker 절차는 **같은 Ubuntu 안의 Docker Engine**을 기준으로 한다.
Docker Desktop을 선택했다면 해당 배포판의 WSL 통합을 사용하고 Ubuntu에 별도 Engine을
중복 설치하지 않는다. Desktop의 소켓 권한·호스트 주소는 Engine 구성과 다를 수 있다.

## 2. Docker 권한과 연결 확인

Linux Engine 설치 후 일반 사용자에게 Docker 접근 권한을 준다. `docker` 그룹은
호스트의 root 수준 권한을 부여하므로 이 프로젝트를 운영하는 신뢰하는 계정에 적용한다.
[Docker 공식 후속 설정](https://docs.docker.com/engine/install/linux-postinstall/).

```bash
getent group docker || sudo groupadd docker
sudo usermod -aG docker "$USER"
newgrp docker
```

`newgrp`는 새 셸을 연다. 이 단계는 venv 활성화 전에 실행한다. SSH를 로그아웃하고
다시 접속해도 그룹 변경이 적용된다. 이후 **sudo 없이** 확인한다.

```bash
id -nG
docker version
docker compose version
docker ps
```

`permission denied ... /var/run/docker.sock`이면 권한이 아직 적용되지 않았거나 다른
Docker 소켓을 보고 있는 것이다. `ls -l /var/run/docker.sock`, `docker context show`로
확인한다. Engine 자체가 중지돼 있다면 `sudo systemctl start docker`로 시작한다.
소켓에 `chmod 666`을 주거나 복원용 Python 전체를 `sudo`로 실행해 우회하지 않는다.

## 3. 프로젝트·venv·설정 준비

ZIP은 홈 디렉터리에서 해제한다. WSL에서는 가능하면 `/mnt/c` 대신 Ubuntu 홈 안에서
소스·venv를 사용한다. 기존 프로젝트 폴더가 있으면 새 설치 명령으로 덮어쓰지 않고
[코드 교체 절차](UBUNTU_AWS_DEPLOYMENT.md#기존-ec2에서-압축본-교체-postgresql-데이터-유지)를 따른다.

```bash
cd "$HOME"
unzip progcons-news.zip
cd progcons-news
python3 --version
python3 -m venv venv
source venv/bin/activate
python -m pip install -e ".[ui,api]"
test -e .env || cp .env.example .env
chmod 600 .env
```

`python3`가 3.11 미만이면 위 venv 생성에 설치한 3.11 이상 실행 파일을 지정한다.
SBERT·HDBSCAN이 필요할 때만 `.[ui,api,embedding]`, 브라우저 수집이 필요할 때만
`.[ui,api,browser]`를 설치한다. Playwright 브라우저·OS 의존성은
[공식 설치 안내](https://playwright.dev/python/docs/browsers#install-system-dependencies)를 따른다.

`.env`를 편집해 `POSTGRES_USER`, `POSTGRES_DB`, `POSTGRES_PASSWORD`, `POSTGRES_PORT`와
`DATABASE_URL`, `POSTGRES_DATABASE_URL`을 일치시킨다. 아래 DB 예시는 사용자·DB 이름
`progcons`, 포트 5432 기준이다. 암호의 특수문자는 URL에서 인코딩한다.
기존 볼륨의 계정·암호는 `.env`만 바꿔도 변경되지 않는다.
Redis를 쓰려면 `REDIS_URL=redis://127.0.0.1:6379/0`을 설정한다.

## 4. DB·Redis를 먼저 시작하고 신규/복원을 선택

```bash
docker compose -f compose.yaml config --quiet
docker compose -f compose.yaml up -d db redis
docker compose -f compose.yaml ps
docker compose -f compose.yaml exec -T db pg_isready -U progcons -d progcons
python -m progcons.cli db-info
```

DB·Redis가 healthy인지, `db-info`가 의도한 PostgreSQL을 가리키는지 확인한다.
nginx만 시작해도 DB·Redis가 자동으로 시작되는 구성은 아니다.

| 상황 | 다음 작업 |
| --- | --- |
| 백업 없이 신규 시작 | `python -m progcons.cli init-db`로 앱 테이블 생성 |
| 기존 `.dump` 복원 | 아래 복원 명령 사용. 복원 전에 `init-db`·앱·스케줄러 실행을 생략 |
| 이미 쓰던 DB 그대로 연결 | 연결 대상을 확인한 뒤 5단계로 이동. 초기화·복원 불필요 |

백업 복원 예시(실제 파일명으로 변경):

```bash
python -m progcons.cli restore-postgres "$HOME/progcons-20261012T175355Z.dump" --backend docker
```

`init-db`를 먼저 실행했거나 앱을 먼저 켰다가 `topics_pkey` 의존성 오류가 났다면
[초기화 후 복원 충돌 해결](LOCAL_POSTGRES_BACKUP.md#7-init-db-이후-복원-충돌-해결-ubuntu-bash)을 따른다.
오래된 백업의 복원이 성공한 뒤에는 현재 코드의 누락 테이블을 생성하도록 `init-db`를
실행할 수 있다. 이 명령은 누락 테이블을 만들며 기존 컬럼·자료형 전체를 변환하는
마이그레이션은 아니다. `db-info`, `show-home`으로 확인하고 컬럼 오류가 있으면
[스키마 확인](DATA_INSPECTION.md#기존-postgresql과-코드의-테이블-확인)부터 진행한다.

## 5. API·UI 시작 후 Nginx 시작

nginx를 사용할 때 `.env`에 다음을 설정한다.

```dotenv
PROGCONS_API_UPSTREAM=host.docker.internal:8000
PROGCONS_UI_UPSTREAM=host.docker.internal:8501
PROGCONS_API_URL=http://127.0.0.1:8000
PROGCONS_UI_FORCE_API=true
```

DB 준비를 완료한 뒤 다음 순서로 시작한다. 첫 줄은 같은 DB·Redis 서비스가 이미
실행 중이어도 사용할 수 있다. 포그라운드로 띄운 API·UI가 있다면 먼저 종료한다.

```bash
docker compose -f compose.yaml up -d db redis
python -m progcons.cli background start api --host 0.0.0.0 --root-path /api
python -m progcons.cli background start ui --server.address=0.0.0.0 --server.headless=true
python -m progcons.cli background status all
curl -fsS http://127.0.0.1:8000/ready
curl -fsS http://127.0.0.1:8501/_stcore/health
docker compose -f compose.yaml up -d nginx
docker compose -f compose.yaml ps
curl -fsS http://127.0.0.1/api/ready
curl -fsS http://127.0.0.1/_stcore/health
```

처음 설치할 때도 위 명령으로 바로 백그라운드 UI를 시작할 수 있다.
`--server.headless=true`는 Streamlit 첫 실행 이메일 입력 안내와 브라우저 자동 열기를
생략한다. 포그라운드로 먼저 한 번 실행할 필요는 없다. 실행 명령·PID 확인과 HTTP 준비
완료는 다르므로 8501의 `/_stcore/health`가 `ok`인지 확인한다.
UI 로그가 `Email:`에서 끝나면 [이메일 안내 해결](BACKGROUND_JOBS.md#첫-실행-이메일-안내에서-ui가-시작되지-않을-때)을 따른다.

시작 직후 연결이 거부되면 로그에서 준비 완료를 확인한 뒤 상태 확인 명령을 다시 실행한다.
API·UI는 호스트 프로세스이므로 `docker compose ps`에 나오지 않는다.
nginx 컨테이너가 호스트 프로세스에 접속하므로 이 구성은 **둘 다 `0.0.0.0` 바인딩**을
사용한다. `127.0.0.1` 바인딩으로 바꾸면 Linux 브리지의 nginx에서 접근하지 못할 수 있다.
호스트 방화벽·EC2 보안 그룹에서 8000·8501은 외부에 열지 않고, 브라우저용 80만
테스트 PC IP에 허용한다. DB·Redis는 Compose 기본값인 루프백 게시를 유지한다.

브라우저는 `http://127.0.0.1/`, API 문서는 `http://127.0.0.1/api/docs`를 사용한다.
다른 노트북에서는 서버 LAN IP로 접속한다. WSL에서 LAN으로 들어오는 연결은
[WSL 네트워크 안내](https://learn.microsoft.com/en-us/windows/wsl/networking)에 따라 별도 설정한다.
Desktop 구성에서 nginx만 502가 나면 `host.docker.internal`이 Windows 호스트와 Ubuntu 중
어디를 가리키는지 확인한다. 포트 80 충돌이면 `ss -ltnp`와 `docker ps`로 기존 리스너를 확인한다.

nginx 없이 로컬 UI만 사용할 때는 `.env`의 `PROGCONS_UI_FORCE_API=false`로 설정하고
`python -m streamlit run streamlit_app.py --server.address=127.0.0.1`로 실행한다.
첫 실행의 `Email:`에서는 빈 상태로 Enter를 누르거나 `--server.headless=true`를
추가한다. nginx 없이 로컬 UI를 처음부터 백그라운드로 쓸 때도 가능하다:

```bash
python -m progcons.cli background start ui --server.address=127.0.0.1 --server.port=8501 --server.headless=true
curl -fsS http://127.0.0.1:8501/_stcore/health
```

포그라운드와 백그라운드 중 하나만 실행한다. 이 경로도 4단계의 DB 준비를 먼저 마쳐야 한다.

## 6. 데이터 확인 후 예약 실행

```bash
python -m progcons.cli show-home
python -m progcons.cli background start schedule
python -m progcons.cli background status all
```

예약 수집·분석은 API 비용을 발생시킬 수 있으므로 읽기 부하 테스트만 할 때는
`schedule`을 시작하지 않는다. 현재 일정은 [고정 브리핑 시간표](FIXED_BRIEFING_SCHEDULE.md)를 따른다.
`background` 실행은 로그아웃 후 계속되지만 호스트·WSL 재시작 후 자동 시작을 보장하지 않는다.

장애 시 `background logs api`, `background logs ui`, `docker compose -f compose.yaml logs --tail 100 nginx`로
해당 계층의 로그를 확인한다. [백그라운드 명령](BACKGROUND_JOBS.md),
[백업·복원](LOCAL_POSTGRES_BACKUP.md), [Windows·WSL 성능](WINDOWS_WSL_PERFORMANCE.md)도 참고한다.
