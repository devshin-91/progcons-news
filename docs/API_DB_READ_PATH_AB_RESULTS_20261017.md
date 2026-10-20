# API/DB 조회 경로 A/B 실측 결과 — 2026-10-17

## 1. 판정

동일한 Streamlit 화면에서 API 경유(A)와 공통 조회 함수를 직접 호출하는 경로(B)를 A1r2 → B1 → B2 → A2 순서로 비교했다. 네 실행 모두 기능·비교 조건 검사를 통과했다.

**직접 호출은 홈·상세 내부 조회 중앙값을 줄였다. 그러나 이 소규모 실험에서 화면 전체의 응답 시간 개선과 서버 CPU·메모리 절감은 확인되지 않았다.** B의 첫 홈 내부 조회 약 300ms 지연이 두 번 반복됐다. 이 초기 비용과 화면 준비 시간의 세부 구간을 계측한 뒤 최적화 대상을 결정한다.

이 결과는 SQL 최적화나 새 프론트엔드의 성능 검증 결과가 아니다. 캐시 예열 상태에서 기존 Streamlit의 조회 경로만 비교했다. 설정 기본값이나 서비스 코드를 이 분석에서 변경하지 않았다.

## 2. 환경과 비교 범위

| 구분 | 구성 |
|---|---|
| 서버 | 물리 RAM 32GB 노트북, Windows + WSL2 Ubuntu |
| 실제 자원 관측 범위 | WSL 안의 Python 프로세스 및 Docker 컨테이너; WSL MemTotal 약 15,915MiB, 논리 CPU 12개 |
| 생성기 | 별도 RAM 16GB Windows 노트북, Playwright Chromium headed |
| 외부 진입점 | Windows Wi-Fi 192.168.0.78:80 |
| WSL 주소 | 172.18.1.139:80 |
| Nginx | Docker Nginx, /api/ → FastAPI 8000, / → Streamlit 8501 |
| 공통 데이터 계층 | PostgreSQL + Redis, 공유 홈 스냅샷 활성화 |
| 애플리케이션 | 0.16.55 |
| 브라우저 실행기 | 2026-10-16.2 |
| 대상 날짜 | 2026-10-10 |
| 공통 부하 | growth, seed 42, users 5, visits 12, timeline 180초 |
| 준비 | 각 실행 전 warm-feed-cache 및 홈·해당 날짜 전체 132개 상세 응답 동일성 검사 |
| 실행 전환 | API 프로세스는 유지하고 UI 프로세스는 매번 재시작 |
| 워크로드 SHA256 | 619521bf4c298b25e7744d637a56827bd7c85c14587b04abdae64133196df3b9 |

`users=5`는 생성기 컨텍스트 상한이다. 실제 최대 활성 컨텍스트는 네 실행 모두 4개였다. 실제 WebSocket 연결 개수 또는 최대 서비스 수용량을 뜻하지 않는다.

```mermaid
flowchart TD
    G["16GB: Playwright 브라우저"] --> W["32GB Windows: 포트 전달 80"]
    W --> N["WSL: Nginx 80"]
    N --> U["Streamlit 8501"]
    U -->|"A: HTTP"| A["FastAPI 8000"]
    A --> S["공통 조회 함수"]
    U -->|"B: 직접 호출"| S
    S --> R["Redis 캐시"]
    S -->|"캐시 미사용·미스·오류 시"| D["PostgreSQL"]
```

공통 조회 함수는 별도 서버가 아니라 호출한 프로세스 안에서 실행되는 코드다. B도 캐시를 먼저 조회하므로 매번 DB SQL을 실행하는 구조가 아니다. 향후 별도 프론트엔드에는 API가 여전히 필요하다. 이번 실험은 각 조회별 혼합 경로 정책이나 신규 프론트엔드의 우열을 검증하지 않았다.

## 3. 통신 장애와 복구 기록

