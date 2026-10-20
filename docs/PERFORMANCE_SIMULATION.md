# 두 노트북으로 진행하는 로컬 부하 테스트

**현재 입구:** [통신부터 탐색 ABBA까지 종합 기록](PERFORMANCE_END_TO_END_20261017.md), [0.16.62 적용](OPTIMIZATION_APPLY_0_16_62.md). 시나리오·도구 검증과 네 가지 조회/탐색 개선을 완료했습니다. 아래의 후속 단계·측정 전 안내는 당시 절차의 보존 기록이며 반복 실행 지시가 아닙니다.



**추가 최적화 완료:** [0.16.55 조회 경로 A/B](API_DB_READ_PATH_AB_RESULTS_20261017.md)와 [0.16.56 초기화 A/B/B/A](LOCAL_READER_INIT_ABBA_RESULTS_20261017.md)를 완료했다. 최신 [0.16.57 운영 적용](OPTIMIZATION_APPLY_0_16_57.md)은 코드와 기존 .env를 갱신한다. 후속 단계는 [0.16.58 화면 지연 계측](PERFORMANCE_SCREEN_TIMING.md)이다. 아래 본문은 기존 비즈니스 시나리오·홈 캐시 실험의 재현 절차이며 완료한 시험을 전부 다시 실행하라는 뜻은 아니다.

**진행 상태:** 통신·API·early/growth/burst·3B, Locust/nGrinder 검증, 0.16.54 홈 캐시 최적화·OFF/ON·추가 지연 진단까지 완료했다. [설치부터 결과까지 통합 케이스 스터디](PERFORMANCE_CASE_STUDY_20261016.md)를 먼저 읽고, 실행 명령은 이 문서와 [도구별 안내](PERFORMANCE_LOAD_TOOLS.md), 실제 수치는 [실측 결과](PERFORMANCE_RESULTS_20261016.md)를 사용한다. 초기 [중간 정리](PERFORMANCE_CHECKPOINT_20261016.md)는 당시의 이력이다.

2026-10-17 갱신 / 현재 패키지 0.16.62 / 조회 경로 실측 서버 0.16.55, 이전 홈 캐시 실측 서버 0.16.54. 초기 0.16.52 서버·0.16.53 도구 단계와 이후 최적화를 구분한다. **32GB 노트북의 WSL2 Ubuntu는 서버, 16GB Windows 노트북은 부하 생성기**다. 처음 재현할 때는 아래 순서를 따른다. 설치·복원·네트워크 세부 설정과 지표 정의는 [상세 참고](PERFORMANCE_SIMULATION_REFERENCE.md)에 보존했다.

**처음 준비할 때 순서: 서버 앱 준비 확인 → 두 노트북 연결 확인 → 1명 조회 → 목표 부하 → 결과 비교.** 이미 연결·1단계를 통과했다면 다음 시나리오로 진행한다. 모니터를 실행하는 것은 앱이나 시뮬레이션을 시작하는 것과 다르다.

## 1. 아키텍처와 양쪽 역할

```mermaid
flowchart TD
    subgraph client["16GB 노트북 · Windows"]
        load["API 벤치마크 · Playwright"]
    end
    subgraph server["32GB 노트북 · Windows"]
        forward["Windows LAN :80 · 포트 전달"]
        subgraph ubuntu["WSL2 Ubuntu"]
            nginx["Nginx :80"]
            api["FastAPI :8000"]
            ui["Streamlit :8501"]
            data["PostgreSQL · Redis"]
        end
    end
    load -->|"LAN :80"| forward
    forward -->|"WSL :80"| nginx
    nginx -->|"/api/*"| api
    nginx -->|"/ · WebSocket"| ui
    api --> data
    ui -. "API 조회 모드" .-> api
    ui -. "DB 직접 조회 모드" .-> data
```

UI의 두 점선은 설정에 따른 대안이다. 현재 `PROGCONS_UI_FORCE_API`·`PROGCONS_API_URL`을 기록하고 실험 중 임의로 바꾸지 않는다. 서버의 API/UI는 WSL Python 프로세스이고, Nginx·PostgreSQL·Redis는 같은 Ubuntu의 Docker Engine에서 실행하는 구성을 기준으로 한다.

| 작업 위치 | 할 일 | 하지 않아도 되는 일 |
| --- | --- | --- |
| **32GB / WSL Ubuntu Bash** | DB·Redis 확인, API·UI·Nginx 준비, 서버 모니터링 | 부하 생성기 실행, 읽기 테스트를 위한 새 LLM 분석 |
| **32GB / Windows 관리자 PowerShell** | WSL의 80번 포트를 LAN으로 전달, 생성기 IP에 방화벽 허용 | Windows Python으로 서버 앱을 중복 실행 |
| **16GB / Windows 일반 PowerShell** | 서버에 요청 전송, 결과 CSV·JSON 저장 | Docker·DB·Redis·WSL 실행, 서버 비밀키 복사 |

