# 두 노트북 성능 검증과 최적화 종합 기록

작성: 2026-10-17 KST · 문서/설정 배포본: 0.16.63

> **현재 상태:** 통신 해결, 1·2·3A·3B 시나리오, Locust/nGrinder 비교, 공유 홈 스냅샷, API/직접 호출, 지연 초기화, 화면 계측, 세션 탐색 ABBA를 완료했다. 아래 재현 명령은 완료한 시험을 다시 실행하라는 지시가 아니다. **기존 32GB 서버에 지금 적용할 절차는 [이번 배포 적용 안내](OPTIMIZATION_APPLY_0_16_63.md) 하나다.** 16GB 부하기는 현재 runner 2026-10-17.3이면 갱신할 필요가 없다.

| 검증한 개선 | 대표 관측 | 지표의 범위 |
|---|---|---|
| 공유 홈 스냅샷 | pressure p95 397.73→61.30ms | API 캐시 압력 시험 |
| API 대신 직접 조회 | 내부 중앙값 감소, 화면 평균 개선은 미확인 | 같은 서버 Streamlit의 읽기 경로 |
| 지연 초기화 | 첫 내부 홈 평균 287.17→37.09ms | 새 UI의 캐시 적중 첫 조회 |
| 세션 탐색 | 메뉴 평균 57.02%·상세 40.46% 감소 | 작은 growth ABBA 표본, B2 TTL 예외 포함 |

서로 다른 지표이므로 개선율을 합산하지 않는다. 새 `.env.example`은 검증한 설정을 켜고 계측은 끈다. 사용자의 기존 `.env` 적용 여부는 별도 배포 절차로 확인한다.

## 1. 목표와 실험 범위

실제 운영과 비슷한 조회 흐름을 두 노트북에서 반복하고, 병목 가설을 하나씩 바꾸며 수치로 확인했다. AWS 트래픽 비용을 피하면서 서버와 부하기의 자원을 분리하는 것이 출발점이었다. 읽기 시험이며 기사 재수집이나 LLM 분석을 사용자 방문마다 실행하지 않는다.

WSL2 Ubuntu는 Linux 프로세스·Docker·Nginx 구성과 운영 명령을 연습하는 데 적합했다. 그러나 Windows 호스트·가상 네트워크·CPU/메모리 배정·Wi-Fi·디스크가 개입하므로 AWS Ubuntu 인스턴스와 성능이 같다는 뜻은 아니다. AWS 성능이나 인터넷 사용자 수는 이 결과로 환산하지 않는다.

## 2. 장비·프로세스·포트

| 구분 | 실제 구성과 역할 |
|---|---|
| 32GB 물리 노트북 | Windows 호스트 + WSL2 Ubuntu, 서비스와 자원 기록 |
| WSL 관측 자원 | RAM 약 15,915MiB, 논리 CPU 12개. 물리 32GB 전체와 구분 |
| 32GB 프로젝트 | `/home/ckstn/progcons-news-poc`, 기존 `venv` |
| 16GB 노트북 | Windows 네이티브 venv, Playwright/Locust/nGrinder 부하 발생 |
| 16GB 프로젝트 | `C:\Users\ckstn\Music\progcons-news-poc-2\progcons-news-poc` |
| 외부 진입점 | 당시 Windows Wi-Fi `192.168.0.78:80` |
| WSL 주소 | 당시 `172.18.1.139:80`, 재시작 후 다시 확인 |
| Nginx | Docker 컨테이너, WSL에 80번 publish |
| API / UI | WSL 호스트 Python, FastAPI 8000 / Streamlit 8501 |
| PostgreSQL / Redis | Docker 컨테이너, 같은 WSL 서버 |
| Redis 관측 설정 | maxmemory 134217728(128MiB), allkeys-lru |
| 대상 데이터 | 2026-10-10 공개 데이터. 시험별 공개 후보/페이지 수는 응답 구조에 따라 다름 |

```mermaid
flowchart TD
  G["16GB Windows: 브라우저·API 부하기"] --> W["32GB Windows: LAN 80 포트 전달"]
  W --> N["WSL Docker: Nginx 80"]
  N -->|"/ 및 WebSocket"| U["WSL: Streamlit 8501"]
  N -->|"/api/ 접두사 제거"| A["WSL: FastAPI 8000"]
  U -->|"같은 호스트: 직접 함수 호출"| S["프로세스 내부 공통 조회 코드"]
  U -.->|"FORCE_API=true인 비교 조건"| A
  A --> S
  S --> R["Redis: 조회 캐시"]
  S -->|"미스·오류·캐시 우회"| D["PostgreSQL"]
```

공통 조회 코드는 별도 네트워크 서비스가 아니다. API와 UI가 각 프로세스에서 같은 코드를 사용한다. **직접 호출도 먼저 Redis를 조회할 수 있어 매번 SQL을 실행하는 것은 아니다.** 브라우저는 DB에 직접 접속하지 않는다.

Nginx를 끄고 시험하지 않았다. 외부 요청은 모두 80번으로 오고 Nginx가 경로별로 다른 내부 포트에 전달한다. API와 Streamlit이 서로 같은 80번 포트에 직접 bind하는 구성이 아니다. Controller 8080은 16GB의 nGrinder 관리 화면으로 서버 Nginx 80과 별개다.

## 3. 통신 장애와 해결 순서

처음 LAN 연결에서는 공인 대역의 유선 IP가 보였고, 유선을 뺀 뒤 실제 연결된 Wi-Fi 주소 192.168.0.78을 사용했다. WSL 가상 어댑터의 172.* 주소나 게이트웨이 없는 192.168.56.1을 외부 노트북의 일반 진입점으로 쓰지 않았다.

