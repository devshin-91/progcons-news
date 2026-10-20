> **완료된 절차의 기록:** 기능 점검과 탐색 ABBA까지 완료했습니다. 현재 상태는 [종합 기록](PERFORMANCE_END_TO_END_20261017.md), 지금 적용은 [0.16.62 안내](OPTIMIZATION_APPLY_0_16_62.md)를 따릅니다. 아래 “미측정·다음 작업·기본 OFF”는 해당 시점의 설명입니다.

# 두 노트북 성능 실험 케이스 스터디 — 설치부터 홈 캐시 최적화까지

정리일: 2026-10-16. 후속 [0.16.55 조회 경로 A/B 실측](API_DB_READ_PATH_AB_RESULTS_20261017.md)은 완료했고, [0.16.56 초기화 A/B/B/A](LOCAL_READER_INIT_ABBA_RESULTS_20261017.md)도 완료했다. 최신 [0.16.57 적용 안내](OPTIMIZATION_APPLY_0_16_57.md)는 코드·.env를 검증된 ON 설정으로 갱신한다. 아래는 앞서 완료한 0.16.54까지의 케이스 스터디다. 이 문서는 실제 진행한 순서, 실패와 수정, 측정 결과, 아직 확인하지 못한 범위를 연결한다. **소규모 비즈니스 행동 시나리오와 1차 홈 캐시 최적화·추가 지연 진단은 완료했다.** 아래 명령은 재현용 기록이며, 완료한 시험을 지금 전부 다시 실행하라는 뜻은 아니다.

이 케이스 스터디에서 확인한 최종 서버는 **0.16.54**, Locust 어댑터는 `2026-10-16.3`, 공통 계획은 `2026-10-16.2`, 배포 nGrinder 어댑터는 `2026-10-16.4`다. 초기 서버 0.16.52/배포본 0.16.53과 구분한다. 웹에 먼저 적용한 nGrinder 수정본에는 최신 어댑터 메타 필드가 없을 수 있으므로, 과거 로그를 파일명이나 버전 한 항목만으로 판정하지 않는다.

## 1. 문서 읽는 순서와 증거

| 목적 | 문서 |
| --- | --- |
| 전체 과정과 결론 | **이 문서** |
| 양쪽 역할·서비스 확인·기본 실행 | [PERFORMANCE_SIMULATION.md](PERFORMANCE_SIMULATION.md) |
| Ubuntu 준비·복원·WSL NAT·방화벽 상세 | [UBUNTU_SETUP.md](UBUNTU_SETUP.md), [PERFORMANCE_SIMULATION_REFERENCE.md](PERFORMANCE_SIMULATION_REFERENCE.md) |
| Playwright 1·2·3단계 실행 | [PERFORMANCE_LIFECYCLE_SCENARIOS.md](PERFORMANCE_LIFECYCLE_SCENARIOS.md) |
| Locust·nGrinder 설치·UI 설정·계획 업로드·파일 수집 | [PERFORMANCE_LOAD_TOOLS.md](PERFORMANCE_LOAD_TOOLS.md) |
| 실행별 원본 대조·백분위·CPU/RSS/Redis·SHA-256 | [PERFORMANCE_RESULTS_20261016.md](PERFORMANCE_RESULTS_20261016.md) |
| 최적화 적용·회귀 검증·OFF/ON·되돌리기 | [PERFORMANCE_HOME_CACHE_OPTIMIZATION.md](PERFORMANCE_HOME_CACHE_OPTIMIZATION.md) |
| Nginx 시간 로그 설치·수집·제거 | [PERFORMANCE_LATENCY_DIAGNOSTICS.md](PERFORMANCE_LATENCY_DIAGNOSTICS.md) |

실측의 근거는 제공된 명령 출력, 생성기 요청 CSV/JSON, nGrinder process log, 서버 JSONL, 추가 Nginx JSONL이다. 실행별 증거와 해석은 실측 결과 문서에 보관하고, 이 문서에서는 전체 흐름을 연결한다.

## 2. 실험 목표와 환경

실제 사용자가 없는 뉴스 PoC에서 초기 방문 → 성장기의 여러 읽기 행동 → 특정 이슈 집중·반복 새로고침 → 다양한 홈 조회 조건으로 인한 캐시 압력을 작은 규모로 재현했다. 이후 동일한 API 계획을 Locust와 nGrinder로 실행해 계측을 검증하고, 병목 가설을 세워 캐시 구현 하나를 바꿨다. 수백 명의 동시 접속이나 상용 서비스의 최대 수용량을 입증한 시험은 아니다.