재부팅 후 16GB의 curl과 Playwright가 타임아웃했고, Playwright의 현재 URL은 about:blank로 남았다. 실제 이동 대상은 정상 서버 URL이었다. 브라우저가 about:blank에 부하를 준 것이 아니다.

32GB에서 확인한 상태:

- Wi-Fi 및 WSL 주소는 각각 192.168.0.78 / 172.18.1.139로 유지됐다.
- Windows → WSL 172.18.1.139:80 연결은 성공했다.
- IP Helper 서비스는 Running / Automatic이었다.
- portproxy 설정 목록에는 LAN 80번 규칙이 있었으나 실제 수신 목록에는 127.0.0.1:80과 ::1:80만 있었다.
- Windows → 자신의 LAN 주소 192.168.0.78:80 연결도 실패했다.

관리자 PowerShell에서 해당 80번 규칙만 삭제·재등록했다.

```powershell
netsh interface portproxy delete v4tov4 listenaddress=192.168.0.78 listenport=80
netsh interface portproxy add v4tov4 listenaddress=192.168.0.78 listenport=80 connectaddress=172.18.1.139 connectport=80 protocol=tcp
Get-NetTCPConnection -State Listen -LocalPort 80
Test-NetConnection 192.168.0.78 -Port 80
```

이후 LAN 주소의 수신 대기가 생성되고 Windows 및 16GB에서 API ready와 UI health 모두 HTTP 200으로 응답했다. SSH 22번 규칙은 유지했다. Wi-Fi 프로필은 Public이었으나 이번 복구에 방화벽 변경은 필요하지 않았다. 규칙이 실제 수신에 반영되지 않았던 더 근본적인 원인은 이 기록으로 확정하지 않았다. 이후 재부팅 때는 주소·규칙·실제 수신·양쪽 HTTP 응답을 순서대로 확인한다.

## 4. 유효성 및 측정 구간

| 실행 | 경로 | 시작 KST (2026-10-17) | 종료 KST | 경과 | 방문/동작 | 관측 UI 조회 |
|---|---|---|---|---:|---|---:|
| A1r2 | API | 00:15:17.635 | 00:18:38.285 | 200.65초 | 12/18 모두 성공 | 홈 15 + 상세 5 |
| B1 | 직접 | 00:36:55.319 | 00:40:15.909 | 200.59초 | 12/18 모두 성공 | 홈 15 + 상세 5 |
| B2 | 직접 | 00:51:41.465 | 00:55:02.005 | 200.54초 | 12/18 모두 성공 | 홈 15 + 상세 5 |
| A2 | API | 01:06:22.467 | 01:09:42.597 | 200.13초 | 12/18 모두 성공 | 홈 15 + 상세 5 |

- 총 48방문, 72브라우저 동작, UI 내부 조회 80건. 오류·방문 생략·취소·상세 생략은 모두 0이다.
- 브라우저 동작은 홈 12·메뉴 3·상세 3건씩이다. UI 조회 추적은 rerun 등을 포함하므로 브라우저 동작과 1:1 대응하지 않는다.
- A의 UI 조회 40건은 API 조회 40건과 각각 유일한 trace_id로 연결됐다. B의 UI 조회 40건은 모두 transport=local이었다.
- `compare_ui_transport.py`로 A1r2/B1, A2/B2, A1r2/B2, A2/B1을 비교했고 모두 eligible_for_comparison=true, issues=[]였다. 워크로드·실제 방문/persona/action/URL·계획·오류·버전·백엔드 설정·SQL 계측을 검사했다.
- 네 parity 보고서 모두 홈 1 + 상세 132개가 API/직접 호출 사이에서 일치했다. 해당 133개 정규화 응답 해시는 네 실행 사이에서도 모두 같았다.
- 정규화 해시는 응답 동일성 증거이며 전체 DB 상태나 캐시의 완전한 동일성을 증명하지 않는다.
- 연결 장애로 실패한 이전 A1은 성능 기준에서 제외했다. 파일은 보관하며 A1r2와 혼합하지 않는다.

## 5. 브라우저에서 본 응답 시간