### 3.1. 아래에서 위로 확인

32GB WSL에서 백엔드·UI·Nginx를 차례로 확인했다.

```bash
cd /home/ckstn/progcons-news-poc
source venv/bin/activate
python -m progcons.cli background status api
python -m progcons.cli background status ui
curl --max-time 5 -fsS -w '\n' http://127.0.0.1:8000/ready
curl --max-time 5 -fsS -w '\n' http://127.0.0.1:8501/_stcore/health
curl --max-time 5 -fsS -w '\n' http://127.0.0.1/api/ready
curl --max-time 5 -fsS -w '\n' http://127.0.0.1/_stcore/health
docker compose ps nginx
```

32GB 관리자 PowerShell에서는 현재 IP·포트 전달·실제 수신을 확인했다.

```powershell
Get-NetIPAddress -InterfaceAlias 'Wi-Fi' -AddressFamily IPv4
wsl -d Ubuntu ip -4 -o addr show eth0
netsh interface portproxy show all
Get-Service iphlpsvc
Get-NetTCPConnection -State Listen -LocalPort 80 -ErrorAction SilentlyContinue
Test-NetConnection 172.18.1.139 -Port 80
Test-NetConnection 192.168.0.78 -Port 80
```

재부팅 뒤 portproxy 목록에는 규칙이 있었지만 실제 Listen에는 localhost만 남은 사례가 있었다. WSL:80은 성공하고 Windows 자신의 LAN:80은 실패했으므로 UI/API의 백그라운드 옵션보다는 Windows LAN 수신 경로를 먼저 고쳤다. 당시 아래 80번 규칙만 삭제·재등록해 복구했다. IP가 달라졌다면 현재 주소로 바꿔야 한다.

```powershell
netsh interface portproxy delete v4tov4 listenaddress=192.168.0.78 listenport=80
netsh interface portproxy add v4tov4 listenaddress=192.168.0.78 listenport=80 connectaddress=172.18.1.139 connectport=80 protocol=tcp
```

16GB에서 최종 확인한다.

```powershell
curl.exe --noproxy '*' --connect-timeout 5 --max-time 10 -i http://192.168.0.78/api/ready
curl.exe --noproxy '*' --connect-timeout 5 --max-time 10 -i http://192.168.0.78/_stcore/health
```

API HTTP 200/ready, UI HTTP 200/ok를 확인한 뒤 부하를 시작한다. ping 실패만으로 HTTP 불가를 확정하지 않는다. 방화벽·공유기 격리 여부는 이 계층 확인 뒤 조사한다. 기존 SSH 22 규칙은 건드리지 않았다.

### 3.2. about:blank와 버전 불일치

Playwright 오류 행의 URL이 about:blank였던 것은 서버 이동이 타임아웃되어 초기 문서에 남은 상태였다. about:blank 자체를 부하 대상으로 삼은 것이 아니었다. curl도 같은 주소에서 실패해 통신 문제와 부합했다.

파일을 덮어썼는데 ready가 0.16.52/54/56에 남던 사례에서는 디스크·새 Python import·실행 중 API 버전을 따로 확인했다. 소스 교체만으로 기존 프로세스가 재시작되지는 않는다. 같은 경로의 bytecode가 남는 문제도 있어 업데이트 스크립트는 프로젝트 bytecode를 지운다. ZIP 이름만 믿지 않고 내부 버전과 실제 멤버 바이트를 확인했다. 0.16.47 내용의 잘못 선택한 ZIP과 실제 0.16.55 ZIP의 혼동도 있었다.

## 4. 두 장비에서 무엇을 실행하는가

| 순서 | 32GB 서비스 측 | 16GB 부하기 측 |
|---|---|---|
| 준비 | 기존 데이터·API/UI·Nginx·DB/Redis 기동 확인 | venv와 필요한 도구 준비 |
| 통신 | localhost·WSL·LAN 수신 확인 | LAN ready·health 확인 |
| 정확성/캐시 | 필요한 과거 날짜 parity와 TTL 기록 | 계획·부하 조건 고정 |
| 무부하 | 자원 모니터 3분 기록 | 앱 탭/남은 생성기 종료 |
| 부하 | 서비스를 유지하며 모니터 계속 실행 | 브라우저 또는 API 부하 한 종류 실행 |
| 회복 | 종료 후 3분 이상 기록, 이후 모니터 Ctrl+C | 결과 폴더와 원본 로그 보관 |
| 분석 | 서버 UTC 구간·PID·CPU/RSS·DB/Redis 대조 | 완료·오류·생략·지연·계획/응답 해시 대조 |

32GB에서 부하기를 실행하면 서버와 생성기의 CPU/RAM·네트워크가 섞인다. 32GB에서 LAN 주소로 벤치마크를 돌리다 ConnectTimeout이 난 초기 실행은 원격 부하의 기준 자료로 쓰지 않았다. 모니터 실행은 앱 기동이나 부하 시작이 아니다.

## 5. 시나리오와 실제 결과

### 5.1. API 기초 확인

`python -m progcons.cli bench-read-api`는 읽기 API의 60/20/20 혼합 요청이다. 실제 Streamlit 세션·렌더·WebSocket은 재현하지 않는다.

