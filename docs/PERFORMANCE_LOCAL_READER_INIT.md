> **완료된 절차의 기록:** 기능 점검과 탐색 ABBA까지 완료했습니다. 현재 상태는 [종합 기록](PERFORMANCE_END_TO_END_20261017.md), 지금 적용은 [0.16.62 안내](OPTIMIZATION_APPLY_0_16_62.md)를 따릅니다. 아래 “미측정·다음 작업·기본 OFF”는 해당 시점의 설명입니다.

# 첫 직접 조회의 초기화 최적화 — 0.16.56

> 2026-10-17 최종 갱신: 0.16.56의 initA1r4→initB1→initB2→initA2 측정을 완료했다. [최종 결과](LOCAL_READER_INIT_ABBA_RESULTS_20261017.md)와 [현재 0.16.57 코드·.env 적용 안내](OPTIMIZATION_APPLY_0_16_57.md)를 먼저 읽는다. 아래는 실험 설계와 재현 기록이며 완료한 시험의 재실행 지시가 아니다. 사전 조회 수는 누적 기록이므로 기다려서 감소하지 않는다. Slimjet 활성 앱 탭을 종료한 뒤 유효 측정을 확보했다.

## 1. 무엇을 검증하는가

[0.16.55 실제 조회 경로 비교](API_DB_READ_PATH_AB_RESULTS_20261017.md)에서 직접 호출의 홈 중앙값은 약10ms였으나 UI 재시작 후 첫 홈 조회는 287/309ms였다. 이번에는 **API/직접 호출 전환을 고정하고 로컬 초기화 방식만** 비교한다.

| 항목 | A: 기존 준비 방식 | B: 지연 준비 |
|---|---|---|
| PROGCONS_UI_FORCE_API | false | false |
| PROGCONS_LOCAL_BACKEND_LAZY | false | true |
| 첫 조회의 DB 모델·엔진·로더 | 미리 준비 | 캐시가 적중하면 준비하지 않음 |
| 캐시 미스 / Redis 장애 | 기존 DB 조회 | 그 시점에 엔진·로더 준비 후 같은 DB 조회 |
| DB/Redis·조회 함수·데이터 | 동일 | 동일 |
| UI 화면·시나리오·초기화 시점 | 매번 UI 재시작 | 매번 UI 재시작 |

실험 당시 0.16.56의 기본값은 **false**였다. 실제 노트북 검증을 완료한 0.16.57은 코드 기본값과 운영 .env의 지연 초기화를 **true**로 적용한다. 지연 방식도 권한/명시적 DB 설정 검사를 즉시 수행한다. DB 준비 실패는 캐시하지 않고 다음 요청에서 재시도한다. 여러 세션이 동시에 첫 미스를 내더라도 한 프로세스에서 엔진을 한 번 생성한다.

임의로 오류를 무시하거나 DB를 제거한 것이 아니다. 캐시 키·세대·TTL·JSON 응답·게시 무효화·DB 스키마·LLM 정책은 그대로 사용한다. 캐시 미스에서 DB 엔진 준비 비용은 필요하므로 남는다. 외부 프론트엔드의 DB 직접 연결을 도입한 변경도 아니다.

## 2. 구현과 계측

- LocalBackend는 ReaderSessionFactory를 보유한다. 지연 옵션이 true이면 실제 sessionmaker와 엔진은 사용 시 생성한다.
- feed_cache는 DB 조회가 필요할 때만 presentation_service를 가져온다. 캐시 적중 경로에서 ORM 모델·조회 로더를 준비하지 않는다.
- false는 모델·엔진·로더를 첫 조회 안에서 준비하는 비교 기준을 유지한다. 같은 0.16.56의 OFF/ON을 비교하며 이전 0.16.55 수치를 새 조건과 직접 혼합하지 않는다.
- 기존 조회 JSONL 한 행에 stages를 추가했다. backend_open, local_settings, db_import, engine_build, loader_import, cache_import, cache_read, redis_client, redis_generation, redis_get, cache_decode, database_load를 기록한다. 호출되지 않은 단계는 없다.
- 단계는 중첩된 **포함 시간**이다. backend_open과 그 내부 db_import를 더하면 중복 집계가 된다.
- trace의 local_backend_lazy는 실제 LocalBackend 설정으로 확인한다. engine_initialized는 해당 읽기에서 엔진이 준비됐는지를 기록한다. 캐시 적중/엔진 미생성도 SQL 관측이 유효하며, 지연 팩토리는 세션/엔진을 반환하기 전에 SQL 계측을 연결한다.
- SQL 문장·매개변수·기사 내용·DB URL·비밀번호는 기록하지 않는다. 추적 경로가 비어 있으면 구간 계측도 비활성이다.
- 비교 도구의 --experiment local-init는 양쪽 transport=local, A의 옵션=false, B의 옵션=true, 단계 계측, 동일 워크로드·실제 URL·버전·내용 설정·오류·SQL 관측을 검사한다. 기존 --experiment transport와 구분한다.