단위 ms. 화면 동작 완료 지표로, 순수 HTTP 지연이나 API 내부 처리 시간과 다르다.

| 실행 | 전체 p50 | 전체 p95 | 홈 p50 | 홈 p95 | 메뉴 p95 | 상세 p50 | 상세 p95 |
|---|---:|---:|---:|---:|---:|---:|---:|
| A1r2 | 1369.51 | 2088.48 | 1440.94 | 2088.48 | 1063.27 | 1013.92 | 1681.26 |
| B1 | 1339.15 | 2436.28 | 1445.68 | 2436.28 | 1074.95 | 803.42 | 1011.41 |
| B2 | 1354.30 | 2207.43 | 1399.84 | 2207.43 | 1043.18 | 990.42 | 1783.65 |
| A2 | 1350.43 | 1981.95 | 1387.12 | 1981.95 | 1066.97 | 765.57 | 1633.46 |

홈은 실행당 12건, 메뉴·상세는 각각 3건이다. 작은 표본에서 p95/p99는 최대값과 같아질 수 있다. p95 변화만으로 통계적 유의성이나 서비스 처리 한계를 주장하지 않는다.

### A/B 각 2회 원시 동작을 합친 기술통계

두 실행의 p95를 평균한 값이 아니라 원시 동작을 합쳐 계산했다. 독립 반복 실험의 수는 조건당 2회이며, 아래 동작 수를 독립 실험 횟수로 취급하지 않는다.

| 지표 | A (36동작) | B (36동작) | 해석 |
|---|---:|---:|---|
| 전체 평균 | 1348.88 | 1363.00 | B가 약 1.05% 느림; 화면 평균 개선 없음 |
| 전체 p50 | 1369.51 | 1354.13 | 차이가 작음 |
| 전체 p95 | 1981.95 | 2207.43 | B가 약 11.38% 느림; 표본이 적음 |
| 홈 평균 (각24건) | 1508.05 | 1536.23 | 홈 평균 개선 없음 |
| 상세 평균 (각6건) | 1089.76 | 1038.49 | 소폭 감소했으나 실행별 변동 큼 |

B1의 상세 p95 개선 39.84%는 B2에서 반복되지 않았다. B2는 A1r2보다 상세 p95가 6.09% 느렸고 A2보다 9.19% 느렸다. 따라서 상세 화면 성능의 확정 개선율로 인용하지 않는다.

## 6. UI 내부 조회와 SQL

단위 ms. A의 UI span은 HTTP 요청·응답 수신·JSON 읽기를 포함하고, A의 API span은 API 내부 공통 조회 함수 실행을 측정한다. B의 UI span은 로컬 백엔드 접근·초기화 및 직접 조회를 포함한다. 서버 초기화·직렬화·렌더링·네트워크 등 개별 구간을 이 추적으로 모두 분해할 수는 없다.

| 실행 | 홈 건수 | 홈 평균 | 홈 중앙값 | 첫 홈 조회 | 상세 건수 | 상세 평균 | 상세 중앙값 |
|---|---:|---:|---:|---:|---:|---:|---:|
| A1r2 | 15 | 26.4682 | 23.6403 | 66.4840 | 5 | 4.9195 | 4.9260 |
| B1 | 15 | 28.6254 | 9.9571 | 286.7418 | 5 | 2.2448 | 2.0204 |
| B2 | 15 | 29.8199 | 10.0453 | 308.7077 | 5 | 2.2880 | 2.4576 |
| A2 | 15 | 30.1907 | 23.0406 | 67.9459 | 5 | 5.7418 | 4.8572 |

| 각 2회를 합친 UI 내부 지표 | A | B |
|---|---:|---:|
| 홈 중앙값 (각30건) | 23.2374 | 9.9571 |
| 홈 평균 (각30건) | 28.3294 | 29.2227 |
| 상세 중앙값 (각10건) | 4.8691 | 2.0204 |
| 상세 평균 (각10건) | 5.3306 | 2.2664 |