| 초기 시험 | 완료 | 오류/스킵 | 전체 p50 / p95 / p99 |
|---|---:|---:|---:|
| users 1, 총 1 RPS, 60초 | 60 | 0 / 0 | 57.66 / 74.31 / 115.43ms |
| users 20, 총 10 RPS, 180초 | 1,800 | 0 / 0 | 55.03 / 68.80 / 98.85ms |

users는 동시 요청 상한이지 RPS나 실제 방문자 수가 아니다. 두 번째 시험의 max_in_flight는 3이었다. 초기 서버 JSONL은 16:19 UTC에 끝났고 시험은 17시 이후여서 같은 시간의 자원 대조를 할 수 없었다. 요청 지연 결과는 보존하되 자원까지 검증했다고 표현하지 않았다.

### 5.2. 브라우저와 캐시 압력의 3단계

| 단계 | 의도와 부하 | 관측 결과 |
|---|---|---|
| 1 smoke | early, users 1, visits 1, dwell 5초 | 실패 0, 행동 p95 1,750ms |
| 1 초기 이용 | early, users 2, visits 10, 도착 간격 15초, dwell 45초 | 방문 실패 0, 홈 10·메뉴 3·상세 1, p95 1,797ms |
| 2 growth | office·deep_reader·lurker·explorer, users 5, visits 12, timeline 180초, seed 42 | 시작/완료 12, peak contexts 3, 스킵/실패 0, 홈 12·메뉴 3·상세 3, p95 1,844ms |
| 3A burst 첫 실행 | 특정 hot topic, users 5, visits 10, timeline 120초, reload 3회/2초 간격 | 9회 시작·완료, 생성기 용량 스킵 1, 실패 0, peak contexts 5 |
| 3A burst 재실행 | 상한만 users 8로 조정 | 10회 시작·완료, 용량 스킵 0, peak contexts 5, 홈 10·상세 10·메뉴 2·reload 30, p95 2,454ms |
| 3B cache-pressure | API 홈 키 다양화, users 5, 최고 5 RPS, 120초, seed 42 | 312/312 완료, 오류/스킵 0, 변형 193개 |

3A에서 한 건을 시작하지 못한 것은 서비스 HTTP 오류가 아니라 생성기의 컨텍스트 상한이었다. users 8로 바꿔도 실제 peak는 5였으며 서버가 동시 사용자 8명을 보장했다는 뜻은 아니다. 3A는 같은 이슈 집중·반복 조회, 3B는 유효한 홈 한도 조합의 다양화라는 다른 압력이다.

3B의 최고 RPS는 5이고 warmup/recovery는 1 RPS다. 계획은 warmup 24 + pressure 240 + recovery 48 = 312건으로 평균 약 2.62 RPS다. `5×120=600건`을 기대하지 않는다. 관측을 켜고 다시 실행한 3B는 warmup p95 78ms, pressure 438ms, recovery 78ms였고 전체 p95 422ms였다. 첫 시험과 서버 계측을 동반한 시험의 파일은 구분했다.

193개 키는 요청 변형 개수이지 cache miss 193회를 직접 측정한 지표가 아니다. 응답 본문 약 300MB도 decoded body 합계이며 실제 wire 트래픽·과금 바이트와 다르다.

### 5.3. 재현용 부하 명령

아래는 16GB의 프로젝트 venv에서 쓰는 예시다. 결과 디렉터리는 매 실행 새 이름을 쓴다. 처음부터 모든 시험을 반복할 필요는 없다.

```powershell
.\venv\Scripts\python.exe -m progcons.cli bench-read-api --base-url http://192.168.0.78/api --briefing-date 2026-10-10 --users 20 --rate 10 --duration 180 --samples-csv reports/performance/example-api-requests.csv --output-json reports/performance/example-api-summary.json

.\venv\Scripts\python.exe scripts/bench_streamlit_ui.py --base-url http://192.168.0.78/ --briefing-date 2026-10-10 --scenario growth --headed --users 5 --visits 12 --timeline-seconds 180 --seed 42 --output-dir reports/performance/example-growth

.\venv\Scripts\python.exe scripts/bench_streamlit_ui.py --base-url http://192.168.0.78/ --briefing-date 2026-10-10 --scenario burst --headed --users 8 --visits 10 --timeline-seconds 120 --refreshes 3 --refresh-interval 2 --seed 42 --output-dir reports/performance/example-burst

.\venv\Scripts\python.exe scripts/bench_read_scenario.py --base-url http://192.168.0.78/api --briefing-date 2026-10-10 --users 5 --rate 5 --duration 120 --seed 42 --output-dir reports/performance/example-pressure
```

기존 early 프로파일은 도착을 대기열에 넣지만 새로운 scenario는 도착 순간 상한에 도달하면 capacity skip을 기록한다. 같은 이름의 부하라도 runner revision과 도착 정책을 함께 저장한다.

## 6. 16GB의 도구 설치와 실행

최초 설치에만 아래를 사용한다. 이미 정상 동작하는 venv를 다시 만들 필요는 없다.

```powershell
py -3.11 -m venv venv
.\venv\Scripts\python.exe -m pip install -e .
.\venv\Scripts\python.exe -m pip install playwright
.\venv\Scripts\python.exe -m playwright install chromium
.\venv\Scripts\python.exe -m pip install -r requirements-loadtest.txt
```

Locust만 쓰면 Chromium이 필요 없고, 브라우저 시험에 nGrinder가 필수는 아니다. 32GB 서버에 부하기 도구를 모두 설치하지 않는다. 실제 Windows 생성기의 Python은 3.11.2, Locust는 2.43.4였다. 이는 이번 실험의 고정 조건이며 최신 버전 권장 목록은 아니다.