| 항목 | 실제 구성·관측값 |
| --- | --- |
| 서버 | 물리 32GB Windows 노트북 → WSL2 Ubuntu |
| WSL 자원 | 논리 CPU 12개, 관측 RAM 총 15,914.79MiB, Swap 4,096MiB |
| 생성기 | 별도 16GB Windows 노트북, Python 3.11.2 venv |
| LAN 주소 | 서버 Wi-Fi `192.168.0.78`, 생성기 `192.168.0.52` |
| WSL 주소 | Ubuntu eth0 `172.18.1.139`; Windows WSL 가상 어댑터 `172.18.0.1`과 다름 |
| 진입점 | Windows LAN 80 → WSL Docker Nginx 80 |
| 앱 | WSL Python FastAPI 8000 / Streamlit 8501 |
| 데이터 | PostgreSQL 컨테이너 / Redis `134217728` bytes, `allkeys-lru` |
| 조회 데이터 | `briefing_date=2026-10-10`, 초기 공개 이슈 후보 139개 |
| nGrinder | Controller 3.5.9-p1 + 같은 배포본 Agent, Temurin JDK 11.0.32.1+1 |
| Locust | 2.43.4 고정, 단일 프로세스 |

WSL Ubuntu는 Linux 앱 실행을 로컬에서 반복하기에 유용했다. Windows 포트 전달·가상화·Wi-Fi·WSL 자원 제한이 포함되므로 결과를 AWS EC2 Ubuntu 인스턴스 성능으로 환산하지 않는다. 물리 32GB 전체를 앱이 사용한 것으로 기록하지도 않는다.

```mermaid
flowchart TD
    subgraph gen["16GB Windows · 생성기"]
        tools["Playwright / Locust / nGrinder Agent"]
        control["nGrinder Controller · localhost:8080"]
        control -. "관리" .-> tools
    end
    subgraph host["32GB Windows · 서버"]
        lan["192.168.0.78:80 · portproxy"]
        subgraph linux["WSL2 Ubuntu · 172.18.1.139"]
            nginx["Docker Nginx :80"]
            api["FastAPI :8000"]
            ui["Streamlit :8501"]
            store["PostgreSQL / Redis"]
        end
    end
    tools --> lan
    lan --> nginx
    nginx -->|"/api/*"| api
    nginx -->|"/ · WebSocket"| ui
    api --> store
    ui -. "설정에 따라 API" .-> api
    ui -. "설정에 따라 직접 조회" .-> store
```

Nginx는 시험 중 켜 둔다. API와 UI가 외부에서 같은 80번 포트를 사용해도 Nginx가 URL로 내부 8000/8501을 구분한다. 실제 설정의 `/api/` upstream은 `host.docker.internal:8000/`, `/`는 `host.docker.internal:8501`이었다. UI의 두 조회 경로는 대안이며 실제 실행 모드는 제공된 CPU 수치만으로 확인하지 못했다.

## 3. 양쪽 역할과 연결 해결

| 위치 | 담당 작업 |
| --- | --- |
| 32GB WSL Bash | DB·Redis·API·UI·Nginx 실행 확인, CPU/RSS/컨테이너·Redis 기록, 서버 코드 적용 |
| 32GB 관리자 PowerShell | LAN IP·WSL IP 확인, 필요한 portproxy·Windows 방화벽 설정 |
| 16GB PowerShell | API/브라우저 부하, Locust, nGrinder Controller·Agent, 결과 파일 보관 |

### 3.1. 먼저 서버 내부 확인

```bash
cd /home/ckstn/progcons-news-poc
source venv/bin/activate
python -m progcons.cli background status all
curl --max-time 5 -fsS -w '\n' http://127.0.0.1:8000/ready
curl --max-time 5 -fsS -w '\n' http://127.0.0.1:8501/_stcore/health
curl --max-time 5 -fsS -w '\n' http://127.0.0.1/api/ready
docker compose ps nginx
```

당시 API/UI는 각각 PID 4288/4432로 실행 중이었고 직접 포트와 Nginx 경유 health가 성공했다. 초기 모니터의 `No Python process`와 없는 Agent 로그는 이 후속 상태와 구분했다. 모니터를 켜는 작업이 서비스를 시작하는 작업을 대신하지 않는다. 사용하지 않는 수집 Agent 로그를 만들기 위해 새 분석을 돌릴 필요도 없었다.

### 3.2. Windows localhost 성공, LAN 실패

Windows에서 `127.0.0.1/api/ready`는 성공했지만 `192.168.0.78:80`은 실패했다. `portproxy show all`에는 SSH 22 → WSL 22만 있었다. WSL 내부 서비스 상태와 Windows LAN 진입 경로를 나눠 확인한 이유다.