기본 외부 주소는 UI `http://서버LAN_IP/`, API `http://서버LAN_IP/api`다. 8000·8501 직접 접속은 추후 비교용이다. 처음부터 두 경로를 모두 설정하지 않는다.

## 2. 지금 받은 모니터 화면의 의미

제공된 화면은 2026-10-15 16:12 UTC, 한국 시간 10월 16일 01:12 무렵의 스냅샷이다.

| 화면·메시지 | 확인되는 사실 | 해석·다음 행동 |
| --- | --- | --- |
| `No Python process in this project directory.` | 모니터가 조건에 맞는 앱 Python 프로세스를 찾지 못함 | API/UI 미실행·시작 실패, 다른 폴더나 Windows에서 실행, 접근 권한 등 확인. 앱이 꺼졌다고 아직 확정하지 않음 |
| `tail: cannot open ... agents/...` | 해당 경로에 로그 파일이 없음 | 분야별 Agent를 실행하지 않았다면 없을 수 있음. API/UI 상태와 별도로 판단 |
| `cannot watch parent directory` | 예상 로그 폴더도 없는 항목이 있음 | Manager/Agent 실행 여부와 `MANAGER_AGENT_LOG_DIR` 확인 |
| `inotify ... reverting to polling` | tail이 주기적 확인 방식으로 전환함 | 이 메시지만으로 서버 중단·DB 장애라고 판단하지 않음 |
| PostgreSQL·Redis CPU/RAM 출력 | Docker 통계 조회가 성공하고 두 컨테이너가 실행 중임 | DB 연결·앱 조회가 정상이라는 뜻까지는 아님 |
| 가용 RAM 14598.81MiB / 총 15914.79MiB | 이 WSL 환경에 가용 RAM 약 14.3GiB, 총 약 15.5GiB | 이 시점 메모리 부족 증거 없음. 물리 32GB 전체가 아닌 WSL 관측값 |
| Swap free/total 4096/4096MiB | 이 시점 Swap 사용량 0 | 메모리 압박 징후로 보기 어려움 |
| 오른쪽 아래 안내·셸 | 메모·수동 명령용 창 | 그 창의 Ctrl+C는 다른 창의 모니터나 서버 앱을 자동 종료하지 않음 |

모니터는 모든 Manager·분야 로그를 `tail -F`로 따라가므로 아직 생성되지 않은 로그도 경고한다. **표시가 불필요하게 시끄러운 도구 측 한계도 있다.** 경고를 없애려고 빈 로그를 만들거나 수집·분석을 새로 실행할 필요는 없다.

이 모니터는 현재 프로젝트 경로 아래의 작업 디렉터리에서 실행된 Python 프로세스만 찾고 모니터 자체는 제외한다. 따라서 API가 실제로 응답하는지와 프로세스가 어디서 실행 중인지 따로 확인해야 한다. 현재 화면은 Nginx를 자동 집계하지 않으므로 Nginx 실행 여부는 알 수 없다. Redis hit/miss·I/O는 전체 누적값이며 이 스냅샷만으로 이번 테스트의 캐시 적중률·트래픽·처리량을 계산하지 않는다.

## 3. 서버 측 A — 먼저 앱이 살아 있는지 확인

**32GB의 WSL Ubuntu Bash**에서 실행한다. 현재 복원한 DB는 유지한다.

```bash
cd /home/ckstn/progcons-news-poc
source venv/bin/activate
python -m progcons.cli background status all
curl --max-time 5 -fsS http://127.0.0.1:8000/ready
curl --max-time 5 -fsS http://127.0.0.1:8501/_stcore/health
curl --max-time 5 -fsS http://127.0.0.1/api/ready
```

| 결과 | 다음 단계 |
| --- | --- |
| API·UI가 응답하고 마지막 Nginx 경유도 성공 | 4절로 진행. 모니터에 Python이 없으면 실행 위치 확인 |
| 8000/8501이 연결 거부·오류 | 해당 앱 상태·로그·DB 연결을 먼저 확인. 부하를 아직 만들지 않음 |
| 8000/8501은 정상, 80 경유만 실패 | Nginx 상태·upstream·컨테이너→WSL 호스트 연결 확인 |

실행 중인데 모니터에 보이지 않을 때:

```bash
pwd -P
pgrep -af 'progcons.api:app|streamlit_app.py|progcons.cli'
```

출력에 앱 PID가 있다면 다음 예시의 PID를 실제 값으로 바꾼다.