### 6.1. Locust의 공통 계획

다음은 완료한 시험의 재현 예시다. 기존 계획을 양쪽 엔진에서 재사용하고 이미 존재하는 경로를 덮어쓰지 않는다. `--host`에는 `/api` 없는 origin을 넣으며 API 경로는 계획 안에 들어 있다.

```powershell
.\venv\Scripts\python.exe scripts/prepare_loadtest.py --base-url http://192.168.0.78/api --briefing-date 2026-10-10 --workload mixed --rate 10 --duration 180 --output reports/performance/plans/mixed-10rps.json
.\venv\Scripts\python.exe -m locust -f scripts/locust_read_api.py --headless --host http://192.168.0.78 --users 20 --spawn-rate 20 --workload-plan reports/performance/plans/mixed-10rps.json --result-dir reports/performance/example-locust-mixed --csv reports/performance/example-locust-mixed/native --csv-full-history --html reports/performance/example-locust-mixed/native.html --stop-timeout 15
```

별도 `--run-time` 없이 계획 소진 후 종료한다. 시작 전 홈 GET은 집계에서 제외되며 캐시 예열 효과가 있다. 처음 `locust --version` 종료 때 나온 `greenlet is being finalized`는 측정 요청 실패와 구분했다. 본 시험은 requests·summary·run·native 결과로 판정한다.

초기 Windows 어댑터는 짧은 요청 139건을 0ms로 기록했다. perf_counter로 바꾼 재측정에서는 0ms가 사라졌다. 이 변화는 서버 최적화 성과가 아닌 계측 보정이다.

### 6.2. nGrinder 설치·로그인·Agent

Controller와 Agent는 모두 16GB Windows에서 실행했다. 고정 배포본은 nGrinder 3.5.9-p1, Grinder 3.9.1, Temurin JDK 11.0.32.1+1이었다. 처음 32GB에서 확인한 Java 8과 16GB의 Java 미설치 상태는 최종 시험 환경과 다르다.

| 항목 | 실제 경로·조작 |
|---|---|
| JDK | `C:\ngrinder\jdk11\bin\java.exe` |
| Controller WAR | `C:\ngrinder\ngrinder-controller-3.5.9-p1.war` |
| Controller 시작 | 프로젝트 `deploy/scripts/start_ngrinder_controller.ps1` |
| 관리 화면 | `http://127.0.0.1:8080/`, 생성기 로컬 |
| Agent 받기 | Controller의 Download Agent, tar를 실제로 압축 해제 |
| Agent 실행 | `C:\ngrinder\ngrinder-agent\run_agent.bat` |
| 상태 확인 | Agent Management에서 Agent 1개 Ready |
| 웹 Script | `performance/ProgconsReadApi.groovy` |
| 웹 리소스 | `performance/resources/workload.json` |
| 본 시험 | Performance Test → 저장 → Save and Start |

당시 최초 로그인은 기본 admin/admin이었고 사용 전 변경하도록 안내했다. Controller에 Java 경로를 주어도 별도 Agent 터미널의 JAVA_HOME까지 바뀌지 않는다.

```powershell
& 'C:\ngrinder\jdk11\bin\java.exe' -version
.\deploy\scripts\start_ngrinder_controller.ps1 -JavaExe 'C:\ngrinder\jdk11\bin\java.exe' -WarPath 'C:\ngrinder\ngrinder-controller-3.5.9-p1.war'
```

Controller 창을 유지하고 별도 PowerShell에서 Agent를 시작했다.

```powershell
$env:JAVA_HOME = 'C:\ngrinder\jdk11'
$env:PATH = "$env:JAVA_HOME\bin;$env:PATH"
Set-Location C:\ngrinder\ngrinder-agent
.\run_agent.bat
```

서명 오류는 PowerShell 실행 정책 단계의 문제였다. 검토한 파일만 `Unblock-File`로 해제하거나 별도 Controller 프로세스에만 `-ExecutionPolicy Bypass`를 주는 경로를 [도구 안내](PERFORMANCE_LOAD_TOOLS.md)에 기록했다. 실제 당시 어떤 해제 명령을 썼는지는 제공받지 않아 단정하지 않는다. 전역 정책 변경은 이 절차에 포함하지 않는다.

Agent tar는 파일 복사와 압축 해제가 별개다. `tar -tf`로 내부 경로, `tar -xf ... -C C:\ngrinder`로 해제, 병합막 run_agent.bat 존재를 확인한다. 웹 Script에는 Groovy와 같은 웹 폴더 아래 resources/workload.json을 모두 올린다. 로컬 파일만 수정해도 웹 리소스가 자동으로 바뀌지는 않는다.

Save→Validate Script는 소수 GET을 보내는 준비 검사다. 한 건 HTTP 200은 전체 부하 완료가 아니다. Script 화면에 Run now가 없어도 본 시험은 Performance Test의 Save and Start에서 실행한다. mixed는 Agent 1·Process 1·Threads 20·Duration 240초, 요청 계획은 180초로 준비/정리 여유를 두었다.

`@BeforeThread` 첫 HTTPRequest가 플러그인 통계 등록을 시작해 `registerDataLogExpression() is not supported from worker threads`로 실패했다. `@BeforeProcess`에서 HTTPRequest 클래스를 먼저 초기화하는 어댑터 수정으로 해결했다. 요청 0건에서 native Errors=0을 전체 성공으로 판단하지 않는다.

## 7. Locust·nGrinder의 같은 계획 비교