홈 내부 조회 중앙값은 약 57.2%, 상세 중앙값은 약 58.5% 감소했다. 이는 이번 데이터의 기술통계이며, 화면 전체의 개선율이 아니다. B의 첫 홈 지연을 포함하면 홈 평균은 오히려 약간 증가한다. 첫 요청을 임의로 제외하지 않았다.

API 프로세스 PID 45375는 네 실험 내내 유지됐다. 반면 UI는 실행마다 새 프로세스였다. 따라서 서버 프로세스 재시작 후 로컬 조회 초기 비용이 B의 첫 요청에 포함되는 조건이다. DB/Redis 데이터를 예열한 것과 새 UI 프로세스의 모듈·엔진·연결 준비를 예열한 것은 구분해야 한다. 약 300ms 중 초기화의 정확한 기여도는 아직 계측하지 않았다.

A는 연결된 API span에서, B는 로컬 UI span에서 SQL 계측이 활성화돼 있었다. 해당 80개 조회 span 전체에서 관측 SQL 실행·오류는 0이었다. 이 결과는 계측된 조회 범위에 한정되며 서버 전체의 SQL 실행이 0이었다는 의미가 아니다. SQL 실행 시간 지표는 cursor 실행을 대상으로 하며 ORM 변환·fetch·pool 대기를 모두 포함하지 않는다.

## 7. 서버 자원 및 시간 대조

클라이언트의 started_at_utc부터 elapsed_seconds만큼을 부하 구간으로 잡고, 서버 JSONL의 timestamp_utc를 맞춰 분류했다. 서버 샘플에는 CPU 측정 구간과 Docker 조회 시간이 포함되므로 경계 및 짧은 피크에는 오차가 있다. 평균 CPU는 구간 내 유효 샘플의 산술평균이다.

| 부하 중 | A1r2 | B1 | B2 | A2 |
|---|---:|---:|---:|---:|
| FastAPI 평균 CPU % | 0.238 | 0.129 | 0.131 | 0.258 |
| Streamlit 평균 CPU % | 5.957 | 5.915 | 5.932 | 5.601 |
| Streamlit 관측 최대 CPU % | 28.75 | 32.13 | 26.85 | 41.78 |
| FastAPI 최대 RSS MiB | 121.63 | 121.68 | 121.52 | 121.72 |
| Streamlit 최대 RSS MiB | 211.20 | 232.37 | 225.02 | 207.25 |
| PostgreSQL 평균 CPU % | 1.006 | 1.317 | 1.379 | 0.313 |
| Redis 평균 CPU % | 0.816 | 0.510 | 0.788 | 0.639 |
| Redis 전역 hit 증가 | 40 | 40 | 40 | 40 |
| Redis 전역 miss 증가 | 0 | 0 | 0 | 0 |
| Redis eviction 증가 | 0 | 0 | 0 | 0 |
| 스왑 사용 MiB | 0 | 0 | 0 | 0 |

Python CPU 100%는 논리 코어 하나 기준이다. WSL의 논리 CPU 12개 전체 사용률 100%를 뜻하지 않는다. 컨테이너 CPU는 Docker 보고값이다.

| 기록 범위 KST | A1r2 | B1 | B2 | A2 |
|---|---|---|---|---|
| 서버 기록 시작 | 00:11:48.538 | 00:32:53.907 | 00:47:53.670 | 01:03:13.275 |
| 서버 기록 종료 | 00:21:18.510 | 00:43:27.901 | 00:58:06.015 | 01:12:15.863 |
| 부하 전/중/후 샘플 | 25/23/20 | 29/24/23 | 27/24/22 | 23/24/18 |
| 종료 후 Streamlit 평균 CPU % | 0.334 | 0.330 | 0.333 | 0.317 |

모든 실험에서 종료 후 CPU는 평상 수준으로 회복됐다. RSS는 각 실행의 증가한 수준에 머물렀다. B의 RSS가 A보다 낮아지는 증거는 없고, 한 실행 안의 메모리 유지로 누수라고 단정할 수도 없다.