## 3. 이 환경에서 수행한 검증

실제 두 노트북의 OFF/ON 검증을 완료했다. [실측 결과](LOCAL_READER_INIT_ABBA_RESULTS_20261017.md)와 구분해 아래는 구현 환경의 합성 검증 기록을 보존한다.

```bash
python scripts/profile_local_reader.py --pairs 3 \
  --output-json reports/performance/reader-init-synthetic.json
```

각 실행은 새 Python 프로세스이며 Streamlit에서 이미 가져오는 UI 모듈은 측정 전에 로드한다. 약960KiB의 동일 합성 스냅샷을 메모리 Redis 대역으로 읽는다. 실제 Redis/DB/브라우저와 네트워크에는 접근하지 않는다. DB 주소는 합성 프로세스 안에서 sqlite:///:memory:로 바꾼다. 이 검증은 실제 서버 속도나 화면 개선을 보장하지 않는다.

| 합성 신규 프로세스 3회씩 | OFF | ON |
|---|---:|---:|
| 첫 조회 중앙값 | 179.03ms | 5.97ms |
| 엔진 생성 프로세스 | 3/3 | 0/3 |
| ORM 모델 로딩 프로세스 | 3/3 | 0/3 |
| 관측 SQL 실행 | 0 | 0 |
| 정규화 응답 | 모두 동일 | 모두 동일 |

원본은 [validation/local-reader-synthetic-0.16.56.json](validation/local-reader-synthetic-0.16.56.json)에 포함했다. 타이밍은 환경 의존적이다. 테스트는 캐시 적중 시 DB 엔진 미생성, 홈/상세/의견/프레이밍 응답, 캐시 미스·Redis 장애의 실제 SQLite fallback 및 SQL 계측, 첫 생성의 동시성·실패 후 재시도, 기존 API 동일성·Streamlit 화면·비교 거절 조건을 검증한다. Playwright 브라우저 실행은 실제 16GB에서 별도로 한다.

검증 결과: 변경 관련 110개 테스트 통과, 이어 전체 테스트 526개 통과·선택 의존성 등에 따른 5개 건너뜀, 변경 Python 파일 Ruff 통과. 적용 도구도 임시 0.16.55 사본에서 잘못된 ZIP 거절·선택 교체·재적용 생략·.pyc 제거·수정된 파일의 롤백 거절·정상 롤백·교체 중 오류 복구를 확인했고 .env/data/logs/venv 보존을 확인했다. 이는 구현 환경의 회귀 검증이며 사용자 노트북의 실제 부하 측정을 대체하지 않는다.

## 4. 현재 적용과 과거 재현 절차의 구분

현재 배포는 **0.16.57**이다. [32GB 적용·기존 .env 병합·재시작·복귀](OPTIMIZATION_APPLY_0_16_57.md)를 따른다. 16GB 부하기는 그대로 사용한다. 다음 5~7절은 0.16.56에서 수행한 실험 재현 기록이며, 이미 완료한 라벨을 재사용하지 않는다.

## 5. 첫 A1: 32GB에서 준비

이번 실행 라벨은 initA1, 파일 이름은 reader-init-A1로 구분한다. 이전 api-db-A1과 별도 실험이다.

```bash
export PROGCONS_UI_FORCE_API=false
export PROGCONS_LOCAL_BACKEND_LAZY=false
export PROGCONS_READ_TRACE_RUN=initA1
python -m progcons.cli background stop ui
python -m progcons.cli warm-feed-cache
python scripts/check_ui_transport.py \
  --api-url http://127.0.0.1:8000 --briefing-date 2026-10-10 --all-pages \
  --output-json reports/performance/reader-init-A1-parity.json \
  > reports/performance/reader-init-A1-parity-console.txt
python -c 'import json; d=json.load(open("reports/performance/reader-init-A1-parity.json")); print("equal:", d["equal"]); print("checked_pages:", d["checked_pages"])'
```

