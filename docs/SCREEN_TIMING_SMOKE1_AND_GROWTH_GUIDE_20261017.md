# 화면 지연 계측 smoke 결과와 growth 실행 안내

2026-10-17 / 서버 0.16.58 / 부하기 2026-10-17.1

## 1. 결과 판정

사용자 1명 smoke는 정상이다. 1/1 방문을 완료했고 home·menu 두 행동이 모두 성공했다. skipped/cancelled/errors는 0이며 두 render_id가 서버 화면 기록에 정확히 연결됐고 각 화면의 trace_id도 UI 읽기 기록에 연결됐다. 연결 분석 결과 eligible_for_diagnosis=true, issues=[], correlated_actions=2, unmatched_server_renders=0이다. 실제 Chromium에서 숨겨진 마커가 전달되고 관측되는 경로까지 확인됐다.

| 항목 | 첫 home | menu → society |
|---|---:|---:|
| 브라우저 진단 행동 지연 | 3230.45ms | 1167.96ms |
| 기존 이동·표시 조건 완료까지 | 3190.53ms | 1162.28ms |
| 추가 마커 확인 구간 | 39.91ms | 5.68ms |
| 서버 스크립트 사전 구간 | 805.47ms | 24.63ms |
| 서버 fragment 전체 | 1145.43ms | 27.46ms |
| 서버 data_read | 1136.11ms | 10.62ms |
| 내부 home 읽기 | 1135.36ms | 10.36ms |
| 서버 home_render | 7.83ms | 15.09ms |
| issue_cards 구성 | 5회 / 4.61ms | 14회 / 12.88ms |
| SQL 실행 수 | 7 | 0 |
| SQL cursor 실행 합계 | 279.49ms | 0ms |
| HTML 문서 TTFB | 10.60ms | 7.60ms |
| HTML DOMContentLoaded | 457.90ms | 132.00ms |
| 완료 마커 관측: navigation 이후 | 3118.20ms | 825.10ms |
| 페이지 WebSocket 생성 | 1 | 1 |
| 수신 프레임 | 43 | 93 |
| 수신 payload 바이트 | 28905 | 47315 |

각 행동 1개뿐이므로 p95를 일반화하지 않는다. 화면 구조·메뉴 데이터 양도 다르므로 두 열을 A/B 성능 개선으로 비교하지 않는다. 서버 home_render에는 issue_cards가 포함돼 중복 합산하지 않는다. 브라우저 진단 값은 CSV 외부 기록 비용 등이 포함되는 ui-events.csv와 소폭 다를 수 있다.

## 2. 첫 home이 오래 걸린 이유

첫 읽기의 local_backend_lazy=true, backend_open=23.53ms이며, 이후 캐시 읽기 중 DB fallback을 수행했다. loader_import=166.38ms, engine_build=84.25ms, database_load=926.10ms, SQL 7개를 기록했다. database_load는 SQL cursor 실행 외 연결/데이터 fetch/ORM/가공 등을 포함하며 하위 구간과 중복될 수 있다. SQL 279.49ms를 database_load와 더하지 않는다.

그다음 메뉴 조회는 cache_decode가 있고 SQL 0, 내부 읽기 10.36ms다. 첫 미스에서 생성한 엔진을 유지하므로 두 번째 읽기의 engine_initialized=true는 지연 초기화가 꺼졌다는 뜻이 아니다. 캐시 미스에서 초기화하고 이후 엔진을 재사용하는 설계와 맞는다.

따라서 첫 3.23초를 이미 검증한 캐시 적중 조건의 34–40ms와 비교해 최적화가 회귀했다고 판정할 수 없다. 이번 smoke는 계측 기능 확인으로 유효하며 캐시 적중 성능 기준으로는 구분해 보관한다.

## 3. 예열 절차 정정