--interval 5는 요청 간격이며 Docker 조회 등으로 실제 관측 간격은 약 8~9초였다. 순간 최대값을 완전히 관측한 데이터가 아니다. A1r2/A2의 회복 기록은 각각 약 160/153초로 목표 180초보다 짧지만 CPU 회복은 확인된다. 이 때문에 부하 측정 구간을 폐기하지는 않는다. Redis counters는 전역이며 control key와 모니터링 등 다른 클라이언트 영향이 포함된다. 메모리·네트워크 I/O 수치는 컨테이너/WSL 관측값이며 물리 32GB 노트북 전체 소비를 나타내지 않는다.

## 8. 재현 절차와 양쪽 역할

### 32GB WSL: 공통 준비

```bash
cd /home/ckstn/progcons-news-poc
source venv/bin/activate
mkdir -p logs/performance reports/performance
export HOME_SHARED_SNAPSHOT_ENABLED=true
export PROGCONS_API_URL=http://127.0.0.1:8000
export PROGCONS_READ_TRACE_FILE="$PWD/logs/performance/api-db-ab-reads.jsonl"
export PROGCONS_READ_TRACE_RUN=api-observer
python -m progcons.cli background start api --host 0.0.0.0 --root-path /api
```

API가 이미 해당 설정으로 동작 중이면 중복 기동하지 않는다. 처음 계측 설정을 적용할 때는 API를 재시작해야 하며, 이후 이 실험 세트 중에는 API를 유지한다. 셸 환경변수 변경은 이미 실행 중인 프로세스에 반영되지 않는다.

### 각 실행의 UI 준비

아래 A1r2를 B1/B2/A2로 치환하고, FORCE_API만 A=true, B=false로 맞춘다. API URL·공유 캐시·날짜·데이터·시나리오 설정은 유지한다.

```bash
python -m progcons.cli background stop ui
export PROGCONS_UI_FORCE_API=true
export PROGCONS_READ_TRACE_RUN=A1r2
python -m progcons.cli warm-feed-cache
python scripts/check_ui_transport.py \
  --api-url http://127.0.0.1:8000 --briefing-date 2026-10-10 --all-pages \
  --output-json reports/performance/api-db-A1r2-parity.json \
  > reports/performance/api-db-A1r2-parity-console.txt
```

parity의 equal=true를 확인한 뒤 UI를 시작한다. 이번 checked_pages는 132였다.

```bash
python -m progcons.cli background start ui \
  --server.address=0.0.0.0 --server.headless=true
curl --retry 10 --retry-connrefused --retry-delay 1 --max-time 5 \
  -fsS -w '\n' http://127.0.0.1/_stcore/health
```

### 32GB WSL: 별도 터미널에서 기록

```bash
cd /home/ckstn/progcons-news-poc
source venv/bin/activate
python scripts/monitor_resources.py --view all --interval 5 \
  --output logs/performance/api-db-A1r2-server.jsonl
```

무부하로 3분 기록한 뒤 16GB에서 실행하고, 실행 종료 후 3분을 목표로 기록을 계속한 뒤 Ctrl+C로 모니터만 종료한다.

### 16GB PowerShell: 브라우저 부하

```powershell
Set-Location C:\Users\ckstn\Music\progcons-news-poc-2\progcons-news-poc
.\venv\Scripts\python.exe scripts/bench_streamlit_ui.py `
  --base-url http://192.168.0.78/ `
  --briefing-date 2026-10-10 `
  --scenario growth --headed `
  --users 5 --visits 12 --timeline-seconds 180 --seed 42 `
  --run-label A1r2 `
  --output-dir reports/performance/api-db-A1r2