실제 데이터에서 계획을 만들고 plan_id·원본 SHA256·요청 ID·경로·예정 시각·변형 키를 대조했다. mixed는 1,800건, cache-pressure는 312건이다. 공통 어댑터는 예정에서 250ms 넘게 늦은 슬롯을 skipped-late로 기록한다. 일반적인 closed-loop Locust와 이번 고정 도착 계획을 혼동하지 않는다.

| mixed 시험 | 캐시·연결 조건 | 전체 p95 |
|---|---|---:|
| Locust run2 | warm, Session 유지, perf_counter 보정 후 | 64.60ms |
| nGrinder run2 | warm, 매 iteration 연결 초기화 ON | 107.83ms |
| nGrinder run3 | 연결 초기화 OFF, miss +3은 별도 관측 | 68.63ms |

nGrinder의 Show Advanced Configuration → Connection reset on each test run을 해제하자 큰 차이가 줄었다. run2→run3 p95 약 36.35% 감소는 생성기 연결 설정 제어의 결과이며 서버 코드 최적화 성과가 아니다. 두 엔진의 처리·스케줄링 차이가 모두 사라졌다고도 주장하지 않는다.

Controller 전체 runtime에는 요청 후 idle이 포함되어 native TPS가 약 7.9로 표시됐지만 계획 구간 처리량은 약 10RPS였다. 분모를 맞춰 비교한다. Validate 한 건의 135ms나 TPS 0.21도 본 부하 결과와 구분한다.

Windows 다운로드 목록 갱신이 늦어 다른 시험 ZIP을 보낸 사례에서는 이름 대신 PROGCONS_META의 plan_id·workload·원본 SHA를 확인했다. mixed ID `02518f73bad794f9aae2953e22e1208f7032920ca5bd682ee7b212925f716f9e`와 pressure 계획을 구분한다. META/EVENT/END, 요청 중복·누락·미기록·취소도 함께 검사한다.

## 8. 최적화 1: 공유 홈 스냅샷

기존에는 top_limit/category_limit 조합마다 완성 홈 응답을 캐시해, 각 miss에서 날짜 데이터 조회·분석 로딩·브리핑 구성을 반복했다. 0.16.54에서 같은 날짜·generation·시간 경계의 최대 범위 스냅샷 하나를 공유하고 요청별 표시 범위를 가공하도록 바꿨다.

| 같은 0.16.54의 Locust OFF/ON | OFF | ON |
|---|---:|---:|
| pressure p95 | 397.73ms | 61.30ms |
| pressure API CPU 평균 | 34.473% | 6.606% |
| pressure PostgreSQL CPU 평균 | 61.405% | 1.274% |
| 경계 Redis miss / eviction 증가 | 193 / 68 | 0 / 0 |

이 쌍의 pressure p95는 약 84.6% 줄었다. nGrinder ON도 pressure p95 62.06ms로 패턴을 재현했다. 시작 Redis 메모리·예열 시 miss 등의 차이는 별도 기록했다. 실행 중 서버가 여전히 0.16.52였던 이전 snapshot1은 주 비교에서 제외했다.

대표 limit (5,100)/(1,1)/(20,100)의 API/직접 조회 응답 전체 필드 동등성도 확인했다. 같은 키의 동시 최초 miss를 하나로 합치는 분산 잠금은 추가하지 않았다. 약 1MB 응답 전송과 JSON decode 비용도 남는다. 과거 날짜 TTL 3600초, 현재 날짜 bucket/TTL, generation 무효화와 Redis 장애 시 DB fallback을 유지했다.

## 9. 최적화 2: API 경유와 직접 로컬 호출

0.16.55 ABBA의 A는 Streamlit→FastAPI→공통 조회, B는 Streamlit→같은 공통 조회였다. UI가 같은 서버에서 DB/Redis 접근 권한을 가지면 내부 HTTP를 줄일 수 있다는 가설이다. 브라우저가 DB에 직접 접속하는 방식이 아니다.

| UI 내부 지표: 조건별 2회 합산 | API A | 직접 B |
|---|---:|---:|
| 홈 중앙값 | 23.2374ms | 9.9571ms |
| 상세 중앙값 | 4.8691ms | 2.0204ms |
| 홈 평균: 최초 준비 포함 | 28.3294ms | 29.2227ms |
| 전체 브라우저 행동 평균 | 1,348.88ms | 1,363.00ms |

내부 중앙값은 약 57.2%/58.5% 낮았지만 화면 전체 개선은 입증하지 못했다. 직접 호출의 첫 홈에서 약 287~309ms 준비 비용이 관측되어 다음 지연 초기화 가설로 이어졌다. 80개 내부 조회 span 모두 SQL 0으로, SQL 실행 자체를 최적화한 시험도 아니다.

이번 구현 범위는 정상 공개 조회의 공통 코드 재사용이다. 기능마다 API/DB를 임의로 혼합하는 정책 전체를 구현한 것은 아니다. 별도 프론트·별도 호스트·DB 권한을 부여하지 않는 구성은 API를 사용한다. 관리/쓰기/인증 경계를 DB 직접 호출로 대체하지 않았다.

## 10. 최적화 3: 로컬 백엔드 지연 초기화

캐시 hit에도 먼저 ORM·DB 엔진·로더를 준비하던 비용을 실제 DB fallback 시점까지 미뤘다. 0.16.56 OFF→ON→ON→OFF는 새 UI 프로세스와 같은 warm 응답으로 비교했다.

