# 운영 환경 부하 시뮬레이션 적용 안내

최초 작성일: 2026-10-10 / 초기 설정 기준 0.16.53 / 최초 압축본 0.16.51. 2026-10-16 현재 서버는 0.16.54이며 [통합 케이스 스터디](PERFORMANCE_CASE_STUDY_20261016.md)에 설치·실측·최적화까지 연결했다. 이 문서의 초기 검증 메모는 당시 이력이고 이후 실제 LAN/Windows 시험은 [실측 결과](PERFORMANCE_RESULTS_20261016.md)를 따른다.

**현재 기본 실습은 32GB 노트북의 WSL2 Ubuntu 서버 + 16GB Windows 부하 생성기다.** 로컬 설치·연결·실행은 [6절](#6-wsl2-ubuntu-서버와-windows-부하-생성기로-반복-테스트)부터 진행한다. 1~5절은 공통 도구·지표 설명이며 EC2 SSH 터널 예시는 선택 경로다.

사용자가 제공한 Gemini 대화 PDF의 마지막 모니터링 답변과 앞선 코드 예제를 현재 저장소에 맞게 정리했다. 이 버전은 테스트 도구를 추가한다. 운영 수집·게시 일정, 모델, 기사·댓글 보관 정책, DB 스키마와 기존 `.env` 값은 변경하지 않는다. 코호트 별도 압축본에는 적용하지 않는다.

## PDF 예제에서 고친 부분

| PDF 예제·설명 | 현재 코드에 맞는 적용 |
| --- | --- |
| `docker stats postgres redis` | Compose 서비스는 `db`, `redis`. 실제 컨테이너 ID를 `docker compose ps`로 찾아 조회 |
| `htop -p $(pgrep -d, -f python)` | 현재 프로젝트 폴더에서 실행 중인 Python 프로세스를 매번 탐색. PID 재시작·추가 worker를 반영하고 다른 프로젝트는 제외 |
| `/경로/app.log`, `/경로/error.log` | `logs/ui.log`, `api.log`, `schedule.log`, `manager.log`, Manager 이벤트와 분야별 Agent 로그 |
| `python bench_read_api.py --target ...` | `python -m progcons.cli bench-read-api --base-url ...` |
| EC2 모니터링 창에서 테스트까지 실행 | 기본 절차는 EC2에서 모니터링, 별도 PC에서 요청 생성. EC2 자체 요청 생성은 생성기 부하가 포함된 진단 실험으로 구분 |
| 테스트 시작 60초에 반드시 캐시 만료 | 당일 홈 키는 실제 시각 / `HOME_AUTO_REFRESH_SECONDS` 구간으로 바뀜. 시작 시각과 일치하지 않음. 과거 홈·상세는 최대 1시간, 게시·복원 세대 변경은 별도 사건 |
| Redis 사용 시 PostgreSQL CPU가 거의 0 | CPU만으로 캐시 적중을 판정하지 않음. 수집·분석, 다른 쿼리, 캐시 제어 키도 영향을 줌 |
| 메모리 상승은 곧 누수, CPU 100%는 전체 서버 한계 | RSS 상승은 활성 세션·할당기·캐시 때문일 수도 있음. 회복 단계와 반복 결과로 판단. 프로세스 CPU 100%는 논리 코어 하나 기준 |
| Locust `GET /?issue_id=...`로 UI 클릭 재현 | 일반 HTTP GET은 Streamlit 정적 화면 셸만 받을 수 있음. API 측정과 실제 Playwright 브라우저 동작을 분리 |
| 존재하지 않는 댓글 등록, `new_record_page()`, 오래된 OpenAI 호출 예제 | 현재 UI에는 쓰기 기능이 없으므로 제거. UI 테스트는 메뉴·날짜·실제 `topic` 링크·체류·새로고침만 수행 |
| 사용자가 메뉴를 바꿀 때 늘 전체 코드 재실행 | 현재 UI는 `st.fragment(run_every=...)`도 사용. 자동 갱신은 fragment를 실행. 메뉴 링크는 페이지 이동으로 WebSocket 재연결이 생길 수 있음 |

## 1. 기존 폴더에 적용

압축 안의 `progcons-news-poc` 폴더에서 다음 변경 파일만 기존 작업 폴더에 반영해도 된다.

- `deploy/scripts/monitor.sh`, `scripts/monitor_resources.py`, `scripts/bench_streamlit_ui.py`
- `src/progcons/read_benchmark.py`, `src/progcons/cli.py`, `src/progcons/__init__.py`, `pyproject.toml`
- 관련 테스트·README·이 문서.

기존 `.env`, `venv`, `data`, `logs`, PostgreSQL 볼륨은 보존한다. 기존 환경의 도구·문서만 갱신하는 데 `init-db`, `upgrade-schema`, DB 복원, 예약 설정 적용은 필요 없다. 별도의 WSL Docker Engine으로 새로 옮겨 기존 DB가 없는 경우는 6.1절의 신규/복원 분기를 따른다. API·UI·스케줄러가 실행 중이어도 신규 도구 파일은 추가할 수 있다. 운영 실행 중인 코드 교체는 기존 작업 종료 시점에 진행하고, 이후 실행하는 벤치마크가 새 옵션을 인식하는지 `--help`로 확인한다.

Ubuntu에서 기존 가상환경을 활성화한다.

```bash
cd /home/ubuntu/progcons-news-poc
source venv/bin/activate
python -m progcons.cli bench-read-api --help
```

설치된 소스 위치가 다르면 실제 실행 중인 프로젝트 폴더에서 작업한다. 새 PC에서 테스트 도구를 설치할 때는 별도 작업 폴더에 압축을 풀고 가상환경을 만든다. Windows에서는 `py -3 -m venv venv`, `.\venv\Scripts\Activate.ps1`, `python -m pip install -e ".[api,browser]"` 순서로 준비한다. 테스트 PC에는 `.env`의 DB 접속 정보나 OpenAI 키를 복사할 필요가 없다.

## 2. Ubuntu 서버에서 모니터링 시작 (WSL2·EC2 공통)

tmux가 없다면 한 번 설치한다. Python 모니터는 표준 라이브러리만 사용하여 htop 설치가 필수는 아니다. htop을 추가로 켜서 전체 호스트 상태를 볼 수도 있다.

```bash
sudo apt-get update
sudo apt-get install -y tmux htop
bash deploy/scripts/monitor.sh
```

자동으로 네 창을 만든다.

1. 호스트: CPU 수·load average·가용 RAM·Swap·이 프로젝트의 Python 프로세스 PID/CPU/RSS.
2. 컨테이너: 현재 Compose의 DB·Redis 자원과 Redis 전역 누적 카운터.
3. 로그: UI/API/스케줄러/Manager/분야 Agent 로그. 없는 로그는 `tail -F`가 생성·교체를 기다림.
4. 측정 안내·메모용 셸. 요청 생성 명령을 자동으로 실행하지 않음.

호스트와 컨테이너 측정값은 `logs/performance/<UTC시각>/host.jsonl`, `infrastructure.jsonl`에 기록된다. 기본 간격은 5초이며 Docker 조회 시간은 추가될 수 있다. Docker 조회 권한이나 서비스가 없으면 해당 상태를 표시하고 다른 모니터링은 유지한다. DB·Redis·API·UI를 자동 시작하거나 종료하지 않는다.

`Ctrl+b` 후 방향키로 창 이동, `Ctrl+b` 후 `z`로 창 확대, `Ctrl+b` 후 `d`로 분리한다. 재접속은 `tmux attach-session -t progcons-monitor`. 완전히 종료하려면 `tmux kill-session -t progcons-monitor`를 사용한다. 세션 종료는 모니터만 종료한다.

tmux 없이 5분간 측정하려면:

```bash
python scripts/monitor_resources.py --view all --interval 5 --duration 300 --output logs/performance/baseline.jsonl
```

Compose를 다른 프로젝트 이름으로 실행했다면 그 이름을 유지한다.

```bash
COMPOSE_PROJECT_NAME=실제프로젝트이름 bash deploy/scripts/monitor.sh
```

`docker compose ls`와 `docker compose ps`로 확인한다. Redis 없이 쓰거나 다른 서버에서 DB를 운영하면 컨테이너 창에 전부 표시되지 않는 것이 정상이다. 분리 서버에서는 그 서버에서도 측정하고 UTC 시각으로 맞춰 비교한다. 이 도구는 AWS 인스턴스 유형을 추정하지 않는다. EC2 콘솔의 실제 유형·vCPU/RAM을 별도 기록한다.

## 3. API 읽기 기준값 측정 (EC2 SSH 터널 예시)

WSL2 로컬 실습의 Nginx·포트 전달·LAN URL은 6절을 사용한다. 아래 SSH 터널은 EC2 등 별도 SSH 서버를 측정하는 경우의 예시다.

UI가 DB 직접 조회 모드이면 API 테스트는 FastAPI 읽기 경로에 대한 별도 실험이다. Streamlit 전체 성능으로 해석하지 않는다. 기존 `.env`의 UI 연결 모드를 테스트 때문에 바꾸지 않는다.

API가 실행되지 않는 경우, API 측정을 할 때만 기존 가상환경에서 별도 시작한다.

```bash
python -m progcons.cli background status api
python -m progcons.cli background start api
```

API는 기본 `127.0.0.1:8000`에 유지한다. 로컬 테스트 PC의 별도 터미널에서 SSH 터널을 열 수 있다. `ubuntu@SERVER`는 실제 접속 주소로 바꾸고 평소 SSH 키 설정을 사용한다.

```bash
ssh -N -L 18000:127.0.0.1:8000 -L 18501:127.0.0.1:8501 ubuntu@SERVER
```

이 터널을 유지한 채 테스트 PC의 프로젝트 가상환경에서 실행한다. SSH 터널 경유 지연도 결과에 포함된다. 아래 날짜는 예시이므로 실제 READY 게시물이 있는 날짜로 지정한다.

```bash
python -m progcons.cli bench-read-api --base-url http://127.0.0.1:18000 --briefing-date 2026-10-10 --users 1 --rate 1 --duration 180 --samples-csv reports/performance/idle-requests.csv --output-json reports/performance/idle-summary.json
python -m progcons.cli bench-read-api --base-url http://127.0.0.1:18000 --briefing-date 2026-10-10 --users 20 --rate 10 --duration 180 --samples-csv reports/performance/load-requests.csv --output-json reports/performance/load-summary.json
```

Nginx가 있는 구성에서는 `--base-url http://SERVER/api`를 사용한다. Nginx가 없으면 `/api`를 붙이지 않는다. Streamlit UI 주소나 8501 포트는 API 측정의 대상 주소가 아니다.

결과에서 확인할 항목:

- `published_topics`: 발견한 공개 이슈 수. 0이면 빈 홈만 측정했으며 상세는 검증하지 않은 것이다.
- `max_in_flight`: 실제 동시에 진행된 HTTP 요청 수. `users=20`은 WebSocket 세션 20개를 의미하지 않는다.
- `offered_tps` / `achieved_tps`: 설정한 요청 빈도 / 실제 완료 처리량.
- `skipped_requests`, `schedule_lag_ms_p95`: 응답 대기 등으로 예정된 부하를 만들지 못한 정도. 측정 시간을 넘으면 새 요청 전송을 끝낸다.
- `errors`, `error_rate`, `latency_ms`: 에러와 전체 p50/p95/p99. 전체 지연 집계에는 에러 응답도 포함된다.
- `windows`: 완료 시각 기준 10초별 요청 수·처리량·에러·p50/p95/p99. `--window-seconds`로 간격을 조정한다.
- CSV: 요청 시작 UTC, 시작/완료 경과 초, route, HTTP 상태/접속 오류 종류, 지연, 예정 시각에서 늦어진 시간.

공개 ID를 찾는 사전 홈 GET은 집계에서 제외하며 홈 캐시를 미리 채울 수 있다. 따라서 첫 측정 요청을 차가운 캐시로 간주하지 않는다. 기존 비율인 홈 60%, 상세 20%, 관점 20% GET을 유지한다. 새 버전은 `all_categories`의 공개 항목도 ID 후보에 포함한다. 출력 파일은 지정 시 덮어쓰므로 실험마다 파일명을 다르게 한다.

전체 p95만으로는 짧은 지연 급증이 묻힐 수 있다. CSV의 UTC와 서버 JSONL을 맞추고 특히 `home`의 시간별 지연을 본다. 180초 측정은 당일 홈의 여러 갱신 구간을 포함하지만 과거 홈·상세의 1시간 TTL을 검증하지 않는다. 당일 조회 구간 변화와 READY 공개에 따른 generation 변경·예열은 별도로 구분한다.

## 4. 지표를 확인하는 순서

| 비교 단계 | 주요 지표 | 해석 |
| --- | --- | --- |
| 먼저 3~5분의 평상시 | 가용 RAM, UI/API RSS, worker 활동, DB/Redis 변화 | 비교 기준. 대기 중인 schedule 프로세스만으로 분석 중이라고 판단하지 않음 |
| 1명·낮은 빈도 | 에러, 공개 ID, p50/p95, 각 route | 기본 기능과 올바른 접속 대상 확인 |
| 20명·10 GET/초 목표 | 실측 TPS, 실제 in-flight, p95/p99, CPU, MemAvailable, Swap | 설정값만으로 목표 달성을 선언하지 않음. p95 2초는 임시 평가 목표 |
| 정상 수집·분석 중 같은 조건 | Agent 활동, UI/API, DB, 지연·에러 | 내부 작업과의 경쟁 확인. 테스트 때문에 LLM 분석을 강제 실행하지 않음 |
| 부하 종료 후 3~5분 | 남은 세션, RSS·가용 RAM 안정, 에러 회복 | RSS가 즉시 줄지 않는 것만으로 누수라고 단정하지 않음. 반복 시 한계 없이 증가하는지 확인 |

Redis hits/misses는 전체 클라이언트의 누적 카운터이며 generation 등 제어 키도 포함한다. 홈·상세 응답 캐시의 정확한 적중률은 아니다. `docker stats`의 NetIO/BlockIO도 누적값이므로 큰 값만으로 현재 부하가 높다고 판단하지 않는다. 시간 구간의 차이와 UTC를 맞춘다. 모니터의 Docker 조회와 Redis INFO에도 작은 측정 비용이 있다.

PostgreSQL 접속 수를 추가로 확인하려면 DB 컨테이너가 있는 서버에서 아래 읽기 집계를 사용할 수 있다.

```bash
docker compose exec -T db sh -c 'psql -U "$POSTGRES_USER" -d "$POSTGRES_DB" -c "SELECT state, count(*) FROM pg_stat_activity GROUP BY state;"'
```

한 코어의 CPU 포화, 가용 RAM 감소·Swap 증가, 계속되는 타임아웃, 회복되지 않는 에러를 함께 확인한다. 어떤 값이 먼저 악화됐는지 기록하고 다음 부하 단계로 넘어갈지 결정한다. 200~500명은 후속 실험의 후보 규모이며 현재 서버의 수용 실적이 아니다.

## 5. 실제 UI 행동을 측정하는 Playwright

아래 `127.0.0.1:18501` 예시는 3절의 SSH 터널용이다. WSL2 서버를 16GB 노트북에서 측정할 때는 6.7절의 서버 LAN URL을 사용한다.

PDF의 Locust·동기 Playwright·LLM 혼합 예제를 독립된 async Playwright 스크립트로 바꿨다. 실제 메뉴와 관점 링크를 클릭하고, 지정한 과거 날짜는 날짜 입력 위젯으로 변경한다. Chromium 하나를 재사용하고 방문마다 독립 context/page를 만든다. 체류하는 동안 페이지를 유지해 앱 자체의 자동 갱신도 발생할 수 있다. UI 작업 지연에는 화면 렌더링과 통신이 포함되므로 HTTP 응답 시간과 다르다.

테스트 PC에서 준비한다.

```bash
python -m pip install -e ".[browser]"
python -m playwright install chromium
```

먼저 소수의 방문을 확인한다.

```bash
python scripts/bench_streamlit_ui.py --base-url http://127.0.0.1:18501 --briefing-date 2026-10-10 --profile early --users 2 --visits 10 --output-dir reports/performance/ui-early
```

성장기 행동과 60초 자동 갱신을 포함하는 체류 예시:

```bash
python scripts/bench_streamlit_ui.py --base-url http://127.0.0.1:18501 --briefing-date 2026-10-10 --archive-date 2026-10-09 --profile growth --users 5 --visits 10 --dwell-seconds 75 --output-dir reports/performance/ui-growth
```

- `early`: 지인 80%, 탐색자 20%. 주요 이슈 중심으로 일부 메뉴·상세를 탐색한다.
- `growth`: 직장인 30%, 깊게 읽는 독자 20%, 눈팅 40%, 탐색자 10%. 깊게 읽는 독자는 지정한 과거 날짜도 조회한다.
- `burst`: 속보 독자 80%, 탐색자 20%. 표시된 실제 이슈를 열고 체류 후 한 번 새로고침한다.
- `--users`: 동시 context 상한. `--visits`: 합계 방문 수. `--arrival-interval`: 방문 예약 간격.
- `--dwell-seconds`: 실제 체류 시간. `--max-duration`: 전체 실행 제한 시간.
- `--seed`: 행동 조합 재현. `--headed`: 브라우저 화면을 보면서 확인.

프로필 비중과 공통 도착 간격을 제어하는 첫 구현이다. 24시간을 압축하는 가상 시간대 모델, LLM의 심리 판단, 취약점 스캐너, nGrinder 연동은 이 버전의 구현 범위에 포함되지 않는다. 사용자별 반복 횟수로 가상 시간을 진행시키는 PDF 예제는 공통 시간축이 되지 않으므로 사용하지 않는다. 메뉴·상세는 `target=_self` 링크라서 같은 context를 유지해도 페이지 이동 때 WebSocket이 다시 연결될 수 있다.

결과는 `ui-events.csv`, `ui-summary.json`이다. 상세 링크가 없으면 생략 횟수를 기록한다. 실제 렌더링을 기다리므로 정적 HTML만 받아 성공으로 집계하지 않는다. 기사·댓글 텍스트와 인증 정보는 결과에 저장하지 않는다. 스크립트는 뉴스 조회만 하며 LLM 호출·DB 쓰기 작업을 수행하지 않는다. 최대 시간으로 중단되면 부분 CSV를 남기고 종료 코드 2를 반환한다.

## 6. WSL2 Ubuntu 서버와 Windows 부하 생성기로 반복 테스트

2026-10-15 개정. **32GB 노트북의 WSL2 Ubuntu = 서버**, **16GB 노트북의 Windows = 부하 생성기**다. 기본 경로는 서버 Windows의 LAN IP와 80번 포트이며, Windows 포트 전달 → WSL Ubuntu의 Nginx → API/UI 순서로 연결한다. 서버 앱을 Windows Python으로 실행하는 이전 절차는 이 구성에 사용하지 않는다.

| 실행 위치 | 담당 작업 | 사용하는 터미널 |
| --- | --- | --- |
| 32GB / WSL2 Ubuntu | 프로젝트·Linux venv·API·UI·필요한 스케줄러·Docker Engine·DB·Redis·Nginx·Linux 모니터 | Ubuntu Bash |
| 32GB / Windows 호스트 | WSL 상태·메모리 한도, LAN IP·포트 전달·Windows 방화벽, 전체 호스트 자원 확인 | PowerShell, 네트워크 변경은 관리자 권한 |
| 16GB / Windows | API 벤치마크·Playwright, 요청 CSV·요약 JSON 저장 | 일반 PowerShell |

이 절차는 **같은 WSL Ubuntu에 설치한 Docker Engine**을 기준으로 한다. Docker Desktop WSL 통합의 CLI를 쓰는 것과 같은 구성이 아니다. 새 설치는 [Ubuntu·WSL 첫 설치와 실행](UBUNTU_SETUP.md)을 먼저 완료한다. 아래는 준비된 환경에 부하 테스트를 연결하는 절차다. 1~5절의 지표 해석은 그대로 적용하며, SSH 터널 주소 예시 대신 이 절의 LAN 주소를 사용한다.

### 6.1 WSL·Docker·데이터 위치부터 확인

**32GB Windows / PowerShell**:

```powershell
wsl --list --verbose
wsl --version
ipconfig
```

배포판 이름과 VERSION=2를 확인한다. 이하 예시는 배포판 `Ubuntu`, 서버 Wi-Fi IPv4 `192.168.0.20`, 생성기 `192.168.0.30`이다. 실제 이름·주소로 바꾼다. 서버 LAN IP는 Wi-Fi/Ethernet 어댑터 주소이며 `vEthernet (WSL)` 주소가 아니다.

**32GB WSL Ubuntu / Bash**:

```bash
uname -m
ps -p 1 -o comm=
hostname
docker context show
docker info --format '{{.Name}} | {{.OperatingSystem}}'
systemctl is-active docker
docker compose version
```

Docker 서버가 이 Ubuntu의 Engine인지 확인한다. `systemctl`을 쓸 수 없다면 [WSL systemd 안내](https://learn.microsoft.com/en-us/windows/wsl/systemd)에 따라 기존 `/etc/wsl.conf`를 보존하면서 설정한다. `wsl --shutdown`은 모든 WSL 배포판과 그 안의 앱을 종료하므로 작업을 저장하고 서비스가 쉬는 때 적용한다.

Docker Desktop을 이미 쓰고 있다면 이 Ubuntu의 WSL 통합과 별도 Engine을 중복 구성하지 않는다. 전환 전에 원래 Docker의 데이터·백업을 확인하고, Engine 설치·그룹 권한은 [Ubuntu 준비 1~2절](UBUNTU_SETUP.md#1-os와-실행-도구-준비)을 따른다. `docker info`가 Desktop을 가리키면 이후의 호스트 주소·포트 전달 가정을 그대로 적용하지 않는다. Desktop을 계속 사용하는 구성은 별도의 업스트림 연결 확인이 필요하다.

**Desktop의 볼륨과 Ubuntu Engine의 볼륨은 별개다.** 같은 Compose 서비스·볼륨 이름이어도 DB 데이터가 자동으로 이동하지 않는다. 이미 WSL Engine에 최근 백업을 복원했다면 그 DB를 유지한다. 새 Engine으로 옮기는 경우에는 [DB·Redis 준비와 신규/복원 분기](UBUNTU_SETUP.md#4-dbredis를-먼저-시작하고-신규복원을-선택)를 따른다. 백업 복원 전에 `init-db`·앱·스케줄러를 시작하지 않는다. 데이터가 필요하면 `docker compose down -v`를 실행하지 않는다.

Windows의 `D:/...` 경로는 WSL에서 `/mnt/d/...`이다. 복원 파일은 실제 최신 백업을 선택한다. 문서의 테스트 날짜가 10월 10일이라고 해서 그 날짜의 DB 백업을 선택할 필요는 없다. 복원 후 해당 날짜의 게시물을 확인하고, 비어 있으면 DB 접속 대상·백업 시점·게시 데이터부터 확인한다.

### 6.2 서버 프로젝트·Linux venv 준비

**32GB WSL Ubuntu / Bash**에서 기존 프로젝트 루트로 이동한다. 예시는 `~/progcons-news-poc`이며 실제 실행 폴더를 사용한다. 소스·venv는 가능하면 `/mnt/c` 대신 Ubuntu 홈 파일시스템에 둔다. Windows의 venv를 복사하지 않는다.

```bash
cd ~/progcons-news-poc
python3 --version
# WSL용 venv가 없을 때만 생성한다. Python 3.11 이상이어야 한다.
# python3 -m venv venv
source venv/bin/activate
python -m pip install -e ".[api,ui]"
python -m progcons.cli bench-read-api --help
python -m progcons.cli db-info
docker compose -f compose.yaml ps
```

신규 환경의 venv·설정·DB 준비는 [Ubuntu 준비 3~4절](UBUNTU_SETUP.md#3-프로젝트venv설정-준비)을 따른다. 이미 정상 복원한 DB를 이 문서 변경 때문에 다시 초기화·복원하지 않는다. `.env`의 DB·Redis 주소는 같은 Ubuntu Engine의 loopback 게시 포트와 일치시킨다. Windows 경로를 담은 백업·로그 설정도 WSL 경로인지 확인한다.

UI 조회 모드인 `PROGCONS_UI_FORCE_API`·`PROGCONS_API_URL`은 현재 값을 유지하고 실험 기록에 남긴다. Nginx 경유 접속 자체가 UI의 DB 직접 조회 모드를 API 조회 모드로 바꾸지는 않는다. 기본 읽기 부하 실험에서는 수집·LLM 분석을 새로 시작하지 않는다. 기존 스케줄러가 실행 중이면 해당 상태와 작업 시간을 기록하고, 별도의 수집·분석 동시 실행 실험과 구분한다.

### 6.3 WSL 안에서 API·UI → Nginx 순서로 준비

**32GB WSL Ubuntu의 `.env`**에서 Nginx 관련 값을 확인한다. 기존 DB·모델·보관 정책은 유지한다.

```dotenv
PROGCONS_HTTP_PORT=80
PROGCONS_API_UPSTREAM=host.docker.internal:8000
PROGCONS_UI_UPSTREAM=host.docker.internal:8501
```

이 Engine 구성에서는 Compose의 `extra_hosts: host.docker.internal:host-gateway`가 Nginx 컨테이너에서 같은 Ubuntu 호스트로 연결한다. API/UI는 컨테이너가 접근하도록 `0.0.0.0`에 바인딩한다. `--root-path /api`는 프록시 뒤 API 문서 경로를 맞춘다. UI는 첫 실행 이메일 입력에서 멈추지 않도록 headless로 시작한다.

**32GB WSL Ubuntu / Bash**:

```bash
python -m progcons.cli background status api
python -m progcons.cli background status ui
```

이미 실행 중인 API/UI가 같은 설정이면 유지한다. 설정을 바꿔야 하는 경우에만 해당 서비스에 `background stop api`, `background stop ui`를 실행하고 종료를 확인한 뒤 아래 start 명령을 사용한다. 이미 같은 포트의 프로세스가 있는데 중복 시작하지 않는다.

```bash
# DB 복원·연결 확인을 마친 상태에서 실행한다.
docker compose -f compose.yaml up -d db redis
python -m progcons.cli background start api --host 0.0.0.0 --root-path /api
python -m progcons.cli background start ui --server.address=0.0.0.0 --server.headless=true
curl -fsS http://127.0.0.1:8000/ready
curl -fsS http://127.0.0.1:8501/_stcore/health
docker compose -f compose.yaml up -d nginx
docker compose -f compose.yaml exec -T nginx nginx -t
curl -fsS http://127.0.0.1/api/ready
curl -fsS http://127.0.0.1/_stcore/health
```

시작 직후 연결이 거부되면 API/UI 로그에서 준비 완료를 확인한 뒤 상태 확인 명령을 다시 실행한다. API 준비 상태·UI health만으로 실제 날짜·상세 링크·화면 렌더링을 검증한 것은 아니다. 아래 브라우저 확인까지 진행한다.

### 6.4 WSL에서 Ubuntu용 모니터 시작

**32GB WSL Ubuntu / Bash**:

```bash
sudo apt-get update
sudo apt-get install -y tmux htop
cd ~/progcons-news-poc
source venv/bin/activate
bash deploy/scripts/monitor.sh
```

`monitor.ps1`·`monitor_windows.py`는 Windows 네이티브 앱 프로세스용이므로 이 서버의 주 모니터로 사용하지 않는다. Ubuntu 모니터는 Linux `/proc`에서 같은 프로젝트의 API/UI·worker를 탐색한다. 자세한 내용은 2절을 참조한다. tmux 없이 5분간 기록하려면:

```bash
python scripts/monitor_resources.py --view all --interval 5 --duration 300 --output logs/performance/wsl-baseline.jsonl
```

tmux의 기본 기록은 `logs/performance/<UTC시각>/host.jsonl`, `infrastructure.jsonl`이다. 호스트 값은 WSL 측 CPU·메모리·Swap이며 Windows 전체 가용 RAM이 아니다. **32GB Windows에서는 작업 관리자도 함께** 열어 전체 메모리, `vmmemWSL` / `vmmem`, 다른 앱의 부하를 확인한다. WSL 값과 Windows 값을 단순 합산하지 않는다.

자동 컨테이너 기록 대상은 DB·Redis다. Nginx는 별도의 **WSL Bash**에서 확인한다.

```bash
nginx_id="$(docker compose -f compose.yaml ps --status running -q nginx)"
if [ -n "$nginx_id" ]; then docker stats "$nginx_id"; else echo 'Nginx is not running'; fi
```

로그용 별도 WSL 터미널:

```bash
docker compose -f compose.yaml logs -f --tail 100 --timestamps nginx
```

컨테이너가 재생성되면 ID를 다시 찾는다. NetIO/BlockIO는 누적값이며 p95/p99는 벤치마크 결과에서 확인한다. 기본 Nginx access 로그에 요청 처리 시간 필드가 있다고 가정하지 않는다.

### 6.5 Windows 10 / WSL2 NAT의 80번 포트를 LAN으로 연결

이 절은 Windows 10에서도 사용하는 **NAT + TCP portproxy**를 기준으로 한다. Windows 11의 mirrored networking은 별도 방식이므로 혼합 적용하지 않는다. 서버 Windows의 Nginx나 Docker Desktop이 이미 LAN의 80번 포트를 사용하면 기존 리스너를 확인하고 충돌을 해결한 뒤 진행한다.

**32GB Windows / 관리자 PowerShell**에서 확인한다.

```powershell
wsl --list --verbose
wsl -d Ubuntu ip -4 addr show eth0
netsh interface portproxy show v4tov4
Get-NetConnectionProfile
Get-Service iphlpsvc
```

Ubuntu `eth0`에 표시된 실제 IPv4를 아래 `$wslIp`에 넣는다. `hostname -I`에는 Docker 브리지 등 여러 IP가 포함될 수 있으므로 첫 값을 무조건 선택하지 않는다. 모든 IP는 예시다. 신뢰하는 집 LAN의 Windows 네트워크 프로필은 Private인지 확인한다. IP Helper 서비스가 중지돼 있다면 원인과 관리 정책을 확인하고 portproxy 사용을 위해 시작한다.

```powershell
$serverLanIp = "192.168.0.20"
$generatorIp = "192.168.0.30"
$wslIp = "172.30.98.229"
netsh interface portproxy add v4tov4 listenaddress=$serverLanIp listenport=80 connectaddress=$wslIp connectport=80
New-NetFirewallRule -DisplayName "ProgCons WSL nginx test" -Direction Inbound -Action Allow -Protocol TCP -LocalAddress $serverLanIp -LocalPort 80 -RemoteAddress $generatorIp -Profile Private
```

같은 listenaddress/port 항목이 이미 있으면 추가를 반복하지 않고 기존 항목을 확인한 뒤 `add` 대신 `set v4tov4`로 목적지를 갱신한다. WSL 재시작 후 Ubuntu IP가 바뀔 수 있으므로 다시 확인한다. 서버 LAN IP도 DHCP로 달라질 수 있다. Windows 방화벽 허용만으로 WSL 포트 전달이 완료되는 것은 아니다.

Ubuntu에서 UFW 등 별도 방화벽을 사용한다면 WSL 쪽 80번 도달 여부도 확인한다. portproxy 경유 연결의 송신원은 Windows 쪽으로 보일 수 있다. Ubuntu의 허용 원본을 생성기 IP로만 단정하지 않고, Windows에서 생성기 IP를 제한하며 실제 도달 원본을 확인한다. 전체 방화벽을 해제해 우회하지 않는다.

### 6.6 16GB Windows에서 접속·API 기준값 확인

16GB 쪽에는 Docker·WSL이 필요 없다. 프로젝트를 별도 폴더에 풀고 **16GB Windows / 일반 PowerShell**에서 준비한다. Python은 3.11 이상을 사용한다.

```powershell
py -3 -m venv venv
.\venv\Scripts\Activate.ps1
python -m pip install -e ".[browser]"
Test-NetConnection 192.168.0.20 -Port 80
Invoke-RestMethod http://192.168.0.20/api/ready
```

16GB 브라우저에서 `http://192.168.0.20/`의 실제 화면과 대상 날짜도 확인한다. 생성기에 DB·OpenAI 키나 서버의 `.env`·venv를 복사하지 않는다.

| 접속 대상 | 16GB에서 지정할 URL | WSL 안의 연결 경로 |
| --- | --- | --- |
| UI | `http://192.168.0.20/` | Nginx → Streamlit 8501 |
| API 준비 확인 | `http://192.168.0.20/api/ready` | Nginx → FastAPI 8000의 `/ready` |
| API 측정 base URL | `http://192.168.0.20/api` | Nginx → FastAPI |
| Playwright base URL | `http://192.168.0.20/` | Nginx → UI / WebSocket |

```powershell
python -m progcons.cli bench-read-api --base-url http://192.168.0.20/api --briefing-date 2026-10-10 --users 1 --rate 1 --duration 180 --samples-csv reports/performance/wsl-nginx-idle.csv --output-json reports/performance/wsl-nginx-idle.json
python -m progcons.cli bench-read-api --base-url http://192.168.0.20/api --briefing-date 2026-10-10 --users 20 --rate 10 --duration 180 --samples-csv reports/performance/wsl-nginx-load.csv --output-json reports/performance/wsl-nginx-load.json
```

날짜는 실제 공개 데이터가 있는 날로 바꾼다. `published_topics=0`이면 빈 홈만 측정한 것이다. 실험마다 파일명을 바꾼다. 이 LAN 경로에는 SSH 터널이 필요 없다. UI가 DB 직접 조회 모드라면 API 결과는 UI 전체 성능이 아니다.

### 6.7 UI 동작은 소수부터 확인

**16GB Windows / PowerShell**:

```powershell
python -m playwright install chromium
python scripts/bench_streamlit_ui.py --base-url http://192.168.0.20/ --briefing-date 2026-10-10 --profile growth --headed --users 1 --visits 1 --output-dir reports/performance/wsl-nginx-ui-smoke
```

현재 Playwright의 공식 Windows 지원은 Windows 11 이상이다. 생성기가 Windows 10이면 최신 Chromium 설치·실행을 보장하지 않으므로 API 측정부터 진행한다. 서버를 WSL로 옮기는 것만으로 생성기 OS 제약이 해결되지는 않는다. 이 문서는 Playwright를 임의의 구버전으로 고정하지 않는다.

클릭이 정상 동작하면 5절의 early/growth/burst 조건에서 주소를 LAN URL로 바꿔 단계적으로 늘린다. 16GB 쪽 CPU·가용 RAM도 확인한다. 생성기 브라우저 포화를 서버 한계로 판단하지 않는다. 캐시 미스 봇은 별도 구현이며 이 버전은 정상 조회·UI 행동 테스트를 제공한다.

### 6.8 8000·8501 직접 접속은 선택 비교 실험

기본 측정은 80번으로 진행한다. 8000·8501에 직접 접속하려면 Windows 허용 규칙뿐 아니라 **각 포트의 WSL 전달**도 필요하다. 같은 관리자 PowerShell에서 실제 IP 변수들을 설정한 뒤 비교용 항목만 추가한다.

```powershell
foreach ($port in @(8000,8501)) {
    netsh interface portproxy add v4tov4 listenaddress=$serverLanIp listenport=$port connectaddress=$wslIp connectport=$port
}
New-NetFirewallRule -DisplayName "ProgCons WSL direct comparison" -Direction Inbound -Action Allow -Protocol TCP -LocalAddress $serverLanIp -LocalPort 8000,8501 -RemoteAddress $generatorIp -Profile Private
```

생성기의 API base URL은 `http://192.168.0.20:8000`, UI는 `http://192.168.0.20:8501`을 사용한다. 직접 API base URL에는 `/api`를 붙이지 않는다. 같은 날짜·부하·캐시 조건에서 `wsl-direct-...`처럼 다른 파일에 기록한다. Nginx는 켜둬도 되며 테스트 도구가 Nginx를 자동 종료하지 않는다. p95 차이만으로 Nginx가 추가한 지연을 확정하지 않는다.

### 6.9 문제 분리와 실험 종료

| 확인 결과 | 다음 확인 대상 |
| --- | --- |
| WSL 안의 8000/8501이 응답하지 않음 | Linux venv, API/UI 로그, DB 연결, 시작 완료·포트 충돌 |
| WSL 안의 80이 502/504 | Ubuntu Engine·host-gateway, API/UI의 0.0.0.0 바인딩, Nginx 로그 |
| WSL 안의 80은 정상, 16GB에서 접속 실패 | Windows LAN IP, portproxy의 listenaddress·WSL 목적지 IP, IP Helper, Windows/WSL 방화벽, 공유기 클라이언트 격리 |
| API는 정상, 실제 UI·연결 유지 실패 | Streamlit 로그·실제 WebSocket 연결. health만으로 정상 판정하지 않음 |
| DB·게시물이 이전과 다름 | Docker Engine/context, Compose 프로젝트·볼륨, `.env`, 선택한 백업·조회 날짜 |

기존 앱이나 DB는 삭제하지 않고 이 테스트를 위해 **직접 추가한 항목만** 종료 후 정리한다. 아래는 32GB 관리자 PowerShell이며 IP는 추가 당시와 같은 값을 사용한다.

```powershell
netsh interface portproxy delete v4tov4 listenaddress=$serverLanIp listenport=80
Remove-NetFirewallRule -DisplayName "ProgCons WSL nginx test"
# 비교용을 추가한 경우에만:
foreach ($port in @(8000,8501)) {
    netsh interface portproxy delete v4tov4 listenaddress=$serverLanIp listenport=$port
}
Remove-NetFirewallRule -DisplayName "ProgCons WSL direct comparison"
```

모니터는 tmux 세션 종료나 Ctrl+C로 중지한다. WSL 재시작 후 API/UI·스케줄러 자동 시작은 background 명령만으로 보장되지 않는다. 재개할 때 서비스·DB·포트 전달을 순서대로 확인한다.

### 6.10 자원 한도와 결과 해석

첫 실험은 현재 WSL 할당량에서 기준값을 얻는다. AWS의 자원 예산에 가까운 추가 실험에서는 Windows `%UserProfile%\.wslconfig`의 기존 `[wsl2]`에 예를 들어 `memory=8GB`, `processors=2`를 설정할 수 있다. 설정은 WSL2 전체에 영향을 준다. 기존 값을 보존하고 적용을 위한 WSL 재시작이 다른 서비스도 종료한다는 점을 고려한다.

8GB·프로세서 2개로 제한해도 노트북 CPU·디스크·가상화·Wi-Fi·TCP 포트 전달은 AWS와 다르다. 결과는 이 로컬 구성의 측정값으로 해석한다. 무부하 3~5분 → 낮은 부하 → 목표 부하 → 회복 3~5분을 같은 조건으로 반복하고, 날짜·공개 건수·Redis·UI 조회 모드·스케줄러·WSL 할당량·Nginx 경유 여부를 기록한다. 두 PC의 시각을 맞춰 UTC CSV와 서버 JSONL을 비교한다.

## 검증 범위

2026-10-10 검증: 전체 pytest 469개 통과, Ruff 통과, 신규 Bash 문법 검사·모니터 JSONL·CLI 옵션 확인 통과.

요청 CSV와 시간 구간 집계, 최신 공개 카테고리 ID, 느린 응답에서 전송 종료, PID 재사용, 다른 프로젝트 제외, Compose 서비스에서 실제 컨테이너 발견, 공백 경로의 tmux 명령 생성을 테스트했다. tmux 실제 화면, 실제 Docker, 사용자 EC2의 성능 측정은 이 환경에서 실행하지 않았다. Playwright의 문법·CLI는 확인했지만 Chromium 다운로드가 실패해 실제 브라우저 클릭은 미검증이다. 이를 실제 서버의 수용 성능으로 해석하지 않는다.

첫 UI 실행은 `--headed --users 1 --visits 1 --profile growth`로 화면과 로그를 함께 확인한다. 날짜와 공개 이슈가 없으면 실제 게시된 날짜로 바꾼다.

공식 문서:

- Streamlit fragment: https://docs.streamlit.io/develop/api-reference/execution-flow/st.fragment
- Streamlit 세션: https://docs.streamlit.io/develop/concepts/architecture/architecture
- Docker Compose ps: https://docs.docker.com/reference/cli/docker/compose/ps/
- Playwright locators: https://playwright.dev/python/docs/locators
- tmux: https://github.com/tmux/tmux/wiki/Getting-Started
- WSL 네트워크·NAT 포트 전달: https://learn.microsoft.com/en-us/windows/wsl/networking
- WSL systemd: https://learn.microsoft.com/en-us/windows/wsl/systemd
- WSL 메모리·CPU 설정: https://learn.microsoft.com/en-us/windows/wsl/wsl-config
- Docker Engine Ubuntu 설치: https://docs.docker.com/engine/install/ubuntu/
- Docker Desktop의 WSL 통합과 별도 Engine 구분: https://docs.docker.com/desktop/features/wsl/

0.16.53 검증 추가 (2026-10-13): 전체 pytest **473개 통과**, Ruff 통과.  Windows 프로세스 필터링·PID 재사용·권한 거부·가상화 프로세스 구분·로그 생성/추가/잘림/교체·컨테이너 단독 기록에 대한 단위 검사를 추가했다. Windows 실기·PowerShell 창 생성·Docker Desktop·LAN 부하는 이 Linux 환경에서 미검증이다.

2026-10-13 문서 수정: Windows 기본 경로를 Nginx 80번 접속으로 변경하고 내부 8000·8501은 비교 실험으로 구분했다. 문서·명령·압축 내용의 일관성을 확인했으며, 프로그램 코드는 0.16.53 그대로다. 이 문서 수정 때문에 전체 테스트를 재실행하지 않았다. 실제 Nginx·Windows·LAN 부하는 여전히 미검증이다.

2026-10-15 문서 수정: 32GB 서버를 WSL2 Ubuntu + 같은 Ubuntu의 Docker Engine으로 정리하고 16GB Windows 생성기는 유지했다. Ubuntu Bash / 서버 Windows 관리자 PowerShell / 생성기 PowerShell의 실행 위치, 기존 DB·Engine 구분, NAT 포트 전달과 정리, WSL/Windows 이중 관찰을 명시했다. 최신 압축본의 코드와 DB 복원 문서는 유지한다. 문서의 Bash 문법·링크·변경 파일 범위를 검사했으며 이번 문서 수정에 전체 pytest를 다시 실행하지 않았다. 실제 사용자 WSL·Docker·포트 전달·LAN 부하는 미검증이다.