이전 안내의 warm-feed-cache는 캐시 세대를 변경하고 현재 날짜의 홈을 준비한다. 과거 날짜인 2026-10-10의 홈과 상세를 예열하는 명령은 아니다. 캐시 예열을 했다는 이유만으로 시험 대상 날짜가 준비됐다고 가정한 절차를 정정한다.

다음 측정은 check_ui_transport.py에 --briefing-date 2026-10-10 --all-pages를 지정해 홈과 전체 상세를 확인·예열한다. **그 이후 warm-feed-cache를 다시 실행하지 않는다.** 세대가 변경돼 방금 준비한 과거 날짜 키를 사용하지 못할 수 있다. 현재 구현의 과거 날짜 홈·상세 TTL은 3600초이므로 정상 조건에서는 무부하 3분과 약200초의 측정 동안 사용할 수 있지만, 게시·복원·세대 갱신·Redis 퇴거·설정 변경 등은 별도 변수다. 실제 trace에서 SQL/DB fallback을 다시 확인해 분류한다.

이번 정정은 실행 순서 보완이며 코드 재배포·새 ZIP 설치는 필요하지 않다. 0.16.58을 그대로 사용한다.

## 4. 32GB WSL: 준비 터미널

양쪽의 기존 앱 브라우저 탭을 닫는다. 새로운 실행 라벨은 screenGrowth1이다. 이미 이 이름으로 시도한 결과가 있으면 라벨·파일 이름을 함께 새 값으로 바꾼다. 기존 로그의 누적 수치가 줄거나 0으로 되돌아오기를 기다리지 않는다.

```bash
cd /home/ckstn/progcons-news-poc
source venv/bin/activate
mkdir -p reports/performance logs/performance

python -m progcons.cli background stop ui
python -m progcons.cli background stop api

export HOME_SHARED_SNAPSHOT_ENABLED=true
export PROGCONS_UI_FORCE_API=false
export PROGCONS_LOCAL_BACKEND_LAZY=true
unset PROGCONS_SCREEN_TRACE_FILE PROGCONS_READ_TRACE_FILE PROGCONS_READ_TRACE_RUN

# API는 이전 smoke 라벨을 쓰지 않도록 추적을 끈 상태로 기동한다.
python -m progcons.cli background start api --host 0.0.0.0 --port 8000 --root-path /api
curl --retry 10 --retry-connrefused --retry-delay 1 --max-time 5 \
  -fsS -w '\n' http://127.0.0.1/api/ready

# 시험 대상 날짜의 홈과 전체 상세를 확인하고 예열한다.
python scripts/check_ui_transport.py \
  --api-url http://127.0.0.1:8000 \
  --briefing-date 2026-10-10 --all-pages \
  --output-json reports/performance/screen-growth1-parity.json \
  > reports/performance/screen-growth1-parity-console.txt 2>&1

python - <<'PY'
import json
p = 'reports/performance/screen-growth1-parity.json'
d = json.load(open(p))
print('version:', d['version'])
print('equal:', d['equal'])
print('checked_pages:', d['checked_pages'])
assert d['version'] == '0.16.58' and d['equal'] and d['checked_pages'] > 0
PY
```

ready의 database=ok·version=0.16.58, parity의 equal=True를 확인하고 이어서 **같은 준비 터미널**에서 실행한다. 이전과 데이터가 같으면 checked_pages=132가 예상된다. 값이 달라지면 데이터 변경 여부도 확인한다. 위 명령이 실패하면 다음 실행은 진행하지 않고 콘솔 파일의 오류를 확인한다.

```bash
export PROGCONS_SCREEN_TRACE_FILE="$PWD/logs/performance/screen-growth1-server.jsonl"
export PROGCONS_READ_TRACE_FILE="$PWD/logs/performance/screen-growth1-reads.jsonl"
export PROGCONS_READ_TRACE_RUN=screenGrowth1
python -m progcons.cli background start ui \
  --server.address=0.0.0.0 --server.headless=true
curl --retry 10 --retry-connrefused --retry-delay 1 --max-time 5 \
  -fsS -w '\n' http://127.0.0.1/_stcore/health
```