```bash
app_pid=12345
readlink -f "/proc/$app_pid/cwd"
```

작업 디렉터리가 `/home/ckstn/progcons-news-poc` 또는 그 아래인지 확인한다. 다른 복사본에서 실행했다면 실제 앱 프로젝트의 모니터를 사용한다. Windows에서 실행 중인 앱은 이 WSL 모니터의 탐색 대상이 아니다. 아무것도 안 보이고 HTTP도 실패한다면 앱이 실행되지 않았거나 시작 직후 종료됐을 가능성이 있다.

**실행 중인 앱이 없음을 확인한 경우에만**, DB 준비·복원이 끝난 상태에서 해당 start 명령을 사용한다. 이미 같은 포트를 쓰는 앱을 중복 시작하지 않는다. Nginx 관련 `.env` 확인과 상세 진단은 [상세 6.3절](PERFORMANCE_SIMULATION_REFERENCE.md#63-wsl-안에서-apiui--nginx-순서로-준비)을 따른다.

```bash
python -m progcons.cli background start api --host 0.0.0.0 --root-path /api
python -m progcons.cli background start ui --server.address=0.0.0.0 --server.headless=true
docker compose -f compose.yaml up -d nginx
```

API/UI 로그에서 준비 완료를 확인한 뒤 위 curl 확인을 다시 한다. 오류가 나면 `background logs api`, `background logs ui`, `docker compose -f compose.yaml logs --tail 50 nginx`에서 해당 계층을 확인한다. 이 과정에 DB 초기화·재복원·새 스케줄러 시작은 필요 없다.

## 4. 서버 측 B — LAN 연결과 모니터 준비

### LAN 연결은 한 번 설정하고 도달 여부로 확인

**32GB Windows 관리자 PowerShell**에서 WSL IP·80번 포트 전달·방화벽을 확인한다. 이미 설정했다면 다시 추가하지 않는다. NAT에서 필요한 정확한 명령과 IP 갱신·정리는 [상세 6.5절](PERFORMANCE_SIMULATION_REFERENCE.md#65-windows-10--wsl2-nat의-80번-포트를-lan으로-연결)에 있다. Windows 방화벽 허용만으로 WSL 포트 전달이 완성되지 않는다.

다음은 **16GB Windows 일반 PowerShell**에서 확인한다. 주소는 실제 서버 Windows의 LAN IPv4로 바꾼다.

```powershell
Test-NetConnection 192.168.0.78 -Port 80
Invoke-RestMethod http://192.168.0.78/api/ready
```

16GB 브라우저로 `http://192.168.0.78/`도 열어 실제 게시물·날짜를 확인한다. 서버 WSL 안에서 정상이지만 여기서 실패하면 Windows LAN IP·portproxy의 WSL 목적지 IP·방화벽·공유기 격리를 확인한다. 이 단계가 성공하기 전에는 부하 테스트로 넘어가지 않는다.

### 서버에서 관측할 것은 우선 세 가지

**32GB WSL Bash**에서 프로젝트 루트·venv를 사용한다.

```bash
bash deploy/scripts/monitor.sh
```

처음에는 앱 PID/CPU/RSS, WSL 가용 RAM/Swap, DB·Redis 변화를 본다. 없는 Agent 로그 경고는 2절처럼 구분한다. 필요하면 경고가 없는 별도 요약 화면으로 측정한다. 기존 모니터와 중복으로 장시간 실행할 필요는 없다.

```bash
python scripts/monitor_resources.py --view all --interval 5 --duration 300 --output logs/performance/baseline.jsonl
```

이 300초 명령은 무부하 기준값 기록 예시다. 실제 부하·회복 구간도 관찰하려면 tmux 모니터를 계속 유지한다. 자동 기록은 `logs/performance/<UTC시각>/host.jsonl`, `infrastructure.jsonl`이다. Windows 작업 관리자는 WSL 바깥의 자원 경쟁을 확인할 때 함께 본다. Nginx 별도 통계·로그는 [상세 6.4절](PERFORMANCE_SIMULATION_REFERENCE.md#64-wsl에서-ubuntu용-모니터-시작)을 참고한다.

## 5. 생성기 측 — 16GB Windows에서 요청 전송

프로젝트를 풀어 둔 **16GB Windows 일반 PowerShell**에서 실행한다. Python 3.11 이상이 필요하다. 새 venv 생성은 처음 한 번만 한다.

```powershell
py -3 -m venv venv
.\venv\Scripts\Activate.ps1
python -m pip install -e ".[api,browser]"
```

### 첫 실험: 정상 조회 1명

서버 IP·실제 게시물이 있는 날짜로 바꾼다. 첫 홈 사전 조회가 캐시를 채울 수 있으므로 차가운 캐시 실험으로 해석하지 않는다.

```powershell
python -m progcons.cli bench-read-api --base-url http://192.168.0.78/api --briefing-date 2026-10-10 --users 1 --rate 1 --duration 180 --samples-csv reports/performance/baseline-requests.csv --output-json reports/performance/baseline-summary.json
```

공개 이슈가 발견되고 오류 없이 끝나는지 먼저 확인한다. `published_topics=0`이면 빈 홈만 측정한 것이므로 데이터·날짜부터 확인한다.

### 두 번째 실험: 20명·초당 10요청 목표

```powershell
python -m progcons.cli bench-read-api --base-url http://192.168.0.78/api --briefing-date 2026-10-10 --users 20 --rate 10 --duration 180 --samples-csv reports/performance/load-requests.csv --output-json reports/performance/load-summary.json
```

이는 목표 요청 조건이며 실제 동시 HTTP 요청 수·TPS는 결과에서 확인한다. WebSocket 세션 20개를 뜻하지 않는다. 실험을 반복하면 출력 파일명을 바꾼다.

### UI 클릭은 API 측정 이후

```powershell
python -m playwright install chromium
python scripts/bench_streamlit_ui.py --base-url http://192.168.0.78/ --briefing-date 2026-10-10 --profile early --headed --users 1 --visits 1 --output-dir reports/performance/ui-smoke
```

우선 실제 클릭을 눈으로 확인한다. Windows 10 생성기에서는 현재 Playwright의 공식 OS 지원 범위를 확인해야 하며 최신 Chromium 실행을 보장하지 않는다. API부터 진행할 수 있다. 정상 확인 후에는 [2·3단계 안내](PERFORMANCE_LIFECYCLE_SCENARIOS.md)의 새 `--scenario`를 사용한다. 상세 참고의 `--profile growth|burst`는 기존 고정 간격 실행 방식이다. 새 API 읽기 압력 도구도 추가했으며 커뮤니티 쓰기 시뮬레이터는 포함하지 않았다.

## 6. 결과를 양쪽에서 맞춰 보기

| 16GB 생성기 결과 | 같은 시각의 32GB 서버 관측 | 확인할 문제 |
| --- | --- | --- |
| p95/p99 증가·오류 발생 | API/UI CPU·RSS·가용 RAM·Swap·DB/Redis | 서버 자원 경쟁과 어느 시점에 겹치는지 |
| 목표 TPS 미달 | 서버 여유 여부와 생성기 CPU·RAM | 서버 지연인지 생성기 포화인지 구분 |
| 부하 종료 뒤 오류 지속 | 앱 로그·프로세스 생존·자원 회복 | 회복되지 않은 실패 확인 |
| API는 빠르나 화면 클릭은 느림 | Streamlit 프로세스·UI 로그·브라우저 자원 | API 결과를 UI 전체 성능으로 일반화하지 않음 |

기준 순서는 **무부하 3~5분 → 1명 → 목표 부하 → 회복 3~5분**이다. 같은 날짜·게시물 수·캐시·UI 조회 모드·수집/분석 활동을 기록하고 UTC 시각으로 CSV와 서버 JSONL을 맞춘다. 한 번의 CPU/RAM 화면으로 수용량이나 누수를 확정하지 않는다.

## 7. 세부 설정은 필요할 때만 열기

- 첫 설치·DB 복원이 필요한 경우: [Ubuntu·WSL 준비](UBUNTU_SETUP.md), [백업·복원](LOCAL_POSTGRES_BACKUP.md).
- Engine·WSL 메모리 한도·Windows NAT 설정·정리: [상세 6절](PERFORMANCE_SIMULATION_REFERENCE.md#6-wsl2-ubuntu-서버와-windows-부하-생성기로-반복-테스트).
- 8000·8501 직접 비교: [상세 6.8절](PERFORMANCE_SIMULATION_REFERENCE.md#68-80008501-직접-접속은-선택-비교-실험). 첫 테스트에는 불필요하다.
- 요청 CSV·p95/p99·캐시 지표 해석: [상세 3~4절](PERFORMANCE_SIMULATION_REFERENCE.md#3-api-읽기-기준값-측정-ec2-ssh-터널-예시). 해당 절의 SSH 주소는 EC2용이며 로컬에서는 이 문서의 LAN URL을 쓴다.

이번 추가는 생성기 시나리오 코드와 실행 문서다. 서버 애플리케이션·DB·모니터 코드는 유지했다. 기존 검증 이력은 상세 참고에 남겼고 신규 검증 범위는 2·3단계 안내에 기록했다. 표의 서버 주소 `.20`은 일반 예시이며 현재 실험에서 확인한 서버 주소는 **192.168.0.78**이다.