```

실제 URL·방문 동작이 같아야 비교할 수 있다. run-label은 서버 모드를 변경하지 않는다. 기존 출력 경로는 덮어쓰지 않고 새 실행 이름을 사용한다. 실험 중 수동 브라우저 세션이나 다른 부하 발생기를 동시에 실행하지 않는다.

| 노트북 | 수집 경로 | 의미 |
|---|---|---|
| 16GB | reports/performance/api-db-실행이름/ | ui-summary.json, ui-events.csv, ui-visits.csv, scenario-plan.json |
| 32GB | reports/performance/api-db-실행이름-parity.json | API/직접 조회 응답 동일성 |
| 32GB | logs/performance/api-db-실행이름-server.jsonl | CPU·RSS·컨테이너·Redis 기록 |
| 32GB | logs/performance/api-db-ab-reads.jsonl | 실행 태그별 누적 조회·SQL 추적 |

## 9. 원본과 분석 방법

입력은 api-db-A1r2/B1/B2/A2.zip, 각 실행의 -parity.json 및 -server.jsonl, 최종 누적 api-db-ab-reads(3).jsonl이다. 괄호 번호는 다운로드 때 붙은 이름이며 서버의 원래 추적 파일명은 api-db-ab-reads.jsonl이다. 이전 (1)/(2) 파일을 최종 누적 파일과 합쳐 중복 집계하지 않았다.

각 UI 조회는 source=ui 및 run_id로 선택했다. A의 backend 통계는 해당 UI span의 trace_id와 유일하게 대응하는 API span만 선택했다. 준비 단계 parity·과거 실패 A1·다른 실행의 조회를 섞지 않았다. 서로 다른 작업에 같은 추적 파일을 사용하는 경우에도 이 구분을 지켜야 한다.

지연 p50/p95/p99는 오름차순 표본에서 ceil(n×p/100)번째를 선택하는 nearest-rank 방식이다. 브라우저 지연은 실행기의 perf_counter 측정값을 사용했다. 시간 구간 대조는 양쪽 UTC 기록에 의존하며 NTP 오차를 별도로 측정하지 않았다. 추적에서 첫 동작 시각과 서버 조회 시각은 일관된 순서로 대응했다.

이 문서는 업로드 원본을 수정하지 않고 분석했다. 코드 수정·새 배포 압축본은 포함하지 않는다.

## 10. 다음 작업과 적용 판단

1. 이 결과를 소규모·예열 상태 기준 측정으로 보관한다. 실험 A/B 각2회만으로 통계적 유의성·높은 동시접속 처리량·운영 비용 감소를 주장하지 않는다.
2. B 첫 요청을 모듈 로딩, LocalBackend 생성, 설정/엔진 준비, Redis 연결, 캐시 읽기/JSON 처리로 나눠 계측한다. 현재 약300ms를 특정 라이브러리나 DB 병목에 귀속하지 않는다.
3. 별도 실험으로 프로세스 최초 요청과 예열 후 반복 요청을 구분하고, UI의 Python 실행·렌더 준비·브라우저 완료 시간을 분리한다. 최초 요청을 제외한다면 제외 정책과 최초 요청 결과를 별도로 공개한다.
4. 그 계측을 근거로 초기화 재사용·시작 시 예열 등 변경 하나를 적용한 뒤, 같은 방문 계획으로 전후를 비교한다. 지금 실험 중간의 코드를 바꿔 기존 A/B와 혼합하지 않는다.
5. SQL 또는 캐시 미스 부하 최적화는 별도 조건으로 검증한다. 현재 SQL0건 실험은 쿼리 개선 증거가 아니다.
6. 새 프론트엔드 A/B는 이 결과와 별도 단계로 진행한다. 신규 프론트엔드는 API를 사용하며, 서버 내부 직접 호출이 빠르다는 이유만으로 브라우저가 DB에 직접 연결하도록 설계하지 않는다.

현재 단계의 판단은 **조회 경로 직접 호출은 가능하고 평상시 내부 호출 시간을 줄이지만, 이를 화면·자원 최적화의 확정 성공으로 적용할 근거는 부족하다**이다. 서버 기본 조회 정책은 이 결과만으로 변경하지 않는다.
