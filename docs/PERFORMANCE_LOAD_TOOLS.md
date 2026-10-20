# Locust·nGrinder: 같은 API 요청 계획으로 비교하기

2026-10-16 / Locust 어댑터 revision `2026-10-16.3`, 공통 계획 revision `2026-10-16.2`, nGrinder 어댑터 revision `2026-10-16.4`. 설치·계측 검증, mixed/pressure, 0.16.54 홈 캐시 최적화·OFF/ON 비교·Nginx 추가 진단을 완료했다. **전체 과정은 [통합 케이스 스터디](PERFORMANCE_CASE_STUDY_20261016.md), 실행별 수치는 [실측 결과](PERFORMANCE_RESULTS_20261016.md)를 먼저 읽는다.** 아래 설치·재시험 명령은 완료한 절차를 재현할 때 사용한다. 초기 도구 검증은 패키지 0.16.53 / 실제 서버 ready 0.16.52에서 서버 설정을 유지한 단계였고, 이후 9절에서 서버를 0.16.54로 변경했다.

## 1. 도구별 역할과 고정 조건

| 위치/도구 | 역할 | 이번에 유지할 조건 |
| --- | --- | --- |
| 32GB WSL · 기존 서버/모니터 | API/UI/DB/Redis 서비스와 자원 기록 | Nginx :80, Redis 128MiB/allkeys-lru, 같은 데이터·날짜·수집 활동 |
| 16GB Windows · Locust | Python HTTP 부하·보고서 | 단일 프로세스, 공통 계획 사용 |
| 16GB Windows · nGrinder Controller+Agent | 관리 UI와 Java HTTP 부하 | Agent 1개·Process 1개, 같은 계획·thread 상한 |
| 16GB Windows · 기존 Playwright | 실제 Streamlit 화면·WebSocket 동작 | API 부하와 별도 시험 |

Locust/nGrinder의 GET 요청은 브라우저 세션을 재현하지 않는다. UI 조회 모드도 자동 변경하지 않는다. 새 어댑터는 기존 API 기준값의 `home/topic/opinion` 경로를 쓰며 UI의 `/topics/{id}/page` 묶음 호출을 재현하는 도구는 아니다.

처음 재현할 때는 **Locust mixed 10 RPS → nGrinder mixed → cache-pressure → 최적화 비교** 순서로 결과를 확인한다. 도구를 동시에 켜거나 수치가 다른 기본 시나리오끼리 비교하지 않는다. 현재 완료한 시험을 다시 모두 실행할 필요는 없다.

## 2. 공통 계획과 집계 방식

`prepare_loadtest.py`가 실제 홈 API에서 공개 ID를 한 번 발견하고 계획 JSON을 만든다. 임의 ID를 만들지 않으며 mixed는 공개 ID가 없으면 중단한다. 각 엔진에서도 시작 전 홈 GET 한 번을 제외 집계로 실행한다. 계획 준비·스크립트 검증도 캐시를 예열할 수 있다.

| 작업 | 계획 | HTTP 경로 |
| --- | --- | --- |
| mixed | 기본 10 RPS·180초·1,800개, 60/20/20 순환 | `/api/home`, `/api/topics/{id}`, `/api/topics/{id}/opinion-analysis` |
| cache-pressure | 5 RPS 최고치·120초·312개, 준비/압력/회복 | 기존 3B와 동일한 유효 홈 파라미터·키 순서 |

두 엔진은 동일 JSON의 `plan_id`와 원본 파일 SHA-256을 기록한다. 경로·비율·예정 시각·날짜·변형 키가 같아도 캐시 상태와 실제 전송 시각은 같다고 보장하지 않는다. 처음에는 캐시 삭제 없이 순서와 이전 시험 이력을 기록한다. 예열 시험/용량 효과를 비교할 때는 별도 조건으로 설계한다.

공통 헤더는 `Accept: application/json`, `Accept-Encoding: identity`, 같은 User-Agent다. HTTP/1과 전체 본문 수신을 사용하고 환경 프록시는 사용하지 않는다. **기존 HTTPX 벤치마크는 헤더·pacing이 다를 수 있어 새 결과를 기존 결과와 곧바로 최적화 전후로 비교하지 않는다.** identity 사용으로 실제 wire 크기와 압축 조건도 달라질 수 있다.

시작 전 5초를 두고 공통 단조 시계의 도착 일정을 사용한다. 각 worker는 다음 슬롯을 가져와 예정 시각까지 기다린다. 설정한 동시 요청 상한·실행 지연 때문에 **250ms보다 늦어진 슬롯은 `skipped-late`로 기록하고 보내지 않는다.** 따라서 user/thread 수는 RPS가 아니다. 이는 기존 Playwright의 도착 순간 `skipped-capacity`, 기존 API 도구의 대기 방식과 다르다. 같은 요청 계획을 다 수행했는지 생략·미기록·도착 지연도 함께 본다.