| 지표 | OFF 2회 | ON 2회 |
|---|---:|---:|
| 첫 내부 home 평균 | 287.17ms | 37.09ms |
| 첫 backend_open 평균 | 274.47ms | 23.11ms |
| 실행별 UI RSS 최대의 평균 | 227.47MiB | 203.62MiB |

첫 내부 home은 87.08% 감소했다. 병합막 OFF에서 약 281ms로 되돌아왔고 ON 40개 조회 모두 엔진 미생성이었다. 정상 hit의 home 내부 p50은 약 9.71/9.88ms로 비슷했다. DB 준비를 영구 제거한 것이 아니라 필요할 때로 연기했으며 모든 화면이 87% 빨라진 것은 아니다.

초기 A에는 남아 있던 Slimjet 앱 탭의 약 60초 자동 갱신이 부하 전에 초기화를 발생시켜 제외했다. 새 run_id·새 UI에서 시작 전 조회 0을 확인하고 재시험했다. **이 카운터는 누적이므로 줄어들지 않는다. 0이 될 때까지 기다리라는 앞선 안내는 잘못이었다.** 모니터나 로그 확인은 앱 조회를 만들지 않는다. 양수면 탭을 닫고 새 실행으로 시작한다.

0.16.57부터 공유 스냅샷·직접 조회·지연 초기화를 적용 설정에 묶었다. `.env.example` 수정만으로 기존 `.env`는 바뀌지 않으므로 선택 항목만 백업·병합하는 업데이트 도구를 사용했다.

## 11. 화면 진단과 최적화 4: 세션 탐색

0.16.58은 browser 행동·server render_id·read trace_id를 연결했다. SQL0에서도 growth home 평균 1487.36ms, menu 1042.89ms, detail 845.33ms였고 server fragment는 평균 약 21~72ms였다. 18행동 모두 새 문서와 WebSocket을 만들었다.

0.16.59는 링크 대신 Streamlit widget callback의 세션 이동을 비교 후보로 넣었다. 별도 프론트엔드를 가져온 화면 개편이 아니라 기존 Streamlit 이동 구현의 변경이며 헤더·버튼·DOM 차이도 포함한다. 0.16.60은 홈의 시간대 결정 전에 헤더를 만들던 URL 불일치를 수정했다. 0.16.61의 부하기 두 파일은 변경된 날짜 입력 UI를 DOM paste로 다루도록 보완했다.

B3-datefix1은 14개 기능 검사를 통과했다. 메뉴/상세/history 재사용·세션 분리·날짜 변경/복원·시간대 링크·테마·reload·상세 직접 URL을 확인했다. DOM paste 날짜 변경이 물리 타이핑/달력 마우스 UX 전체 검증을 뜻하지 않고, 시간대 링크도 모든 서로 다른 slot 전환을 망라한 것은 아니다.

### 11.1. ABBA 결과

서버 0.16.60·Streamlit 1.66.0·runner 2026-10-17.3, 각 실행 growth/users5/visits12/timeline180/seed42로 고정했다. API는 유지하고 UI는 매번 재시작했다. 실제 peak contexts는 4였다.

| 실행 | 방식 | 홈 평균 | 메뉴 평균 | 상세 평균 |
|---|---|---:|---:|---:|
| A1r2 | links | 1449.58ms | 956.56ms | 1207.07ms |
| B1 | session | 1462.80ms | 430.34ms | 730.58ms |
| B2 | session | 1477.51ms | 446.20ms | 743.51ms |
| A2 | links | 1447.42ms | 1083.07ms | 1268.66ms |

| 조건별 두 실행 합산 | A | B | 변화 |
|---|---:|---:|---:|
| 홈: 각 24행동 | 1448.50ms | 1470.16ms | 1.50% 증가 |
| 메뉴: 각 6행동 | 1019.81ms | 438.27ms | **57.02% 감소** |
| 상세: 각 6행동 | 1237.86ms | 737.05ms | **40.46% 감소** |

48방문·72행동 모두 성공했다. 서버/조회는 매번 20개로 총 80개, 모두 SQL0·엔진 미생성이었다. 133개 정규화 응답 해시·워크로드·실제 URL/persona·백엔드 설정이 같았다. B의 메뉴/상세 총 12이동은 같은 문서·새 WS0, A는 같은 12이동에 새 문서/WS를 만들었다. 홈은 양쪽 모두 새 방문이었다.

### 11.2. TTL 예외와 채택 범위

첫 A1은 부하 중 SQL30·엔진 생성이 섞여 제외하고 A1r2로 대체했다. A1r2/B1/A2 최소 TTL은 각각 2779/1692/3597초로 900초 기준을 통과했다. B2는 593초로 **사전 검사 실패**였으나 실제 부하는 09:01:16에 끝났고 Redis 메모리 감소는 09:03:58 회복 구간에서 나타났다. 부하 중 SQL0 조건은 유지돼 예외를 명시한 행동 지연 자료로 보존하고 회복 Redis 메모리 비교는 분리했다.

B2를 제외한 보조 계산도 메뉴 57.80%·상세 40.98% 감소였다. A 두 번/B 한 번의 불균형한 민감도 확인이며 새로운 완전 반복 시험이 아니다. 조건당 두 실행·메뉴/상세 각 6건으로 통계적 유의성·최대 TPS를 주장하지 않는다.

| 실행 | 부하 중 UI CPU 평균 | 부하 중 UI RSS 최대 |
|---|---:|---:|
| A1r2 | 5.909% | 204.73MiB |
| B1 | 5.438% | 202.16MiB |
| B2 | 5.332% | 197.41MiB |
| A2 | 5.712% | 208.71MiB |