health는 화면 조회가 아니다. CLI의 버전만으로 UI의 실제 지연 설정이나 캐시 적중을 추정하지 않고 실제 읽기 기록으로 다시 확인한다.

## 5. 32GB WSL: 별도 모니터 터미널

```bash
cd /home/ckstn/progcons-news-poc
source venv/bin/activate
python scripts/monitor_resources.py --view all --interval 5 \
  --output logs/performance/screen-growth1-resources.jsonl
```

아무 앱 탭도 열지 않고 무부하 상태를 3분 기록한다. 이 터미널은 부하가 끝난 뒤 회복 구간 3분까지 계속 켜둔다. UI/API를 시작하거나 부하를 생성하는 명령이 아니다. CPU/RSS·컨테이너·Redis 누적 카운터를 수집한다.

## 6. 16GB Windows: growth 실행

32GB 모니터의 무부하 기록 3분이 끝나면 PowerShell에서 실행한다. 16GB 파일은 이미 0.16.58 계측용으로 갱신했으므로 다시 덮어쓸 필요가 없다.

```powershell
Set-Location C:\Users\ckstn\Music\progcons-news-poc-2\progcons-news-poc
.\venv\Scripts\python.exe scripts/bench_streamlit_ui.py `
  --base-url http://192.168.0.78/ --briefing-date 2026-10-10 `
  --scenario growth --headed --users 5 --visits 12 `
  --timeline-seconds 180 --seed 42 `
  --screen-timing --run-label screenGrowth1 `
  --output-dir reports/performance/screen-growth1
```

완료 후 32GB 모니터를 추가 3분 유지한 뒤 그 모니터 터미널에서 Ctrl+C로 끝낸다. UI/API는 그대로 둬도 된다. 이번 기록은 0.16.58 진단 조건이며 이전 runner의 p95와 직접 개선율을 계산하지 않는다.

## 7. 보내야 할 파일

| 노트북 | 파일 |
|---|---|
| 16GB | reports/performance/screen-growth1/ 폴더 전체를 압축 |
| 32GB | reports/performance/screen-growth1-parity.json |
| 32GB | logs/performance/screen-growth1-server.jsonl: 화면 단계 기록 |
| 32GB | logs/performance/screen-growth1-reads.jsonl: 내부 조회·SQL 기록 |
| 32GB | logs/performance/screen-growth1-resources.jsonl: CPU·RSS·DB·Redis 표본 |

분석에서는 방문 완료·계획된 행동·fresh marker 연결, 동일 데이터, 첫 실행/반복 실행, 캐시 적중/미스, 화면 함수별 시간, 같은 구간 CPU/RSS를 구분한다. 모니터 자료가 없는 이번 smoke에서 CPU나 메모리 병목을 판정하지 않는다.

## 8. 아직 단정할 수 없는 것

서버 화면 구성 함수는 smoke에서 약8–15ms였지만 두 행동만으로 전체 렌더링이 빠르다고 일반화할 수 없다. Python 화면 명령 생성·일부 직렬화/큐 전달과 실제 브라우저 paint는 다른 지표다. HTML TTFB가 짧아도 WebSocket·앱 시작·브라우저 DOM/레이아웃·Playwright 동작 대기를 배제하지 못한다. 서버와 브라우저 시각을 빼거나 모든 구간을 합쳐 네트워크/순수 paint 비용을 계산하지 않는다. 새 프론트엔드 A/B는 이번 병목 진단과 이후 최적화 다음의 별도 단계다.

원본: screen-smoke1.zip, screen-smoke1-server.jsonl, screen-smoke1-reads.jsonl. 측정 시작은 2026-10-17 05:25:27 KST이며 완료까지 약10.28초다. 위 수치는 원본 업로드의 분석이며 새로운 노트북 실행으로 만든 값이 아니다.