equal=true를 확인한 뒤 같은 터미널에서 시작한다.

시작 전에 양쪽 노트북에서 이 앱을 열어둔 기존 브라우저 탭·창을 닫는다. localhost/127.0.0.1/LAN 주소로 연 탭도 포함한다. UI를 재시작해도 기존 브라우저 탭이 재접속하면 첫 조회가 미리 실행될 수 있다.

```bash
python -m progcons.cli background start ui \
  --server.address=0.0.0.0 --server.headless=true
curl --retry 10 --retry-connrefused --retry-delay 1 --max-time 5 \
  -fsS -w '\n' http://127.0.0.1/_stcore/health
```

별도 32GB WSL 터미널에서 모니터를 시작한다.

```bash
cd /home/ckstn/progcons-news-poc
source venv/bin/activate
python scripts/monitor_resources.py --view all --interval 5 \
  --output logs/performance/reader-init-A1-server.jsonl
```

무부하로 3분 기록한다. 이 시간은 CPU/RSS 등의 부하 전 기준을 확보하기 위한 것이다. 조회 수가 감소하거나 0으로 돌아오기를 기다리는 시간이 아니다. health 외의 UI 조회는 16GB 시험 때까지 하지 않는다.

### 사전 UI 조회 수의 정확한 의미

- 아래 값은 JSONL 전체에서 source=ui이고 지정한 run_id와 일치하는 행의 **누적 개수**다. 현재 접속자 수·초당 요청 수·대기열 길이가 아니다.
- 같은 로그·라벨을 사용하면 기록이 지워지지 않는 한 감소하지 않는다. UI를 재시작하거나 브라우저를 닫아도 과거 누적값은 남는다.
- 새 실행 라벨을 지정한 UI에서 부하기를 시작하기 전에 UI 조회가 없으면 0이며, 모니터를 켜도 0을 유지한다. monitor_resources.py는 UI 홈 조회를 실행하지 않는다. 사용자가 모니터 시작 직후 반복 확인했을 때도 0으로 유지됨을 확인했다.
- 증가하면 해당 라벨로 실행 중인 UI가 실제 조회를 처리했다는 뜻이다. 접속 중인 앱 탭의 자동 갱신 등을 확인한다. 이미 증가한 수치를 계속 확인하며 0을 기다리지 않는다.
- 부하기 시작 후에는 증가하는 것이 정상이다. 이때 0 여부를 사전 조건으로 적용하지 않는다.

모니터의 무부하 기록이 끝난 뒤, 부하기 실행 전에 한 번 확인한다. 예시 라벨 initA1은 실제로 새로 준비한 실행 라벨로 바꿔야 한다. 이미 사용한 라벨로 0을 기대하지 않는다.

```bash
python - <<'PY'
import json
from pathlib import Path

run_id = "initA1"  # UI를 시작할 때 지정한 새 라벨과 정확히 일치시킨다.
p = Path("/home/ckstn/progcons-news-poc/logs/performance/reader-init-ab-reads.jsonl")
rows = [json.loads(line) for line in p.read_text().splitlines() if line.strip()] if p.exists() else []
count = sum(r.get("source") == "ui" and r.get("run_id") == run_id for r in rows)
print("실행 이름:", run_id, "누적 UI 조회 수:", count)
PY
```

이 확인은 32GB의 기존 준비 터미널 또는 새 WSL 터미널에서 가능하며 로그 파일만 읽는다. 명령 자체가 앱 조회를 발생시키지 않는다. 모니터 터미널은 그대로 유지한다. 0이면 16GB 부하기를 시작한다. 양수면 먼저 실행 중인 UI의 PID·최근 trace의 PID/run_id·Windows TCP 연결을 대조한다. 원인을 제거한 후 새 라벨로 UI를 재시작하고 준비 절차를 다시 적용한다.

### 실제 확인한 활성 탭 사례와 유효 기준 측정

2026-10-17 02:26~02:28 KST에 새 UI PID 159219 / initA1r3에서도 1분 간격 홈 조회가 발생했다. Windows 연결 목록에서 Slimjet PID 15116의 127.0.0.1:55220 → 127.0.0.1:80 연결과 wslrelay를 확인했다. 사용자가 Slimjet의 남아 있던 앱 탭을 닫자 대상 연결이 사라졌다. 모니터가 원인이었던 사례가 아니다.