32GB 관리자 PowerShell의 확인 명령:

```powershell
ipconfig
wsl -d Ubuntu ip -4 addr show eth0
netsh interface portproxy show all
Get-NetConnectionProfile
```

현재 연결은 해결된 상태다. 최초 설정 또는 주소 갱신이 필요할 때만 [상세 참고 6.5절](PERFORMANCE_SIMULATION_REFERENCE.md#65-windows-10--wsl2-nat의-80번-포트를-lan으로-연결)의 portproxy와 생성기 IP 제한 방화벽 절차를 사용한다. 기존 SSH 전달을 초기화하지 않는다. Wi-Fi DHCP·WSL 재시작으로 주소가 바뀌면 고정 예시를 그대로 쓰지 않고 실제 주소를 다시 확인한다.

16GB에서 아래 두 결과가 **TCP True + ready**가 된 뒤 부하를 시작했다.

```powershell
Test-NetConnection 192.168.0.78 -Port 80
Invoke-RestMethod http://192.168.0.78/api/ready
```

첫 출력의 `SourceAddress=192.168.0.78`은 서버 자신의 검사였고, 별도 16GB 검사는 `.52`였다. 한 번은 부하 명령을 서버 WSL에서 실행해 ConnectTimeout이 났다. 이후 16GB PowerShell에서 같은 외부 진입점으로 실행했다.

## 4. 생성기 설치와 실행 준비

16GB 프로젝트 경로는 `C:\Users\ckstn\Music\progcons-news-poc-2\progcons-news-poc`다. 최초 준비의 명령은 아래와 같다. 이미 있는 venv는 재생성하지 않는다.

```powershell
Set-Location C:\Users\ckstn\Music\progcons-news-poc-2\progcons-news-poc
py -3 -m venv venv
.\venv\Scripts\Activate.ps1
python -m pip install -e ".[api,browser]"
python -m playwright install chromium
python -m pip install -r requirements-loadtest.txt
python -m locust --version
```

Playwright/Chromium은 브라우저 시험용이고 Locust만 실행할 때는 Chromium이 필요 없다. 32GB 서버에 이 생성기 도구를 설치하거나 부하기를 켜 둬야 서버 pytest가 통과하는 구조는 아니다. 서버의 `ModuleNotFoundError: playwright` 6건은 선택 패키지를 필수 import하던 테스트 문제였고 선택 환경에서 skip하도록 수정했다. 앱 서비스 실패와 구분한다.

Locust `--version` 종료 때 `greenlet is being finalized`가 출력된 사례가 있었다. 설치 성공만으로 실제 시험 성공을 판정하지 않고, 이후 계획 완료·요청 CSV·오류 수로 확인했다. 최초 Locust 어댑터의 0ms 표본과 약 15~16ms 양자화도 발견해 `perf_counter()` 계측으로 보정했다. 원본 run1은 보관했고 결과를 임의 보정하지 않았다.

### 4.1. nGrinder 설치·관리 화면

Controller와 Agent 모두 **16GB**에서 실행했다. 32GB에서 처음 확인한 Java 8은 생성기 준비 상태가 아니었고, 16GB에는 처음에 Java가 없었다. 최종 경로는 아래와 같다.

| 파일·화면 | 경로 |
| --- | --- |
| JDK | `C:\ngrinder\jdk11\bin\java.exe` |
| Controller WAR | `C:\ngrinder\ngrinder-controller-3.5.9-p1.war` |
| Agent 시작 | `C:\ngrinder\ngrinder-agent\run_agent.bat` |
| Controller UI | `http://127.0.0.1:8080/` |
| 기본 Controller state | `C:\ngrinder\state` |

```powershell
& 'C:\ngrinder\jdk11\bin\java.exe' -version
.\deploy\scripts\start_ngrinder_controller.ps1 -JavaExe 'C:\ngrinder\jdk11\bin\java.exe' -WarPath 'C:\ngrinder\ngrinder-controller-3.5.9-p1.war'
```

JDK·WAR 입수, 최초 로그인, 서명되지 않은 ps1 차단 해결, Agent tar 해제, 별도 PowerShell의 JAVA_HOME 지정·run_agent, Agent Ready 확인은 [도구 안내 6절](PERFORMANCE_LOAD_TOOLS.md#6-16gb-ngrinder-준비)에 명령까지 모았다. 이 대화에서 차단 메시지는 확인했지만 당시 사용한 정확한 실행 정책 해제 명령은 제공되지 않았으므로 안내 명령을 실제 실행 이력으로 단정하지 않는다.

## 5. 관측 공백을 발견하고 재시험 범위를 결정

초기 `logs/performance/20261015T140911Z/host.jsonl`은 UTC 14:09:11~16:19:07, infrastructure는 ~16:18:59까지만 기록됐다. 첫 API 시험은 17:02 이후라 시간대가 겹치지 않았다. 디렉터리가 있다고 시험 중 기록까지 있다고 가정할 수 없었다. `rg`가 없을 때는 아래로 파일을 찾았다.

```bash
find logs/performance -type f -name '*.jsonl'
```

초기 성공 결과를 폐기하거나 서버 자원을 추정하지 않았다. HTTP 기준값은 그 자체로 보관하고, 서버 대조가 필요한 UI 단계와 3B를 관측 상태에서 실행했다. 이후 새 파일에 **전 3분 → 부하 → 후 3분**을 기록하는 절차로 정했다. 실제 확보한 전후 구간은 실행별로 확인했다. 예를 들어 첫 Locust mixed의 부하 전 기록은 약 24.54초여서 3분 기준을 충족하지 못했고, 해당 idle 비교의 한계를 실측 문서에 남겼다.

```bash
python scripts/monitor_resources.py --view all --interval 5 --output logs/performance/시험이름-server.jsonl
```

모니터 창은 32GB에서 유지하고 부하 명령은 16GB에서 실행한다. 종료 후 Ctrl+C로 모니터를 끝낸다. CPU 100%는 논리 코어 하나이며 RSS는 프로세스 상주 메모리다. 실제 샘플 간격은 Docker 조회 비용 때문에 약 8.4~8.6초였다. Redis hit/miss/eviction은 누적 전역 카운터이므로 구간 경계 차이를 보고 다른 클라이언트·사전 조회가 포함될 수 있음을 명시했다.

서로 다른 PC의 UTC 동기화는 별도 입증하지 못했고 서버 UTC/단조 시계 간 드리프트도 있었다. CPU 몇 초 표본을 개별 느린 요청의 원인으로 단정하지 않는다. 초기 시험과 같은 시간의 기록이 없는 항목은 그 한계를 남겼다.

## 6. 1·2·3단계 비즈니스 행동 시나리오

실행 명령 전체는 [시나리오 안내](PERFORMANCE_LIFECYCLE_SCENARIOS.md)에 있다. 다음은 **서버 기록을 함께 확보한 후속 실행**이다. 최초 smoke/미관측 실행 수치와 섞지 않는다.

| 단계 | 행동·실행 규모 | 수행 결과 | 행동 지연 p50 / p95 / p99 |
| --- | --- | --- | --- |
| 1 early | 방문 10, context 상한 2, 도착 간격 15초·체류 45초 | 10방문·14행동, 최대 context 2 | 1,313 / 2,063 / 2,063ms |
| 2 growth | office/deep_reader/lurker/explorer, 12방문·180초 일정, 상한 5 | 12방문·18행동, 최대 context 3 | 1,344 / 1,875 / 1,875ms |
| 3A burst | hot topic 9877 집중·방문별 3회 새로고침, 10방문·120초, 상한 8 | 10방문·52행동, 최대 context 5 | 1,047 / 2,031 / 2,969ms |

세 관측 실행의 방문 실패·취소·capacity 생략·상세 생략은 모두 0이었다. UI CPU 평균/최대는 early 3.73/16.69%, growth 5.72/26.24%, burst 21.36/51.51%였다. 관측 후 UI CPU는 약 0.3%로 돌아왔고 RSS는 각 272.16/274.95/280.01MiB였다. 짧은 회복 관측만으로 장기 누수가 없다고 증명하지 않는다.

첫 burst는 상한 5에서 10방문 중 1건이 생성기 capacity로 생략됐다. 상한 8로 다시 실행해 10건을 모두 수행했고 최대 활성 context는 여전히 5였다. 생성기 도착 처리 상한 때문에 생략된 방문을 서버 HTTP 오류로 계산하지 않았다.

early legacy profile은 context가 차면 방문을 대기시킨다. growth/burst scenario는 도착 시 상한이 차면 생략한다. `users`는 브라우저 context 상한이고 live WebSocket 수나 실제 사용자 수가 아니다. 브라우저 행동 지연은 HTTP 응답 지연과 다르다. 사용자 간 상태 오염을 확인하는 assertion과 성장기의 실제 다른 아카이브 날짜 탐색은 이번 증거에 없다.

### 6.1. 3B는 UI 폭주와 별도인 API 캐시 압력

```powershell
python scripts/bench_read_scenario.py --base-url http://192.168.0.78/api --briefing-date 2026-10-10 --users 5 --rate 5 --duration 120 --seed 42 --output-dir reports/performance/stage3b-observed
```

준비 24초 1RPS → 압력 48초 5RPS → 회복 48초 1RPS로 총 **24+240+48=312건**이다. 따라서 최고 5RPS여도 전체 평균은 약 2.6RPS다. 실제 모든 312건을 완료했고 다양한 요청 변형은 193개였다. 키 다양성이 실제 cache miss 수와 같다는 뜻은 아니다. 부하 뒤 지연 회복까지 확인했지만 최초 HTTPX와 후속 Locust/nGrinder는 헤더와 pacing이 달라 직접적인 전후 최적화 비교에 쓰지 않았다.

## 7. Locust·nGrinder에서 같은 계획 실행

API 기준값은 1RPS 60건과 10RPS 1,800건에서 오류·생략 0이었다. 이후 도구별 기본 샘플을 비교하는 대신 실제 공개 ID·URL·비율·예정 시각을 담은 공통 계획을 한 번 만들고 재사용했다.

```powershell
python scripts/prepare_loadtest.py --base-url http://192.168.0.78/api --briefing-date 2026-10-10 --workload mixed --rate 10 --duration 180 --output reports/performance/plans/mixed-10rps.json
python scripts/prepare_loadtest.py --base-url http://192.168.0.78/api --briefing-date 2026-10-10 --workload cache-pressure --rate 5 --duration 120 --seed 42 --output reports/performance/plans/cache-pressure-5rps.json
```

이미 있는 계획을 다시 생성하지 않는다. 같은 출력 파일은 덮어쓰지 않으며 새 조건이면 새 파일을 쓴다. 계획 생성·Validate·엔진 사전 홈 조회는 캐시를 예열할 수 있다. 측정에서 제외해도 서버 상태에 영향이 없다는 뜻은 아니다.

| 조건 | mixed | cache-pressure |
| --- | --- | --- |
| 계획 요청 | 1,800, 홈/상세/의견 60/20/20 | 312, 3구간·193변형 |
| 도착률·일정 | 10RPS·180초 | 최고 5RPS·120초 |
| Locust users / spawn-rate | 20 / 20 | 5 / 5 |
| nGrinder Agent / Process / Threads | 1 / 1 / 20 | 1 / 1 / 5 |
| nGrinder Duration | 240초 | 180초 |
| 계획 ID 앞부분 | `02518f73bad794f9…` | `469bbccaf3b02be2…` |

완전한 plan_id·원본 SHA는 [실측 기록](PERFORMANCE_RESULTS_20261016.md)에 있다. 공통 헤더는 JSON Accept·identity encoding·동일 User-Agent이고 전체 본문을 수신한다. 예정 시각보다 250ms 넘게 늦은 슬롯은 생략으로 기록한다. 완료·오류·생략·미기록과 실제 도착 지연을 먼저 본 뒤 latency를 비교했다. native TPS는 초기 대기·종료 idle 포함 범위가 달라 공통 CSV의 백분위와 처리량을 주 기준으로 썼다.

### 7.1. Locust 실행 예시

32GB 모니터를 시작하고 전 3분을 확보한 뒤 16GB에서 실행한다. 아래 새 결과 폴더명은 예시다.

```powershell
New-Item -ItemType Directory -Force reports/performance/cache-pressure-reproduction | Out-Null
python -m locust -f scripts/locust_read_api.py --headless --host http://192.168.0.78 --users 5 --spawn-rate 5 --workload-plan reports/performance/plans/cache-pressure-5rps.json --result-dir reports/performance/cache-pressure-reproduction --csv reports/performance/cache-pressure-reproduction/native --csv-full-history --html reports/performance/cache-pressure-reproduction/native.html --stop-timeout 15
```

`--host`에는 `/api`를 붙이지 않는다. 계획의 경로에 이미 있다. 요청 계획이 끝나면 자동 종료하므로 별도 `--run-time`은 필요 없다. 각 실행은 새 출력 디렉터리에 보관한다.

### 7.2. nGrinder Script와 Performance Test를 구분

1. 로컬 `deploy/loadtest/ProgconsReadApi.groovy`를 웹 Script의 `performance/ProgconsReadApi.groovy`로 등록한다.
2. **웹의 같은 폴더 아래** `resources/workload.json`을 해당 공통 계획으로 교체한다. 로컬 파일 복사만으로 웹 저장소가 갱신되지는 않는다.
3. Save → Validate Script의 META에서 workload/plan_id/SHA와 HTTP 성공을 확인한다. Validate 한 번의 200은 전체 계획의 완료가 아니다.
4. **Performance Test 메뉴**에서 새 시험 또는 Clone을 만들고 Script·Target Host `.78`·Agent·Process·Threads·Duration을 위 표대로 확인한다.
5. Advanced의 **Connection reset on each test run을 해제**하고 Ramp-up/추가 sleep은 0으로 둔다. Clone의 이전 Script/Target/리소스가 남지 않았는지 확인한다.
6. 32GB 관측 전 3분을 확보한 뒤 Save and Start한다. 시작 버튼은 Script 검증 화면에서 찾지 않는다.
7. 끝나면 process log의 META 1개·EVENT 312개 또는 1,800개·END 1개와 집계 수를 확인하고 서버 회복 3분을 수집한다.

실제 중간 오류는 다음과 같았다.

| 증상 | 확인된 원인·수정 | 판정 |
| --- | --- | --- |
| `registerDataLogExpression() is not supported from worker threads` | 첫 HTTPRequest의 정적 플러그인 초기화가 BeforeThread에서 발생. BeforeProcess에서 클래스 초기화 | 수정 뒤 Validate HTTP 200, 이후 전체 계획 수행 |
| native Tests 0 / Errors 0 | worker 시작 실패로 측정 요청 자체가 0 | 성공으로 처리하지 않음 |
| pressure를 실행했는데 workload mixed·이전 plan_id | Controller의 실제 resources/workload.json이 이전 계획 | 웹 리소스를 교체. 잘못된 1,712건 부분 실행은 pressure 합격에서 제외 |
| 동일 파일인데 plan SHA 불일치 | 한 사례는 CRLF→LF 변환; 실제 바이트를 대조해 JSON/계획 동일 확인 | 일반적으로 SHA 불일치를 무시하지 않음. importer에는 Agent 수신 바이트와 맞는 계획 사용 |
| 서로 다른 시험명인데 같은 process 로그 | 내부 META 시각·EVENT가 이전 실행과 동일 | 파일명·다운로드 시각 대신 내부 기록으로 식별 |

CRLF 원본과 LF 웹 리소스의 SHA를 각각 기록했다. 이 사례에서만 바이트 차이를 검증했으며, 다른 SHA 불일치를 자동으로 같은 계획이라고 인정하지 않는다. Windows 다운로드 갱신 문제로 의심한 상황도 OS 결함이라고 확정하지 않았다.

## 8. 병목 가설과 0.16.54 변경

warm mixed 시험과 diverse pressure 시험을 분리하니, 다양한 `top_limit/category_limit` 조합에서 지연과 API/DB CPU가 함께 증가했다. 이전 구현은 한도 조합마다 날짜 전체 홈을 다시 구성하고 거의 같은 큰 응답을 캐시했다. 따라서 Redis 용량만 늘리기보다 같은 공개 홈을 여러 한도가 공유하도록 바꿨다.

**동일 날짜·generation·시간 경계의 최대 한도 스냅샷 하나 → 요청별 표시 개수 가공**으로 변경했다. TTL·무효화·게시 경계·Manager 편집·전체 목록·메타데이터와 Redis 장애 시 DB fallback은 보존했다. Redis 128MiB/allkeys-lru는 유지했고 FLUSH하지 않았다. 동시 최초 미스 잠금이나 약 1MB 응답 전송 문제를 해결한 것은 아니다.

`HOME_SHARED_SNAPSHOT_ENABLED=false`는 이전 방식, true는 공유 방식이다. 32GB 서버의 `feed_cache.py`, `config.py`, `__init__.py`, `pyproject.toml` 네 파일을 백업 후 적용했다. DB 스키마 변경은 없었다. 이 변경을 위해 16GB 부하기를 교체할 필요는 없었고, 현재 문서 보완도 양쪽 서비스 재배포를 요구하지 않는다.

### 8.1. 적용·정확성 확인 과정

디스크 버전은 0.16.54인데 import와 직접 API/ready·Nginx 경유 ready가 0.16.52로 남은 일이 있었다. 로드 경로는 프로젝트 src였고 공유 함수도 존재했다. 프로젝트 src의 `.pyc` 제거와 API/UI 재시작 뒤 두 ready 모두 0.16.54가 됐다. 이전 바이트코드를 보관하지 않아 세부 원인을 확정하지는 않는다. 그 전에 실행한 snapshot1은 참고값으로만 남겼다.

캐시 관련 18개 회귀 테스트가 통과했다. 2,000가지 한도 조합에서 공유 홈 생성 함수 한 번을 확인한 것은 SQL 한 문장만 실행된다는 뜻이 아니다. 전체 510개 테스트는 분할 실행으로 통과를 확인했고 외부 JVM 환경을 요구하는 선택 시험은 생략했다. 실제 서버에서는 `version 0.16.54 / shared_snapshot True`와 (5,100), (1,1), (20,100) 대표 세 한도의 정규화 후 전체 필드 일치가 확인됐다. 193개 모든 응답의 wire byte 동등성을 입증한 것은 아니다.

### 8.2. 같은 0.16.54 Locust OFF/ON 한 쌍

양쪽 모두 같은 312건을 HTTP 200으로 완료했고 오류·생략·미기록은 0이었다. 같은 계획·헤더·날짜·부하기를 사용했다. 사용자가 실행 전 ready 0.16.54를 확인했으나 실행별 flag/예열 출력 자체는 첨부되지 않아 파일 메타데이터만으로 설정을 독립 재구성할 수 있다는 주장은 하지 않는다.

| 지표 | OFF | ON |
| --- | ---: | ---: |
| 다양한 요청 192건 p50 | 328.64ms | 54.39ms |
| 같은 표본 p95 | **397.73ms** | **61.30ms** |
| 같은 표본 p99 | 414.75ms | 76.57ms |
| 압력 구간 API CPU 평균 | 34.473% | 6.606% |
| 압력 구간 DB CPU 평균 | 61.405% | 1.274% |
| 측정 경계 Redis miss 증가 | 193 | 0 |
| 측정 경계 Redis eviction 증가 | 68 | 0 |
| 최대 in-flight | 3 | 1 |

이번 한 쌍의 diverse p95는 약 **84.59% 감소**, OFF/ON 비는 약 6.49배다. 모든 트래픽에서 보장되는 개선율이나 통계적 신뢰구간은 아니다. recovery p99는 67.39→106.02ms로 모든 백분위가 좋아진 것은 아니었다.

초기 Redis 전체 메모리는 서로 달랐고 이전 키도 남았다. ON 준비 조회 주변에는 miss/eviction 각 1이 있으므로 측정 구간 0을 처음부터 생성 비용이 없었다는 뜻으로 읽지 않는다. ON 본문 합계는 OFF보다 742,880 bytes(약 0.248%) 컸다. 대표 응답 동등성은 별도로 확인했지만 이 차이의 세부 원인은 원문 응답이 없어 확정하지 않았다. CPU는 몇 개 샘플의 단순 평균이며 메모리 절감률을 계산하지 않았다.

## 9. nGrinder 재현과 느린 회복 요청의 추가 진단

nGrinder ON도 312건 모두 200이었고 다양한 요청 p95 **62.06ms**, 압력 API CPU 평균 6.386%, 측정 경계 miss/eviction 0/0으로 낮은 지연·DB 부담 감소 패턴을 재현했다. 다만 recovery 48건 중 요청 281/283/285의 지연이 약 615/508/520ms였다. 오류나 도착 지연 폭증은 아니었고 coarse CPU만으로 Wi-Fi·JVM·DB 중 원인을 지정하지 않았다.

Docker Nginx에 별도 JSON 시간 로그를 임시로 추가하고 같은 nGrinder 계획을 한 번 더 실행했다. 기존 main access log와 app 설정은 유지했다. 실제 Nginx는 `progcons-news-poc-nginx-1`, 설정 include는 `/etc/nginx/conf.d/*.conf`였다. [진단 문서](PERFORMANCE_LATENCY_DIAGNOSTICS.md)의 `nginx -t`·reload·ready 확인 뒤 기록했다.

잘못 올린 10:17 로그 두 개와 실제 diag1인 `DESKTOP-8IHO479--log (6).zip`의 **10:44 META**를 구분했다. 올바른 diag1에서 Nginx 314행은 수동 ready 1 + preflight 1 + 계획 312였다. 계획 312행의 URI 순서·상태·본문 크기를 client와 대조했고 모두 일치했다. 최대 in-flight 1이라는 조건 아래 순서로 대응했으며 공통 request_id로 분산 추적한 것은 아니다.

| diag1 지표 | p50 | p95 | p99 | 최대 |
| --- | ---: | ---: | ---: | ---: |
| client 전체 312건 | 56.89ms | 68.57ms | 101.06ms | 130.18ms |
| Nginx request_time | 16ms | 20ms | 29ms | 75ms |
| upstream_response_time | 16ms | 20ms | 28ms | 74ms |
| client recovery 48건 | 57.84ms | 63.99ms | 68.57ms | 68.57ms |

오류·생략·미기록 0, 측정 Redis miss/eviction 0/0이었다. 이전 회복 지연은 **재현되지 않았다. 원인 확인이나 특정 수정으로 해결했다고 기록하지 않는다.** 진단 1회를 마치고 이 일시적 현상만을 위한 반복 시험은 멈췄다. Nginx 시간은 초 단위 원본을 ms로 환산했고 upstream 시간은 순수 SQL/CPU 시간이 아니다. client와 Nginx의 차이도 Wi-Fi RTT 측정값으로 부르지 않는다.

진단 설정 제거 절차는 문서에 있으며 사용자의 실제 제거 완료 출력은 받지 않았다. 따라서 현재 제거됐다고 단정하지 않는다.

## 10. 어떤 파일을 남기고 대조했는가

| 위치·도구 | 보관할 파일 | 확인할 항목 |
| --- | --- | --- |
| 16GB Playwright | 해당 output-dir 전체 | summary·방문/행동 기록·실패/생략·스크린샷 등 실제 생성 항목 |
| 16GB 기존 API | 요청 CSV + summary JSON | 시작 UTC·완료·오류·계획률·구간 지연 |
| 16GB Locust | result-dir 전체 + 사용한 계획 JSON | run.json, requests.csv, summary.json, native 통계/HTML, plan_id/SHA |
| 16GB nGrinder | Controller에서 내려받은 해당 시험 로그 ZIP + 실제 리소스 JSON | process log의 META/EVENT/END·시각·계획·전송 수; UI 결과만으로 대체하지 않음 |
| 32GB WSL | `logs/performance/시험이름-server.jsonl` | 부하 전·중·후 CPU/RSS/메모리·DB/Redis 경계 차이 |
| 추가 진단 | `logs/performance/ngrinder-pressure-diag1-nginx.jsonl` | URI·상태·body bytes·request/upstream 시간 |

Controller 기본 결과 저장소는 `C:\ngrinder\state\perftest` 아래다. 내부 하위 경로는 실행마다 다르므로 UI의 해당 시험 다운로드 또는 [도구 안내의 META 검색](PERFORMANCE_LOAD_TOOLS.md#84-다운로드-파일이-어느-실행인지-확인)을 사용한다. 원본 파일 SHA-256은 [실측 결과 문서](PERFORMANCE_RESULTS_20261016.md)에 남겼다. 원본 ZIP/CSV/JSONL 자체가 소스 배포 ZIP에 모두 포함돼 있다는 뜻은 아니다. 재현에 필요한 코드·절차와 판정 결과를 문서화한 것이다.

실행 이름은 편의용이다. 실제 판정은 서버 버전·설정, 내부 시작 시각, plan_id, 원본 SHA, 요청 수와 끝 표식으로 연결한다. 중간에 실패한 시험도 삭제해 성공만 남기지 않았다.

## 11. 현재 완료 범위와 남는 한계

연결 해결, 기본 API, 1·2·3A UI, 3B 캐시 압력, 공통 계획의 Locust/nGrinder, 0.16.54 적용·대표 응답 정확성, OFF/ON 비교, nGrinder 재현, Nginx 추가 진단까지 **이번 작은 시나리오 범위는 완료**했다. 초기 시나리오 전체를 또 돌려야만 지금까지 결과가 유효해지는 것은 아니다.

실측으로 주장할 수 있는 결과는 이번 데이터·계획에서 표시 한도별 반복 홈 생성 부담을 줄였다는 점이다. 최대 동시 사용자/일일 방문자, 수백 명 부하, 장시간 누수, 실제 다른 날짜의 archive 탐색, 세션 간 상태 독립성, 최적화 후 UI 체감 개선, AWS 예상 처리량은 아직 측정하지 않았다. SQL trace·요청별 cache hit도 없으므로 CPU·전역 카운터로 개별 요청의 내부 경로를 확정하지 않는다. 추가 시험은 이 중 실제로 필요한 요구사항을 정한 뒤 별도 계획으로 진행하면 된다.

## 12. 설치 안내의 외부 기준

이 실험의 고정 버전과 당시 실행 이력을 기준으로 하며 최신 버전 자동 업그레이드 안내가 아니다.

- [Locust 2.43.4 공식 설치 문서](https://docs.locust.io/en/2.43.4/installation.html)
- [nGrinder 3.5.9-p1 공식 릴리스](https://github.com/naver/ngrinder/releases/tag/ngrinder-3.5.9-p1-20240613)
- [Temurin JDK 11 다운로드](https://adoptium.net/temurin/releases/?version=11)
- [Microsoft PowerShell 실행 정책](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.core/about/about_execution_policies?view=powershell-5.1)
- [Nginx access log](https://nginx.org/en/docs/http/ngx_http_log_module.html), [upstream 시간 변수](https://nginx.org/en/docs/http/ngx_http_upstream_module.html#variables)