CPU100%는 논리코어 하나다. 자원 차이는 작으며 주된 채택 근거는 메뉴/상세의 행동 지연과 문서/연결 재사용이다. 위젯·레이아웃·fragment 실행도 함께 달라 WS 시간만의 순수 효과로 분리할 수 없다. [최종 ABBA 보고서](NAVIGATION_ABBA_FINAL_RESULTS_20261017.md)에 상세 자료와 예외를 보존했다.

## 12. 현재 적용 설정과 API/DB 경계

0.16.63의 `.env.example`과 업데이트 도구는 아래 값을 일치시킨다. 과거 실험 문서의 false는 의도한 대조 조건이지 현재 권장값이 아니다.

```dotenv
HOME_SHARED_SNAPSHOT_ENABLED=true
PROGCONS_UI_FORCE_API=false
PROGCONS_LOCAL_BACKEND_LAZY=true
PROGCONS_UI_SESSION_NAVIGATION=true
PROGCONS_SCREEN_TRACE_FILE=
PROGCONS_READ_TRACE_FILE=
PROGCONS_READ_TRACE_RUN=
```

코드의 세션 탐색 미설정 fallback은 false로 유지하고 `.env.example` 또는 업데이트 도구로 true를 명시한다. 환경파일을 쓰지 않는 다른 기존 구성까지 묵시적으로 바꾸지 않는다. 별도 호스트 UI에 DB 권한이 없다면 FORCE_API=true를 명시하며 이번 동거형 업데이트 절차를 그대로 적용하지 않는다.

| 경로 | 적용 판단 |
|---|---|
| 같은 서버 Streamlit 공개 읽기 | LocalBackend→공통 캐시/조회, 내부 HTTP 생략 |
| 외부/별도 프론트·별도 호스트 | API 사용, 브라우저 DB 직접 연결 없음 |
| API 공개 읽기 | 같은 공통 조회와 공유 캐시 사용 |
| 관리·쓰기·인증 작업 | 기존 경계 유지, 이번 시험으로 DB 직접 방식으로 바꾸지 않음 |
| Redis miss/장애 | 필요 시 지연 초기화 후 기존 DB fallback |

## 13. 계측과 파일 수집 규칙

서비스 자원·브라우저 대기·생성기 능력을 별도 지표로 본다. 서버 CPU/RSS·DB/Redis 컨테이너·WSL 메모리/Swap과 클라이언트 완료/오류/스킵/도착 지연을 함께 저장한다.

```bash
python scripts/monitor_resources.py --view all --interval 5 \
  --output logs/performance/example-resources.jsonl
```

interval5여도 Docker 통계 수집 시간이 들어 실제 간격은 약 8.4초였다. CPU는 원본 시각으로 자른 표본 산술 평균이며 정확한 시간 적분 평균은 아니다. Redis/네트워크/블록 I/O는 누적값의 구간 차이를 비교한다. 전역 hit에 제어 키와 다른 클라이언트가 포함되므로 요청별 적중률로 환산하지 않는다.

| 시험 | 16GB 자료 | 32GB 자료 |
|---|---|---|
| API/Locust | 계획·requests.csv·summary.json·run.json·native 결과 | 같은 시각 resources JSONL |
| nGrinder | 같은 계획·원본 process 로그/ZIP·변환 결과·native 보고서 | 같은 시각 resources JSONL |
| UI 정밀 A/B | 결과 폴더 ZIP: summary/events/visits/plan/browser-timing | parity·cache-ttl·server·reads·resources |

UI A/B는 16GB ZIP 하나와 32GB 다섯 파일, 총 여섯 개가 기본 단위다. run_id/run-label/출력 prefix를 일치시키고 기존 결과를 덮어쓰지 않는다. 브라우저 18행동과 server/read20행은 자동 fragment 2회 때문에 달랐으며 ID·시각으로 설명했다.

모니터 실행 중 파일을 복사하면 이후 추가 기록은 복사본에 들어가지 않는다. B1은 종료 후 3분42초까지 이미 확보돼 재측정하지 않았다. 통상 회복 3분 이상, 여유를 두어 3분15초 기록한 뒤 모니터 Ctrl+C 후 복사한다. API/UI 서비스는 별개로 유지한다.

## 14. 재현성을 위한 캐시·시계·설정 관리

1. 새 라벨·새 UI 프로세스, 남은 앱 탭 없이 시작한다. 첫 조회 실험은 사전 UI 조회0도 확인한다.
2. 코드/runner/Streamlit·계획·실제 URL/persona를 맞춘다.
3. 과거 날짜 전체 페이지 parity와 응답 해시를 남긴다. 방금 parity가 성공해도 기존 키 TTL이 새로3600초가 되지는 않는다.
4. 대상 키 전체의 실제 TTL과 generation 안정을 검사한다. 900초는 무부하+부하+회복+조작 여유를 위한 검사 기준이며 앱 TTL 변경이 아니다.
5. warm-feed-cache는 현재 날짜를 준비하며 generation에 영향을 줄 수 있다. 과거 날짜 예열 뒤 추가 실행해 조건을 바꾸지 않는다. FLUSH·일괄 TTL 변경도 일반 절차에 넣지 않는다.
6. 실제 부하 중 SQL·엔진 상태·Redis 차이도 본다. 사전 검사는 이후 외부 무효화까지 보장하지 않는다.
7. .env와 셸 export를 함께 확인하고 실행 중 프로세스는 재시작한다. health의 ok만으로 버전/설정을 확인했다고 하지 않는다.