Locust revision 2026-10-16.3부터 도착 일정·요청 소요 시간·종료 시각에 고해상도 `time.perf_counter()`를 일관되게 사용한다. `run.json`과 `summary.json`에 `runner_version`, `plan_runner_version`, `clock`(시계 구현·해상도)을 함께 남긴다. 공통 계획·User-Agent는 2026-10-16.2를 유지하고 nGrinder 어댑터 수정도 계획을 바꾸지 않으므로 기존 `mixed-10rps.json`을 그대로 재사용한다. 이전 결과를 수정하거나 0ms 기록에 임의 값을 더하지 않는다. [Python 3.11 공식 설명](https://docs.python.org/3.11/library/time.html#time.perf_counter)은 짧은 구간 측정에 최고 해상도 성능 카운터를 제공한다고 명시한다.

공통 `requests.csv`와 `summary.json`이 비교 기준이다. native 도구 화면의 TPS는 시작 대기·마지막 idle 구간 포함 여부가 다르고 백분위 근사 방식도 달라질 수 있다. 공통 JSON은 요청별 원본에서 nearest-rank로 계산하며 오류 응답도 지연에 포함한다. 실패·생략이 있는 실행의 지연만 낮다고 개선으로 판단하지 않는다.

## 3. 16GB: Locust 설치와 계획 준비

프로젝트 루트의 **현재 활성 venv**에서 실행한다. 32GB에 이 패키지를 설치하지 않는다. Python은 프로젝트 기준 3.11 이상을 사용한다. 프로젝트 경로·venv 생성·Playwright 설치부터 필요한 경우 [케이스 스터디 4절](PERFORMANCE_CASE_STUDY_20261016.md#4-생성기-설치와-실행-준비)을 따른다. Locust만 사용하면 Chromium은 필요 없다.

```powershell
python -m pip install -r requirements-loadtest.txt
python -m locust --version
```

검증에 사용한 Locust 2.43.4를 고정했다. 다른 버전으로 올리면 버전·의존성과 어댑터 검증을 다시 기록한다. 브라우저·Docker·WSL은 Locust 실행에 필요 없다.

```powershell
python scripts/prepare_loadtest.py --base-url http://192.168.0.78/api --briefing-date 2026-10-10 --workload mixed --rate 10 --duration 180 --output reports/performance/plans/mixed-10rps.json
```

결과의 `published_topics`, `requests=1800`, `plan_id`를 확인한다. 이미 만들어진 계획 파일은 재사용한다. 같은 출력 경로를 다시 만들면 FileExistsError로 중단한다. 새 조건은 새 파일명을 사용한다. 계획은 실제 데이터에서 실행 시 생성되며 압축본에 가짜 이슈 ID를 넣은 실행 계획을 포함하지 않았다.

## 4. 32GB: 서버 관측 시작

32GB WSL의 기존 서버 프로젝트에서 실행한다. 새 생성기 파일을 서버에 반영할 필요는 없다.

```bash
cd /home/ckstn/progcons-news-poc
python scripts/monitor_resources.py --view all --interval 5 --output logs/performance/locust-mixed-run1-server.jsonl
```

API/UI PID·DB/Redis 통계가 표시되는지 확인하고 **3분간 무부하 기록** 후 다음 명령을 16GB에서 실행한다. 이 창은 종료 후 회복까지 유지한다. 이전에 종료된 tmux 세션의 파일이 자동 갱신된다고 가정하지 않는다. Windows 작업 관리자도 함께 확인해 WSL 외부와 16GB 생성기의 CPU/RAM 여유를 기록한다.

## 5. 16GB: 첫 Locust 실행

```powershell
New-Item -ItemType Directory -Force reports/performance/locust-mixed-run1 | Out-Null
python -m locust -f scripts/locust_read_api.py --headless --host http://192.168.0.78 --users 20 --spawn-rate 20 --workload-plan reports/performance/plans/mixed-10rps.json --result-dir reports/performance/locust-mixed-run1 --csv reports/performance/locust-mixed-run1/native --csv-full-history --html reports/performance/locust-mixed-run1/native.html --stop-timeout 15
```

`--host`는 **`/api` 없는 origin**이다. 계획에 `/api`가 들어 있다. 별도 `--run-time` 없이 계획의 180초와 진행 중 요청 정리 후 자동 종료한다. 시작 전 사전 조회와 5초 대기가 추가된다. 보호용 외부 시간 제한을 넣을 때는 준비·정리 시간까지 충분히 둔다. 중간 종료하면 부분 기록과 미기록 수가 남는다. 기본 `python -m locust` 웹 UI를 켜서 사용자 수를 중간에 바꾸는 실험은 이번 비교에 포함하지 않는다. 분산/다중 process 모드는 거부한다.

정상 종료 목표는 `completed_requests=1800`, `skipped_requests=0`, `unrecorded_requests=0`, `errors={}`다. `run.json`의 시작 UTC를 서버 기록과 맞춘다. exit code 0은 계획 완료·오류 없음, 1은 HTTP/전송 오류, 2는 생략·미기록·준비 실패 등 불완전 실행이다.

종료 후 **3분 더 서버 기록을 유지한 뒤 Ctrl+C**로 모니터를 종료한다. 시험·재시험마다 `run1`을 `run2` 등으로 바꾼다. 자체 요청 CSV는 기존 파일을 덮어쓰지 않는다. Locust native 파일은 자체 정책으로 덮어쓸 수 있으므로 새 결과 폴더를 사용한다.

| 결과 | 용도 |
| --- | --- |
| `run.json` | 실제 계획 SHA·엔진 버전·시작 UTC·상한 |
| `requests.csv`, `summary.json` | 공통 비교 기준·경로별/구간별 지연·생략·오류 |
| `native-final-stats.csv` | 종료 시점 Locust 원래 집계의 최종 snapshot |
| `native*.csv`, `native.html` | native 추이·보고서; 주기적 CSV 마지막 갱신은 최종 응답보다 앞설 수 있음 |

### 5.1. 첫 실행 완료 후: 계측 보정 재시험

첫 실측 `locust-mixed-run1`은 1,800건 모두 HTTP 200, 오류·생략·취소·미기록 0이었다. 자체 CSV는 짧은 응답 139건을 0ms로 기록했고 약 15~16ms 단위로 몰렸다. Locust native 최소 지연은 약 7.9ms였다. Windows Python 3.11의 기존 계측 시계 해상도와 부합하므로 짧은 지연 비교 전에 재시험한다. Locust native 통계와 자체 통계는 측정 범위·백분위 반올림도 달라 완전히 같아야 한다는 기준은 쓰지 않는다.

16GB에는 `scripts/locust_read_api.py` 수정본만 덮어쓰면 된다. 의존성·기존 계획 JSON·32GB 서버는 그대로 둔다. 기존 명령을 실행 중이었다면 종료 후 반영한다.

32GB WSL:

```bash
cd /home/ckstn/progcons-news-poc
python scripts/monitor_resources.py --view all --interval 5 --output logs/performance/locust-mixed-run2-server.jsonl
```

3분 동안 무부하 기록 후 16GB의 활성 venv에서:

```powershell
New-Item -ItemType Directory -Force reports/performance/locust-mixed-run2 | Out-Null
python -m locust -f scripts/locust_read_api.py --headless --host http://192.168.0.78 --users 20 --spawn-rate 20 --workload-plan reports/performance/plans/mixed-10rps.json --result-dir reports/performance/locust-mixed-run2 --csv reports/performance/locust-mixed-run2/native --csv-full-history --html reports/performance/locust-mixed-run2/native.html --stop-timeout 15
```

자동 종료 후 서버 기록을 3분 더 유지하고 Ctrl+C로 종료한다. 16GB의 `locust-mixed-run2` 폴더 전체 ZIP과 32GB의 `locust-mixed-run2-server.jsonl`을 함께 확인한다. 계획은 다시 생성하지 않는다. run2의 `runner_version=2026-10-16.3`, `clock.name=perf_counter`, 원래 plan_id와 파일 SHA 일치, 요청·오류·생략 수를 먼저 확인한다. 보고된 clock 해상도는 API 시계 해상도이며 운영체제 스케줄링·네트워크의 정밀도를 보장하지 않는다.

기존 run1은 무효 처리하지 않는다. 요청·오류·서버 자원 기록은 보관하고 짧은 지연 수치에 계측 제한을 표시한다. run1 후 캐시가 예열됐으므로 run2의 지연 감소를 서버 최적화 효과로 부르지 않는다. 계측 검증 후 동일 조건 반복과 nGrinder 비교를 순서대로 진행한다.

## 6. 16GB: nGrinder 준비

Locust 결과를 확인한 뒤 진행한다. Controller·Agent 모두 **16GB Windows**에 둔다. 서버 32GB에 설치하지 않으며 Docker 없이 실행한다. 이 실험은 고정 배포본 `ngrinder-3.5.9-p1-20240613`과 **JDK 11**을 사용했다. 오래된 위키의 JDK 6/7·MaxPermSize 명령을 복사하지 않는다. 아래는 실제로 준비한 Windows 경로를 기준으로 한 재현 안내다.

1. [공식 Temurin 다운로드](https://adoptium.net/temurin/releases/?version=11)에서 Windows x64 **JDK 11**을 설치하거나 압축 해제한다. 이번 경로는 `C:\ngrinder\jdk11`이고 `bin\java.exe`가 바로 그 아래 있어야 한다. 상위 폴더가 한 번 더 중첩됐다면 실제 경로를 사용한다. 검증한 출력은 Temurin `11.0.32.1+1`이었다.
2. [공식 nGrinder 릴리스](https://github.com/naver/ngrinder/releases/tag/ngrinder-3.5.9-p1-20240613)의 `ngrinder-controller-3.5.9-p1.war`를 `C:\ngrinder`에 둔다.
3. 다음은 프로젝트 루트에서 Controller를 실행하는 예시다. WAR·state 경로에는 공백을 쓰지 않는다. Java 실행 파일은 명시적으로 선택한다.

```powershell
Get-FileHash C:\ngrinder\ngrinder-controller-3.5.9-p1.war -Algorithm SHA256
& 'C:\ngrinder\jdk11\bin\java.exe' -version
.\deploy\scripts\start_ngrinder_controller.ps1 -JavaExe 'C:\ngrinder\jdk11\bin\java.exe' -WarPath 'C:\ngrinder\ngrinder-controller-3.5.9-p1.war'
```

이 창을 유지하고 `http://127.0.0.1:8080/`에 접속한다. 최초 로그인은 공식 기본값 `admin / admin`이며 사용 전 비밀번호를 변경한다. 시작 스크립트는 `controller.host`와 웹 서버 주소를 `127.0.0.1`로 지정한다. 같은 PC의 Agent를 사용하는 구성이고 가상 어댑터 자동 선택을 피한다. 기존 state에 다른 controller.host가 있으면 중단하므로 새 StateDirectory를 지정한다. Controller 8080은 생성기 로컬 관리 화면이고 테스트 대상 Nginx 80과 다르다. 전역 Java 설정이나 32GB 방화벽을 바꾸지 않는다.

### 6.1. 서명되지 않은 PowerShell 스크립트가 차단될 때

이번 실행에서는 `start_ngrinder_controller.ps1 파일이 디지털 서명되지 않았습니다`라는 PSSecurityException이 발생했다. 이는 Java/nGrinder의 실행 로그가 나오기 전 PowerShell 단계의 실패다. 당시 사용한 정확한 해제 명령은 제공받지 않았으며 아래는 같은 증상의 재현용 해결 절차다.

프로젝트 루트에서 정책을 확인한다. 다운로드 표시 때문에 RemoteSigned가 차단하는 경우, 검토한 해당 파일 하나의 차단을 해제하고 원래 명령을 다시 실행할 수 있다.

```powershell
Get-ExecutionPolicy -List
Unblock-File -LiteralPath .\deploy\scripts\start_ngrinder_controller.ps1
```

파일 차단 해제로 해결되지 않고 조직 정책에 의해 제한되지 않은 개인 환경이면, 다음처럼 **별도 Controller 프로세스에만** 실행 정책을 지정할 수 있다. 이 명령은 기존 PowerShell/LocalMachine 정책을 영구 변경하지 않는다. 둘 중 환경에 맞는 경로를 사용하며 이미 Controller가 실행 중이면 중복 시작하지 않는다.

```powershell
powershell.exe -NoProfile -ExecutionPolicy Bypass -File .\deploy\scripts\start_ngrinder_controller.ps1 -JavaExe 'C:\ngrinder\jdk11\bin\java.exe' -WarPath 'C:\ngrinder\ngrinder-controller-3.5.9-p1.war'
```

Group Policy는 Process 정책보다 우선한다. [Microsoft 공식 실행 정책 설명](https://learn.microsoft.com/en-us/powershell/module/microsoft.powershell.core/about/about_execution_policies?view=powershell-5.1)을 기준으로 확인한다. 현재 환경은 이후 Controller 로그인과 Agent Ready까지 진행했으므로 이 해결 단계를 반복할 필요는 없다.

### 6.2. 로그인·Agent tar 압축 해제·Ready

Controller에서 로그인한 뒤 **Download Agent**로 같은 Controller의 Agent를 내려받는다. 받은 tar 또는 tar.gz 파일을 `C:\ngrinder`에 둔다. 압축 파일을 복사하는 것과 압축을 해제하는 것은 별개다. Windows PowerShell에서 파일을 확인하고, 실제 내려받은 경로를 `$agentArchive`에 지정한다. 아래 `실제다운로드파일.tar`는 그대로 실행할 이름이 아닌 교체할 자리다.

```powershell
Get-ChildItem C:\ngrinder -File -Filter '*.tar*'
$agentArchive = 'C:\ngrinder\실제다운로드파일.tar'
tar -tf $agentArchive
tar -xf $agentArchive -C C:\ngrinder
Test-Path C:\ngrinder\ngrinder-agent\run_agent.bat
```

tar 목록의 최상위 폴더를 확인한다. 다른 폴더 이름으로 풀렸으면 그 아래 실제 `run_agent.bat`를 사용한다. 이번 최종 경로는 `C:\ngrinder\ngrinder-agent\run_agent.bat`였다. 외부 프로그램으로 해제해도 이 파일이 존재하면 된다.

Controller 창을 유지하고 **별도 PowerShell**에서 실행한다.

```powershell
$env:JAVA_HOME = 'C:\ngrinder\jdk11'
$env:PATH = "$env:JAVA_HOME\bin;$env:PATH"
Set-Location C:\ngrinder\ngrinder-agent
.\run_agent.bat
```

Controller를 `127.0.0.1:8080`으로 열어 받은 Agent를 사용하고 **Agent Management에 Agent 1개가 Ready**로 보이는지 확인한다. 이 창의 JAVA_HOME/Path는 현재 Agent PowerShell에 적용된다. Controller에 명시한 Java 경로가 Agent 터미널의 Java까지 자동 변경하는 것은 아니다. Controller와 Agent는 시험 중 유지하고 Locust는 종료한 상태로 둔다. 32GB에서 Java 8이 보였거나 16GB의 JAVA_HOME이 처음 비어 있었던 출력과 최종 JDK 11 준비 결과를 구분한다.

## 7. nGrinder: 같은 계획을 올리고 실행

16GB 프로젝트에서 동일 계획 파일을 준비한다.

```powershell
New-Item -ItemType Directory -Force deploy/loadtest/resources | Out-Null
Copy-Item reports/performance/plans/mixed-10rps.json deploy/loadtest/resources/workload.json
```

Controller **Script 메뉴**에서 `performance` 작업 폴더를 만들고 `deploy/loadtest/ProgconsReadApi.groovy`를 등록한다. 웹 경로는 `performance/ProgconsReadApi.groovy`, 리소스는 **같은 웹 폴더 아래 `performance/resources/workload.json`**이다. `resources` 하위 폴더에 로컬 workload.json을 업로드하고 Save한다. 로컬 Copy-Item만 수행하면 웹 파일은 바뀌지 않는다. 인라인 내용을 임의 수정하지 말고 사용한 실제 리소스 바이트와 SHA를 보관한다. Controller 편집 과정의 줄바꿈 변환 사례는 8.2절을 따른다.

Save → **Validate Script**는 준비 단계다. 실제 소수 GET을 보낼 수 있으므로 본 측정과 분리하고 그 뒤 서버 무부하 기록을 확보한다. 로그에서 HTTP 200이 한 번 나와도 전체 계획 완료를 의미하지 않는다. 본 시험은 **Performance Test 메뉴 → 새 시험 또는 Clone → 설정 저장 → Save and Start**로 시작한다. Script 편집 화면에서 `Run now`를 찾는 작업과 구분한다.

### Validate에서 HTTP 플러그인 초기화 오류가 난 경우

2026-10-16 06:07 KST Windows/JDK 11 검증에서 `@BeforeThread`의 첫 `new HTTPRequest()`가 정적 HTTPPlugin 초기화를 일으켰다. 플러그인은 커스텀 통계를 등록하므로 worker context에서는 `registerDataLogExpression() is not supported from worker threads`로 실패한다. 이 실행은 메타데이터와 사전 조회까지만 성공하고 측정 요청은 0개였다. native Errors=0을 전체 실행 성공으로 해석하지 않는다.

nGrinder 어댑터 2026-10-16.4는 `@BeforeProcess`에서 계획 검증 직후 다음을 실행해 클래스를 초기화한다. thread별 HTTPRequest 객체는 그대로 각 worker가 생성한다.

```groovy
Class.forName("org.ngrinder.http.HTTPRequest", true, ProgconsReadApi.classLoader)
```

기존 웹 Script의 `performance/ProgconsReadApi.groovy` 내용을 수정본으로 교체하고 Save → Validate Script를 다시 실행한다. 기존 계획 JSON은 그대로 유지하며 Controller·Agent·JDK·32GB 서버를 재설치할 필요는 없다. 수정본 PROGCONS_META에는 `adapter_revision=2026-10-16.4`, `http_plugin_initialization=before-process`가 추가된다.

공식 3.5.9-p1 라이브러리와 JDK 11의 실제 GrinderRunner/HTTPPlugin/통계/계측 context로 수정 전 동일 오류를 재현했고, 수정 후 thread 초기화 및 로컬 HTTP 200을 확인했다. JUnit 보조 초기화가 비워둔 GrinderProperties만 시험용 runner에서 보충했다. Controller→Agent 전체 부하 시험을 대신하지 않으며 Windows Validate 재확인은 사용자 환경에서 수행한다. 선택 회귀 시험은 `NGRINDER_TEST_JAVA`와 `NGRINDER_TEST_LIBS`(공식 WAR에서 추출한 WEB-INF/lib) 환경변수가 있을 때 실행된다.

| 성능 시험 설정 | mixed 시작 조건 |
| --- | --- |
| Script | 등록한 `ProgconsReadApi.groovy` |
| Target Host | `192.168.0.78` |
| Agent / Processes | **1 / 1** (코드에서도 검증) |
| Threads | **20** (Locust users 상한과 맞춤) |
| Duration | **240초**; 요청 계획은 180초, 초기화·정리 여유 포함 |
| Ramp-up / 추가 sleep / 초기 sample 제외 | 비활성 또는 0; 계획 자체가 도착률을 제어 |
| Connection reset on each test run | **해제**; Show Advanced Configuration에서 확인. 기존 run1/2는 켜진 상태였다. |

32GB에서 `logs/performance/ngrinder-mixed-run1-server.jsonl`로 모니터를 새로 시작하고 3분 뒤 Save and Start한다. 종료 뒤 3분 회복 기록을 남긴다. 계획을 다 소비하면 스크립트는 HTTP를 보내지 않고 대기하며 남은 시간에 가짜 요청 표본을 만들지 않는다. native TPS에는 이 idle 시간이 포함될 수 있다.

Agent의 해당 시험 **process 로그 1개**에 `PROGCONS_META`, `PROGCONS_EVENT`, `PROGCONS_END`가 기록된다. Agent 홈의 `log/test_*` 아래 process 로그에서 이 문자열이 있는 파일을 선택한다. Controller의 해당 시험 로그 다운로드 또는 Agent 파일을 사용한다. 예시는 파일을 프로젝트 결과 폴더에 복사한 뒤 변환하는 명령이다.

```powershell
python scripts/import_ngrinder_results.py --plan reports/performance/plans/mixed-10rps.json --log reports/performance/ngrinder-mixed-run1-process.log --output-dir reports/performance/ngrinder-mixed-run1
```

변환기는 계획 SHA·각 요청 식별자·중복을 검사한다. 로그가 잘렸으면 미기록 수와 END 부재로 불완전 실행을 표시한다. 서버 오류를 생략으로 바꾸지 않는다. `requests.csv`, `summary.json`, `run.json`을 같은 Locust 파일과 비교한다. 원본 process 로그와 Controller 버전·native 보고서도 보관한다. `cancelled_requests`는 중단된 요청으로 HTTP 오류·완료 요청과 별도 집계한다. 단일 로그가 아닌 여러 Agent/process 로그를 합치면 계획이 중복되므로 거부한다.

### 7.1. 첫 mixed 결과 이후: 캐시 조건을 맞춘 재시험

첫 nGrinder 실측은 1,800건 완료했지만 Redis miss +278로, Locust run2의 miss +0과 조건이 달랐다. 서버·계획 변경 없이 캐시가 남아 있는 동안 즉시 nGrinder를 재실행하고 카운터로 실제 상태를 확인한다. Clone으로 `ngrinder-mixed-run2`를 만들고 Agent 1 / Processes 1 / Threads 20 / Duration 240초 / ramp-up 해제를 유지한다. Script revision도 HTTPPlugin 초기화 수정이 포함된 것으로 유지한다.

32GB WSL에서 새 기록을 시작한다.

```bash
cd /home/ckstn/progcons-news-poc
python scripts/monitor_resources.py --view all --interval 5 --output logs/performance/ngrinder-mixed-run2-server.jsonl
```

3분 대기 후 16GB 웹 시험 설정의 Save and Start로 실행한다. 시험 종료 후 3분을 더 관측하고 Ctrl+C로 종료한다. 해당 시험 process 로그 ZIP과 서버 JSONL을 보관한다. 예열을 위해 같은 계획을 재사용하며 JSON을 다시 생성하거나 Redis를 비우지 않는다. 시간이 오래 지나거나 다른 운영 작업이 있으면 캐시 상태가 바뀔 수 있으므로 miss 0을 가정하지 않는다. 재시험 지연 감소도 서버 코드 최적화 성과로 부르지 않는다.

### 7.2. 예열 재시험 이후: 연결 재사용 제어 시험

run2는 miss 0·1,800건 완료지만 p95 107.83ms로 첫 실행과 비슷했다. JVM 명령행에서 `-Dngrinder.connection.reset.on.each.test.run=true`를 발견했다. 이 항목은 앞선 초기 설정 안내에서 누락됐으며 Locust Session 유지와 다른 연결 조건이다. 캐시 조건만 맞춘 결과를 엔진 성능의 공정한 비교 완료로 표시하지 않는다.

16GB 완료 화면에서 Clone으로 `ngrinder-mixed-run3`를 만들고 **Show Advanced Configuration → Connection reset on each test run 체크 해제**한다. 나머지는 Agent 1 / Processes 1 / Threads 20 / Duration 4분 / ramp-up 해제 / 기존 계획과 동일 Script revision으로 유지한다. 이 제어 시험은 연결 재사용 옵션 한 가지의 효과를 확인하며 서버 코드 최적화는 아니다.

32GB WSL:

```bash
cd /home/ckstn/progcons-news-poc
python scripts/monitor_resources.py --view all --interval 5 --output logs/performance/ngrinder-mixed-run3-server.jsonl
```

3분 무부하 후 16GB에서 Save and Start, 시험 종료 후 3분 회복 기록을 유지한다. 해당 시험 로그 ZIP과 서버 JSONL을 확인한다. JVM 명령행에서 reset true 인자가 빠졌는지, plan_id·SHA가 같은지, Redis miss가 다시 0인지 대조한다. UI 해제 대신 JVM에 문자열 false를 수동 지정하지 않는다. 이 배포본은 속성의 빈 문자열 여부로 실행 경로를 선택한다.

### 7.3. mixed 기준 측정 완료

run3 process 명령행에서 reset true 옵션 제거를 확인했다. 1,800건 HTTP 200 / 오류·생략·누락 0, p95 68.63ms로 연결 초기화가 켜진 run2의 107.83ms보다 약 36% 낮아졌다. Locust run2 p95 64.60ms와 가까워졌다. Redis miss는 마지막 홈 지연 3건 구간에 +3이었고 축출 0, CPU/RSS는 시험 후 안정됐다. [실측 1.5절](PERFORMANCE_RESULTS_20261016.md)의 캐시 만료 시 동시 재조회 후보도 별도로 보관한다. 추가 mixed 재시험 없이 아래 cache-pressure 단계로 넘어간다.

## 8. 그다음 cache-pressure와 최적화 비교

mixed 실행을 확인한 뒤 새 계획을 만든다.

```powershell
python scripts/prepare_loadtest.py --base-url http://192.168.0.78/api --briefing-date 2026-10-10 --workload cache-pressure --rate 5 --duration 120 --seed 42 --output reports/performance/plans/cache-pressure-5rps.json
```

계획을 준비한 뒤 32GB WSL에서 기록한다.

```bash
cd /home/ckstn/progcons-news-poc
python scripts/monitor_resources.py --view all --interval 5 --output logs/performance/locust-pressure-run1-server.jsonl
```

3분 무부하 기록 뒤 16GB 프로젝트 루트의 활성 venv에서 실행한다.

```powershell
New-Item -ItemType Directory -Force reports/performance/locust-pressure-run1 | Out-Null
python -m locust -f scripts/locust_read_api.py --headless --host http://192.168.0.78 --users 5 --spawn-rate 5 --workload-plan reports/performance/plans/cache-pressure-5rps.json --result-dir reports/performance/locust-pressure-run1 --csv reports/performance/locust-pressure-run1/native --csv-full-history --html reports/performance/locust-pressure-run1/native.html --stop-timeout 15
```

자동 종료 후 32GB 기록을 3분 더 유지하고 Ctrl+C로 종료한다. 16GB 결과 폴더 ZIP과 계획 JSON, 32GB 서버 JSONL을 보관한다. 목표 요청은 준비 24 + 압력 240 + 회복 48 = 312건이다. 최고치가 5 RPS이므로 120초 전체 600건을 기대하지 않는다. 요청 비중과 캐시 변형이 mixed와 다르므로 mixed p95와 직접 최적화 전후 비교하지 않는다.

### 8.1. Locust pressure run1 완료

2026-10-16 07:26 KST 실행은 계획 SHA·312개 요청 ID·분류·변형·일정 검증이 일치했다. 312건 모두 HTTP 200 / 오류·생략·취소·미기록 0, 최대 in-flight 3이었다. 압력 중 다양한 키 p95 391.24ms / 기준 키 p95 114.79ms / 회복 기준 키 p95 60.62ms였다. Redis miss +192 / eviction +341, 압력 구간 API CPU 표본 평균 약 34.28% / DB 71.42%, 종료 후 회복을 확인했다. [실측 결과 3.1절](PERFORMANCE_RESULTS_20261016.md)에 경계·시계·자원 대조 한계를 포함했다. Locust를 추가 재실행하지 않고 아래 nGrinder로 진행한다.

### 8.2. nGrinder pressure 실행 및 재시도 기록

**첫 시도는 pressure 완료로 인정하지 않는다.** 2026-10-16 07:55 실행으로 받은 로그는 기존 mixed 계획 ID/SHA를 사용했고 HTTP 200 1,712건 뒤 stop/ShutdownException 5건, END 부재였다. [실측 3.2절](PERFORMANCE_RESULTS_20261016.md)을 참고한다. 다음 재시도 이름은 `ngrinder-pressure-run2`로 사용한다. 다른 시험 로그를 내려받았을 가능성도 있으므로 해당 시각의 실제 시험 이름부터 대조한다. Locust pressure나 앞선 UI/mixed 시험을 다시 실행할 필요는 없다.

16GB Windows 프로젝트 루트의 PowerShell에서 **새 계획을 생성하지 않고** 방금 사용한 원본을 복사한다.

```powershell
Copy-Item reports/performance/plans/cache-pressure-5rps.json deploy/loadtest/resources/workload.json -Force
Get-FileHash deploy/loadtest/resources/workload.json -Algorithm SHA256
```

SHA-256 예상값은 `22c3699052422af7103b7a92be4073252fc525e92c5af6efc5532b8c33998934`다. **이 명령은 로컬 파일 복사만 수행한다. Controller의 웹 저장소를 갱신하지 않는다.** Controller Script 메뉴에서 `performance/resources` 폴더의 기존 `workload.json`을 업로드한 새 파일로 교체한다. `cache-pressure-5rps.json`이라는 새 이름으로 추가하지 않는다. 스크립트는 항상 `resources/workload.json`을 읽는다. Groovy는 mixed에서 성공한 HTTPPlugin 초기화 수정본을 그대로 쓴다. 실제 선택한 Groovy가 다른 폴더에 있다면 그 폴더의 resources/workload.json을 확인한다.

08:15 Validate와 08:24 본 측정에서는 Controller 저장 후 SHA가 `eff23164a033e6065d7bf33929c4b3d2361bfa02637aea681a836291a5855cdc`였다. Windows 원본 CRLF를 LF로만 바꾼 bytes와 정확히 일치하고 파싱한 JSON 구조도 동일함을 검증했다. 이 경우 실행한 LF 파일로 결과를 변환한다. 변환기의 SHA 검사를 제거하거나 plan_id 일치만으로 모든 파일 차이를 허용하지 않는다.

본 측정 전에 다음 짧은 확인을 수행한다.

1. Controller Script에서 **실제로 실행할** `performance/resources/workload.json`을 열고 `"workload": "cache-pressure"`, `"duration_seconds": 120.0`, `"peak_offered_tps": 5.0`, plan_id `469bbcca...`를 확인한다. 기존 `mixed` / `02518f73...`이면 아직 교체되지 않았거나 다른 폴더다.
2. 같은 폴더의 `performance/ProgconsReadApi.groovy`에서 **Validate Script**를 실행한다. 새 Validate 로그의 PROGCONS_META plan_id는 `469bbccaf3b02be2ea85ad571b67434e4462b881c59aa531fb274fa44f4b1818`, plan_file_sha256은 실행한 리소스 원본과 일치해야 한다. 이 실측의 LF 변환 SHA는 앞 문단의 검증을 적용한다. 첫 PROGCONS_EVENT는 phase `warmup`, route `home-baseline`이어야 한다. 이 검증의 users_limit 1이나 END 부재는 1회 Validate의 특성이며 본 측정 312건 완료를 대신하지 않는다.
3. Validate가 이전 계획을 표시하면 본 시험을 시작하지 않는다. 파일 경로·업로드 내용·새 로그의 시각을 먼저 확인한다. 올바른 META 확인 후에만 아래 서버 무부하 기록을 시작한다.

성능 시험 화면에서 직전 시험을 **Clone**하고 다음을 저장한다. Clone 후 Script 선택을 비웠다가 `performance/ProgconsReadApi.groovy`를 다시 선택해 오른쪽 표시가 **R HEAD**인지 확인한다. 3.5.9-p1 프런트엔드의 Script 변경 동작은 SVN revision을 -1(HEAD)로 설정한다. 저장/실행 후 숫자 revision으로 고정되는 것 자체는 오류가 아니다. 재선택 때 Target Host가 바뀔 수 있으니 `.78`을 다시 확인한다. HEAD 표시만으로 새 계획 실행을 입증할 수 없으므로 실제 실행 META의 ID/SHA도 재검증한다. 이번 계획 불일치의 원인을 Clone 한 가지로 확정하지 않는다.

| 항목 | pressure run2 설정 |
| --- | --- |
| 시험 이름 | `ngrinder-pressure-run2` |
| Target Host | `192.168.0.78` |
| Agent / Processes / Threads | **1 / 1 / 5** (Vusers 합계 5) |
| 실행 방식 | **Duration 0시간 3분 0초**, Run Count 방식 아님 |
| Ramp-up / 추가 sleep / 초기 sample 제외 | 해제 또는 0 |
| Connection reset on each test run | **해제**, Show Advanced Configuration에서 확인 |

32GB WSL Ubuntu 프로젝트의 활성 venv에서 별도 기록을 시작한다.

```bash
cd /home/ckstn/progcons-news-poc
python scripts/monitor_resources.py --view all --interval 5 --output logs/performance/ngrinder-pressure-run2-server.jsonl
```

3분 무부하 기록 뒤 16GB 화면의 **Save and Start**로 실행한다. Controller·Agent 터미널은 유지하고 Locust 등 다른 부하기를 동시에 실행하지 않는다. HTTP 계획은 120초 / 312건이며 Controller 시험 시간 180초에는 준비·잔여 idle이 포함된다. 완료 후 32GB 기록을 3분 더 유지하고 Ctrl+C로 종료한다.

16GB에서는 새 `ngrinder-pressure-run2` 시험 상세 화면의 **Logs**에서 다운로드한 Agent/process 로그 ZIP, 32GB에서는 `logs/performance/ngrinder-pressure-run2-server.jsonl`을 보관한다. 이전 mixed 시험의 ZIP을 내려받지 않도록 이름·실행 시각을 확인한다. 원래 `cache-pressure-5rps.json`은 이미 보관했으므로 변경하지 않았다면 재제출하지 않아도 된다. META의 계획 ID는 `469bbccaf3b02be2ea85ad571b67434e4462b881c59aa531fb274fa44f4b1818`, 원본 SHA는 실행한 파일의 값이어야 하며 검증된 LF 변환은 앞 문단을 따른다. EVENT 312건 / END recorded_requests 312 / 오류·생략·취소·미기록 0을 확인한다. native TPS는 전체 180초 idle을 포함할 수 있으므로 peak 5 RPS 달성 여부를 native 평균값 하나로 판정하지 않는다.

이번 Locust 실행은 Redis에 다양한 키를 남기고 기존 키를 퇴출시켰다. 다음 실행의 캐시 상태가 처음과 같다고 가정하지 않는다. miss/eviction·본문 크기를 함께 비교하며 서버 설정·Redis FLUSH·용량 변경은 하지 않는다. 최적화 효과를 판단할 때는 같은 엔진의 같은 시작 상태/반복 절차가 별도로 필요하다.

최적화 전후에는 같은 엔진·같은 계획·같은 상한·같은 예열 절차·서버 조회 모드를 고정하고 한 항목만 변경한다. 캐시 용량은 최초 미스를 없애지 않으므로 최초 키 조회와 반복 조회 효과를 나눠서 평가한다. 요청 완료 수·오류·생략·응답 크기·지연과 서버 CPU/DB/Redis 변화를 함께 비교한다. 서로 다른 엔진의 native p95 숫자만으로 애플리케이션이 개선됐다고 결론내리지 않는다.

### 8.3. pressure 기준 측정 완료와 당시 다음 작업

이 절은 최적화 구현 전의 판단 기록이다. 이후 아래 9절의 0.16.54 구현·비교·진단을 완료했다. 아래 ‘현재 패키지’, ‘미수행’과 ‘다음’은 이 기준 측정 시점을 가리킨다.

2026-10-16 08:24 KST nGrinder pressure run2는 META 1 / EVENT 312 / END 1, HTTP 200 312 / 오류·생략·취소·미기록 0이었다. 다양한 키 p95 398.36ms / 기준 키 회복 p95 74.25ms, Redis miss +174 / eviction +445였다. [실측 3.3절](PERFORMANCE_RESULTS_20261016.md)에 Locust와의 비교 및 서버 관측 한계를 기록했다. 종료 후 stop 메시지는 END 뒤 idle 종료이며 중단 실패가 아니다.

설치·계측·계획·연결 옵션 검증을 위한 mixed/pressure 재실행 단계는 마무리한다. 기존 Playwright 1/2/3A와 HTTP 3B 관측 결과도 유지한다. 목표 용량·장기 안정성·세션 상태 독립성까지 합격했다는 의미는 아니다. 애플리케이션 최적화 비교는 아직 수행하지 않았다.

다음 조사 우선순위는 **홈 데이터의 공통 계산 결과를 요청 변형 간 공유할 수 있는지**다. 현재 패키지 코드에서 확인한 경로는 다음과 같다.

- `src/progcons/feed_cache.py`의 `_key()`는 top_limit과 category_limit을 키에 포함하고, `load_home_cached()`는 키가 없을 때마다 `load_home()`으로 홈 데이터를 만든다.
- `src/progcons/feed_service.py`의 `home_payload()`는 ready_only 경로에서 날짜의 게시 데이터를 `category_archive(limit_per_category=0)`으로 읽고 브리핑·요약을 구성한다. top_limit/category_limit에 따른 잘라내기는 이 공통 계산 뒤에 수행된다.
- 따라서 날짜·공개 상태·generation에 대한 공통 스냅샷을 공유하고 응답 한도별 가공을 분리하는 설계를 검토할 근거가 있다. 이는 현재 패키지 0.16.53의 정적 분석이며 실행 중 서버 0.16.52의 SQL별 시간/호출 수를 실측한 결과가 아니다. 특정 SQL 하나가 원인이라고 확정하지 않는다.

구현 전에 날짜/공개 시각·generation/TTL 무효화·manager 브리핑·category_limit·category_has_more·archive_updated_at 등 응답 계약을 보존하는 범위를 정한다. 같은 요청 계획·같은 엔진과 통제한 시작 상태에서 변경 전후 응답 및 서버 부하를 비교해야 한다. 공유 대상이 안전하게 분리되지 않으면 DB 조회/응답 생성 비용부터 계측한다. Redis 용량만 올리는 변경은 최초 키 조회 비용을 제거하지 않으므로 이번 결과만으로 우선 실행하지 않는다. 현재까지 이 설계 검토 외 코드/서버 변경은 없다.

### 8.4. 다운로드 파일이 어느 실행인지 확인

시험 상세 화면의 **Logs**에서 해당 시험 ZIP을 내려받는다. 파일명 변경이 어렵거나 같은 이름이 여러 개면 그대로 둬도 된다. 이름과 다운로드 시각보다 **압축 안의 process 로그 META 시작 시각·plan_id·EVENT·END**를 대조한다. Validate 로그와 실제 부하 process 로그도 구분한다.

Controller 기본 state는 `C:\ngrinder\state`이며 결과는 `perftest` 아래에 있다. Agent는 배포본의 홈과 실행 설정에 따라 경로가 달라지므로 `log/test_*`의 실제 위치를 확인한다. Controller 다운로드를 우선 사용하고, 로컬 파일을 찾으려면 아래처럼 최근 로그의 META를 확인한다.

```powershell
Get-ChildItem 'C:\ngrinder' -Recurse -File -Filter '*.log' -ErrorAction SilentlyContinue |
    Sort-Object LastWriteTime -Descending |
    Select-Object -First 30 |
    Select-String -SimpleMatch 'PROGCONS_META ' |
    Select-Object Path,Line |
    Format-List
```

아직 tar/ZIP 안에만 있거나 Agent 홈을 다른 위치로 지정했다면 이 검색만으로 나오지 않을 수 있다. 해당 ZIP을 별도 폴더에 풀고 그 폴더를 검색한다. 기존 파일을 덮어써서 이전 실행을 잃지 않는다.

이번 diag1은 파일명으로 추정한 10:17 로그가 아니라 내부 META가 **2026-10-16 10:44 KST**인 `DESKTOP-8IHO479--log (6).zip`이었다. 올바른 pressure 본 측정은 META 1 / EVENT 312 / END 1이고 plan_id는 `469bbcca...`다. `02518f73...`는 mixed다. 중간 종료·다른 시험·잘못된 파일은 성공 측정과 구분해 보관했다.

생성기 결과와 함께 **같은 시각의 32GB 서버 JSONL**도 보관한다. Nginx 진단 실행이면 별도 Nginx JSONL까지 필요하다. 전체 파일 목록은 [케이스 스터디 10절](PERFORMANCE_CASE_STUDY_20261016.md#10-어떤-파일을-남기고-대조했는가)에 있다.

## 검증 범위와 공식 근거

Locust 2.43.4 실제 CLI를 로컬 HTTP fixture에 연결해 정상·HTTP 503·동시 상한/늦은 슬롯 생략을 검증했다. 자체 CSV와 최종 native 집계의 요청 수를 대조했다. 공통 계획·경로 검증·nGrinder 로그 변환·부분/취소/잘린 로그와 중복 검증도 자동 테스트했다. 관련 테스트 37개와 변경 Python 파일의 Ruff 검사가 통과했다.

nGrinder는 공식 3.5.9-p1 배포본 라이브러리와 Temurin JDK 11로 Groovy 컴파일 및 공통 계획의 정상/비정상 경로 검증을 수행했다. Java 17에서는 포함 Groovy가 class version 오류를 내는 것도 확인해 시작 스크립트에서 JDK 11을 요구한다. Maven/Gradle 경고는 별도 빌드 프로젝트 지원에 대한 것이며 이번 일반 Groovy 스크립트에 해당 빌드 도구를 추가 설치할 필요는 없다. **로컬 Linux Controller loopback 기동과 JDK 11의 실제 플러그인 초기화 회귀 시험을 확인했다. Windows 11 사용자 환경에서도 Validate 성공 및 Controller→Agent→실제 서버 mixed 1,800건 HTTP 200 / 오류·생략·미기록 0을 확인했다.** [실측 결과 1.3절](PERFORMANCE_RESULTS_20261016.md)을 참고한다. Locust run2와 Redis miss 조건이 달라 첫 결과를 엔진 자체 성능의 우열로 해석하지 않는다.

- [Locust 설치](https://docs.locust.io/en/stable/installation.html), [고정 버전 API/이벤트](https://docs.locust.io/en/2.43.4/api.html), [HTTP User 동작](https://docs.locust.io/en/stable/writing-a-locustfile.html)
- [nGrinder 공식 릴리스/JDK 변경](https://github.com/naver/ngrinder/releases), [설치·Agent 다운로드](https://github.com/naver/ngrinder/wiki/Installation-Guide), [Quick Start](https://github.com/naver/ngrinder/wiki/Quick-Start)
- [새 HTTP Client](https://github.com/naver/ngrinder/wiki/The-New-nGrinder-HTTP-Client), [공식 Groovy 템플릿](https://github.com/naver/ngrinder/blob/master/ngrinder-controller/src/main/resources/script_template/basic_template_groovy.ftl)

## 9. 기준 측정 이후: 0.16.54 홈 캐시 최적화

[홈 공통 스냅샷 구현·32GB 적용·16GB 동일 계획 재측정·복구](PERFORMANCE_HOME_CACHE_OPTIMIZATION.md)를 준비했다. 위 기준값 표는 변경 전 데이터다. 현재 패키지는 0.16.54다. 실행 버전 불일치를 .pyc 제거/재시작으로 해소하고 두 /ready에서 0.16.54 확인 후 Locust OFF/ON 한 쌍을 완료했다. 양쪽 312건 모두 200, 다양한 키 p95 397.73→61.30ms였다. [실측 결과 7절](PERFORMANCE_RESULTS_20261016.md)에 CPU·Redis 사전 예열/메모리 이력·응답 크기 차이를 기록했다. 실제 DB/공유 홈 내용 비교와 nGrinder ON 재현 측정도 완료했으며 아래 9.1절에 결과를 기록했다. 부하기/공통 계획/Redis 용량을 유지하며 Locust 쌍이나 UI 단계 전체를 지금 다시 실행하지 않는다.

### 9.1. 완료한 절차: 응답 내용 확인 후 nGrinder ON 재현 측정

사용자가 대표 세 한도의 전체 필드 일치를 확인한 뒤 nGrinder ON 시험을 완료했다. META 1 / EVENT 312 / END 1, HTTP 200 312 / 오류·생략·취소·미기록 0, 다양한 키 p95 62.06ms / 압력 API 평균 6.386%였다. [실측 결과 8절](PERFORMANCE_RESULTS_20261016.md)에 자원·Redis 경계와 회복 지연 3건을 별도 기록했다. 1차 홈 캐시 최적화 검증은 완료했고 아래 명령은 이력으로 유지한다. 다음 진단은 클라이언트와 Nginx 요청/업스트림 시간의 좁은 비교이며 전체 Locust/UI 시험을 지금 다시 요구하지 않는다.

실제 Docker Nginx와 활성 로그 상속을 확인한 뒤 사용할 [진단 로그 설치·diag1 시험·파일 수집·제거 절차](PERFORMANCE_LATENCY_DIAGNOSTICS.md)를 추가했다. 옵션 설정 deploy/nginx/performance-timing.conf는 자동 활성화되지 않으며 앱 코드·compose·기존 프록시 설정은 바꾸지 않는다.

diag1 대조도 완료했다. 전체 생성기 p95 68.57ms / Nginx p95 20ms / upstream p95 20ms, 회복 최대 생성기 지연 68.57ms로 이전 지연은 미재현이다. [실측 결과 9절](PERFORMANCE_RESULTS_20261016.md)을 따른다. 1차 캐시 최적화와 진단을 마무리하고 같은 실행을 계속 반복하지 않는다. 원인이 해결됐다고 단정하지 않으며 진단 include 제거 여부는 사용자 환경에서 확인한다.

이 단계는 홈 캐시 문서의 대표 한도 전체 필드 비교가 통과한 뒤 진행한다. 코드/부하기/계획을 새로 설치하거나 업로드하지 않는다. 16GB Controller에서 성공한 ngrinder-pressure-run2를 복제해 이름을 ngrinder-pressure-snapshot1로 지정한다. performance/ProgconsReadApi.groovy와 resources/workload.json은 그대로 사용한다. Agent 1 / Process 1 / Thread 5 / Duration 180초, ramp·sleep 0, Connection Reset 비활성, Target .78을 확인한다. mixed 계획으로 바뀌지 않도록 META의 pressure 계획 ID와 LF 파일 SHA를 반드시 대조한다.

32GB 활성 venv에서 ON과 ready를 확인하고 새 generation으로 시작한다.

```bash
cd /home/ckstn/progcons-news-poc
export HOME_SHARED_SNAPSHOT_ENABLED=true
python -c "import progcons; from progcons.config import Settings; print(progcons.__version__, Settings().home_shared_snapshot_enabled)"
curl --max-time 5 -fsS -w '\n' http://127.0.0.1/api/ready
python -m progcons.cli warm-feed-cache
python scripts/monitor_resources.py --view all --interval 5 --output logs/performance/ngrinder-pressure-snapshot1-server.jsonl
```

0.16.54 / True, ready database ok, warm status warmed / warmed 1을 확인한다. 이미 ON으로 실행 중인 API/UI는 이 단계에서 다시 재시작하지 않는다. 설정이 다르면 ON으로 재시작하고 확인한 뒤 진행한다. 3분 무부하 기록 뒤 16GB Save and Start로 실행하고, Controller 시험 종료 뒤 32GB 기록을 3분 더 유지하고 Ctrl+C로 종료한다. 다른 부하기를 동시에 실행하지 않는다.

META plan_id는 `469bbccaf3b02be2ea85ad571b67434e4462b881c59aa531fb274fa44f4b1818`, plan_file_sha256은 웹 리소스 LF 기준 `eff23164a033e6065d7bf33929c4b3d2361bfa02637aea681a836291a5855cdc`다. 16GB CRLF 원본 SHA 22c369...와 줄바꿈 때문에 다른 점은 이전에 검증했다. END 1 / EVENT 312 / HTTP 200 312 / 오류·생략·취소·미기록 0을 확인한다. 보내는 파일은 16GB 새 시험의 Agent/process Logs ZIP과 32GB logs/performance/ngrinder-pressure-snapshot1-server.jsonl이다. 버전/설정/warm 출력도 남긴다. 기존 nGrinder baseline과는 초기 캐시 이력이 같지 않아 엔진 우열이나 엄밀한 OFF/ON 개선율 대신 지연/자원 패턴의 재현성을 본다.