그 뒤 확보한 initA1r4는 부하기 시작 전 조회 0건, 측정 중 홈15+상세5건, 종료 후 추가 조회 0건이었다. 버전0.16.56 / local_backend_lazy=false이며 방문12건·화면동작18건 모두 성공했다. parity는 홈1+상세132개 일치였다. 첫 홈 내부 조회292.94ms 중 backend_open280.49ms, cache_read12.32ms가 기록됐고 SQL은0건이었다. db_import135.08ms·engine_build86.60ms·loader_import26.96ms는 backend_open에 포함되므로 중복 합산하지 않는다. 이 기준 결과는 그대로 보관하며, 설치·라벨 예시를 따라 다시 덮어쓰지 않는다.

## 6. 16GB PowerShell에서 실행

```powershell
Set-Location C:\Users\ckstn\Music\progcons-news-poc-2\progcons-news-poc
.\venv\Scripts\python.exe scripts/bench_streamlit_ui.py `
  --base-url http://192.168.0.78/ `
  --briefing-date 2026-10-10 `
  --scenario growth --headed `
  --users 5 --visits 12 --timeline-seconds 180 --seed 42 `
  --run-label initA1 `
  --output-dir reports/performance/reader-init-A1
```

종료 후 32GB 모니터를 3분 유지하고 Ctrl+C로 종료한다. UI/API는 계속 실행해도 된다. 첫 요청을 측정하기 위해 다음 실행 준비에서는 반드시 UI를 재시작한다.

| 노트북 | 수집 파일 |
|---|---|
| 16GB | reports/performance/reader-init-A1/ 폴더 압축 |
| 32GB | reports/performance/reader-init-A1-parity.json |
| 32GB | logs/performance/reader-init-A1-server.jsonl |
| 32GB | logs/performance/reader-init-ab-reads.jsonl |

## 7. 후속 B1→B2→A2

A1 실측 확인 후 같은 5~6절을 반복한다. 변경하는 것은 다음 세 가지뿐이다. 매번 warm/parity·UI 재시작·무부하 3분·같은 브라우저 계획·회복 3분을 유지한다. API나 Redis를 실험 중간에 전환하지 않는다.

| 실행 | LOCAL_BACKEND_LAZY | READ_TRACE_RUN / run-label | 파일 이름의 실행 부분 |
|---|---|---|---|
| A1 | false | initA1 | reader-init-A1 |
| B1 | true | initB1 | reader-init-B1 |
| B2 | true | initB2 | reader-init-B2 |
| A2 | false | initA2 | reader-init-A2 |

첫 조회, 전체 조회 통계, 브라우저 동작, CPU/RSS를 각각 비교한다. 첫 조회를 제외하지 않는다. 캐시 적중 시 engine_initialized=false인지도 확인한다. DB fallback에서 SQL이 발생했다면 캐시 적중 조회의 개선과 섞지 않고 그 비용을 기록한다.

양쪽 결과 폴더와 누적 trace가 있는 컴퓨터에서 갱신한 비교 스크립트를 실행한다.

```bash
python scripts/compare_ui_transport.py --experiment local-init \
  --a reports/performance/reader-init-A1 --b reports/performance/reader-init-B1 \
  --a-trace logs/performance/reader-init-ab-reads.jsonl \
  --b-trace logs/performance/reader-init-ab-reads.jsonl \
  --output-json reports/performance/reader-init-A1-B1-comparison.json
```

같은 방식으로 A2/B2도 비교한다. eligible_for_comparison=false이면 개선율을 내지 않고 issues를 확인한다. 첫 UI 내부 조회는 first_read_ms, 구간은 stages_ms에서 확인한다. 조건당 2회로 통계적 유의성을 단정하지 않는다.

## 8. 현재 운영 적용과 복귀

0.16.57에서는 지연 초기화가 기본 ON이다. 실험의 OFF를 그대로 운영하지 않도록 [운영 적용과 복귀](OPTIMIZATION_APPLY_0_16_57.md)를 따른다. A/B 재현 시에는 양쪽 직접 조회를 고정하고 LOCAL_BACKEND_LAZY만 명시적으로 false/true로 전환한다.