과거 09:18 고정 시각 검사는 2026-10-17 당시 캐시의 최종 만료를 기다리기 위한 한 번의 장치였다. 09:10 AssertionError는 앱 장애가 아니라 조기 중단이었다. 앞으로의 일반 절차에 이 날짜·시각을 하드코딩하지 않는다.

원본은 UTC, 설명은 KST로 변환했다. 과거 서버 UTC와 monotonic 진행량에 차이가 난 경우도 있어 표본 경계 통계를 개별 요청의 인과 트레이스로 확대하지 않았다. 브라우저 duration은 단조 시계, wall-clock은 구간 대조에 쓴다.

## 15. 시행착오·정정·제외 자료

| 증상 | 판단·대응 |
|---|---|
| agents 로그 없음/Python 없음 | 모니터가 앱을 시작하지 않음. 실제 기동·로그 생성 대상을 확인 |
| rg 미설치 | `find logs/performance -type f -name '*.jsonl'`로 대체 |
| 과거 모니터 파일 | 측정 시각과 겹침부터 확인, 모든 과거 시험을 일괄 재실행하지 않음 |
| localhost 성공/LAN 실패 | portproxy 목록 외 실제 Listen 확인, 해당80 규칙 재등록 |
| about:blank/ConnectTimeout | 이동 전 통신 실패와 서비스 처리 한계를 분리 |
| ZIP/디스크/import/ready 불일치 | 실제 바이트·패키지 경로·bytecode·재시작 확인 |
| pytest의 Playwright 누락 | 부하기 미실행이 아니라 선택 패키지 import. 최신 테스트는 미설치 시 skip |
| nGrinder Validate 0요청 | BeforeProcess 초기화 수정, 전체 계획 완료와 구분 |
| Locust 0ms | perf_counter 보정, 이전 자료는 짧은 지연 정밀 비교에서 제외 |
| nGrinder가 더 느림 | 연결 reset·캐시 조건 제어, 서버 코드 성과로 부르지 않음 |
| 사전 UI 누적 카운터 증가 | 활성 앱 탭/자동 갱신 확인, 감소를 기다리지 않음 |
| fresh server marker 없음 | trace 활성화 후 UI 재시작 필요, 파일 교체만으로 부족 |
| 탐색 URL slot 불일치 | 홈 slot 확정 뒤 헤더를 그리도록 수정 |
| 날짜 자동 입력 실패 | segmented 입력 DOM paste 지원, 실제 타이핑 UX와 구분 |
| A1의 SQL30 | warm navigation 비교 제외, A1r2로 대체 |
| B2 TTL593초 | 사전 실패 명시, 실제 부하 행동 지연만 유지하고 회복 Redis 분리 |

## 16. 결론의 범위와 다음 과제

84.6%+87.1%+57%처럼 성과를 더하거나 곱해 총개선율을 만들지 않는다. 각각 API pressure p95, 첫 내부 읽기, 브라우저 메뉴라는 다른 지표다.

같은 서버 Streamlit에는 공유 스냅샷·직접 조회·지연 초기화·세션 탐색을 명시 적용할 근거가 있다. 배포 후 trace를 끈 상태에서 주요 조작을 확인한다. 장기 RSS/연결 회수, 최대 처리량, cold/Redis 장애/동시 miss, 수집·분석과의 경쟁, AWS 실제 성능은 별도 범위로 남긴다.

별도 프론트엔드 비교는 다음 독립 과제다. 최적화된 Streamlit을 기준으로 같은 읽기 API·데이터·행동·부하를 맞추고 화면 완료·전송량·CPU/RSS·연결/세션 동작을 측정한다. 별도 프론트 코드를 작성한 것과 성능 우위를 실측한 것은 다르다.

## 17. 상세 문서 색인

| 자료 | 내용 |
|---|---|
| [0.16.63 적용](OPTIMIZATION_APPLY_0_16_63.md) | **지금 32GB에 적용할 절차**, 기존.env 병합·재시작·복구 |
| [시뮬레이션 입구](PERFORMANCE_SIMULATION.md) | 현재 상태와 종전 재현 절차 |
| [초기 케이스 스터디](PERFORMANCE_CASE_STUDY_20261016.md) | 통신·설치·시나리오·공유 홈까지 상세 |
| [실측 원본 대조 기록](PERFORMANCE_RESULTS_20261016.md) | 실행별 API/컨테이너/Redis·원본 SHA |
| [Locust/nGrinder](PERFORMANCE_LOAD_TOOLS.md) | JDK/Controller/Agent/웹 Script·계획·결과 변환 |
| [공유 홈](PERFORMANCE_HOME_CACHE_OPTIMIZATION.md) | 원리·응답 동등성·OFF/ON |
| [API/직접 조회](API_DB_READ_PATH_AB_RESULTS_20261017.md) | 4회 측정·통신 복구·내부 span |
| [초기화 ABBA](LOCAL_READER_INIT_ABBA_RESULTS_20261017.md) | 첫 읽기·오염 제외·CPU/RSS |
| [화면 growth 진단](SCREEN_GROWTH1_DIAGNOSIS_20261017.md) | browser/server/read 상관과 가설 |
| [탐색 최종 ABBA](NAVIGATION_ABBA_FINAL_RESULTS_20261017.md) | 4회 검증·TTL 예외·당시 실행 기록 |

과거 문서의 “다음 실행”, “아직 미측정”, “당시 기본값”은 그 버전의 이력이다. 본서와 최신 적용 안내를 현재 입구로 사용한다. 과거 명령어를 전부 다시 실행할 필요는 없다.
