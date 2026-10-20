> **완료된 절차의 기록:** 기능 점검과 탐색 ABBA까지 완료했습니다. 현재 상태는 [종합 기록](PERFORMANCE_END_TO_END_20261017.md), 지금 적용은 [0.16.62 안내](OPTIMIZATION_APPLY_0_16_62.md)를 따릅니다. 아래 “미측정·다음 작업·기본 OFF”는 해당 시점의 설명입니다.

**현재 안내:** [B3 결과와 날짜 부하기 수정](NAV_SMOKEB3_DATE_RUNNER_FIX_20261017.md)을 먼저 따른다. 아래0.16.60 설치 절차는 참고 기록이다. 후속 A/B는 동일한서버버전과runner2026-10-17.3을양쪽조건에사용한다.

# 0.16.60 정정 안내

0.16.59의 첫 기능 점검은 메뉴 이동 주소의 시간대 불일치로 실패했다. [원인·32GB만 갱신·navSmokeB2 재실행](NAV_SMOKEB1_FIX_AND_RETRY_20261017.md)을 먼저 따른다. 이미0.16.59 부하기5개 파일을 적용했다면 16GB 파일은 이번에 다시 교체하지 않는다. 아래는 새로 설치하거나 후속 A/B를 실행할 때의 전체 참고 절차다.

# Streamlit 메뉴·상세 이동 A/B — 0.16.60

## 1. 범위와 현재 상태

[0.16.58 growth 진단](SCREEN_GROWTH1_DIAGNOSIS_20261017.md)에서 SQL0·엔진 미생성·서버 fragment 평균21~72ms인 조건에서도 브라우저 행동은약0.85~1.49초였다. 메뉴3회·상세3회 모두 새 문서와 WebSocket을 생성했다. 이 경로를 다음 비교 대상으로 선택했다.

| 항목 | A: links | B: session |
|---|---|---|
| PROGCONS_UI_SESSION_NAVIGATION | false (기본) | true (실험) |
| 메뉴·관점 보기 | 기존 a href 링크 | Streamlit 버튼 콜백 |
| 상태/URL | 새 문서로 접근 | 같은 세션에서 공개 query와 상태 갱신 |
| 메뉴·상세의 기대 문서/WS | 새 문서·새 연결 | 같은 문서·새 연결0 |
| 새 방문 홈 | 신규 컨텍스트·새 연결 | 동일 |
| 공유 캐시·직접 조회·지연 초기화 | ON | ON |
| 날짜·시간대·테마 링크·직접 진입 | 기존 경로 | 유지. 이 링크들은 문서 이동할 수 있음 |

기본값은 false다. API/DB/캐시 로직·데이터·권한·수집/모델/연구 설정은 바꾸지 않는다. 새 React 프론트엔드도 통합하지 않는다. B는 네이티브 버튼을 사용하므로 탐색 컨트롤의 외형·DOM·Streamlit 위젯 수와 fragment 실행 범위도 달라진다. **순수 WebSocket 시간만을 분리한 실험은 아니다.** 표시 콘텐츠와 공개 URL 목표를 유지한 이동 방식 전체의 효과를 비교한다. 버튼 자체는 링크의 우클릭·새 탭 열기 UI를 제공하지 않는다. 복사한 URL의 직접 진입은 지원하며 기능 점검에 포함한다.

B의 날짜는 상세 화면에서 날짜 위젯이 사라져도 보존해 다음 이동에 사용한다. 위젯 정리가 공개 날짜를 지우는 문제를 회귀 테스트로 확인·수정했다. 메뉴는 토픽을 제거하고 상세는 현재 메뉴·날짜·시간대·테마를 유지해 토픽만 추가한다. 자동 갱신 주기는 그대로다.

공식 동작 근거: [fragment 위젯의 부분 재실행](https://docs.streamlit.io/1.46.0/develop/api-reference/execution-flow/st.fragment), [query params](https://docs.streamlit.io/1.40.0/develop/api-reference/caching-and-state/st.query_params). 실제 URL history와 연결 재사용은 설치된 Streamlit/Chromium 조합에서 먼저 점검한다. 프레임워크 버전도 서버 JSONL에 기록하고 A/B에서 동일한지 검사한다.

**이번 배포에 B의 실제 노트북 개선율은 아직 없다.** AppTest/대역 테스트가 실제 브라우저의 WS·뒤로 가기 동작을 대신하지 않는다. 아래 기능 smoke가 통과한 뒤에만 성능 측정을 시작한다.

## 2. 양쪽 파일 적용

서버 패키지0.16.60, 부하기 runner2026-10-17.2. ZIP 이름은 progcons-news-poc-0.16.60-nav-slot-fix.zip이다. 기존0.16.55~0.16.59에서 교체하며 새 의존성 추가는 없다.

### 32GB WSL

Windows Downloads에 ZIP을 저장하고 실행한다.

```bash
cd /home/ckstn/progcons-news-poc
source venv/bin/activate
python -m progcons.cli background stop ui
python -m progcons.cli background stop api
python - <<'PY'
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile
archive = Path('/mnt/c/Users/ckstn/Downloads/progcons-news-poc-0.16.60-nav-slot-fix.zip')
with ZipFile(archive) as z:
    updater = z.read('progcons-news-poc/scripts/apply_read_init_update.py')
with tempfile.TemporaryDirectory() as folder:
    script = Path(folder) / 'apply.py'
    script.write_bytes(updater)
    subprocess.run([sys.executable, str(script), '--archive', str(archive),
                    '--target', str(Path.cwd())], check=True)
PY
```

출력version=0.16.60와 backup 경로를 확인한다. 원본 .env와 대상 파일을 backups/reader-init-0.16.60-시간/에 보관하며 data/logs/reports/DB/venv를 유지한다. .env는 공유 스냅샷=true·FORCE_API=false·지연 초기화=true를 유지하고 READ_TRACE_FILE/RUN·SCREEN_TRACE_FILE은 비우며 SESSION_NAVIGATION=false로 시작한다. 총7개 대상 키만 병합하고 다른 설정은 보존한다. 일반 압축 해제만으로 기존 .env가 갱신되는 것은 아니다.

### 16GB Windows PowerShell

같은 ZIP을 Downloads에 저장한다. 부하기5개 파일만 교체하고 서버용 .env·DB·서비스는 적용하지 않는다.

```powershell
Set-Location C:\Users\ckstn\Music\progcons-news-poc-2\progcons-news-poc
$archive = "$env:USERPROFILE\Downloads\progcons-news-poc-0.16.60-nav-slot-fix.zip"
@'
import sys
from pathlib import Path
from zipfile import ZipFile
files = ('scripts/bench_streamlit_ui.py', 'scripts/screen_timing.py',
         'scripts/analyze_screen_timing.py', 'scripts/check_session_navigation.py',
         'scripts/compare_session_navigation.py')
with ZipFile(sys.argv[1]) as z:
    assert '__version__ = "0.16.60"' in z.read('progcons-news-poc/src/progcons/__init__.py').decode()
    content = {name: z.read('progcons-news-poc/' + name) for name in files}
for name, data in content.items():
    p = Path(name)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(data)
print('GENERATOR FILES UPDATED:', len(files))
'@ | .\venv\Scripts\python.exe - $archive
```

위 출력은 PowerShell 한글 파이프 인코딩 영향을 피하기 위해 영문이다. simulator 모델 파일은 기존 버전을 그대로 사용한다.

## 3. 첫 단계: B 기능 smoke를 위한 32GB 준비

양쪽의 기존 앱 브라우저 탭을 닫는다. 새 라벨 navSmokeB1을 사용한다. 재시도 시 라벨·서버 파일·부하기 폴더 이름을 함께 새 값으로 바꾼다. 같은 라벨의 누적 기록이 줄거나0으로 돌아오기를 기다리지 않는다.

```bash
cd /home/ckstn/progcons-news-poc
source venv/bin/activate
mkdir -p logs/performance reports/performance
export HOME_SHARED_SNAPSHOT_ENABLED=true
export PROGCONS_UI_FORCE_API=false
export PROGCONS_LOCAL_BACKEND_LAZY=true
unset PROGCONS_SCREEN_TRACE_FILE PROGCONS_READ_TRACE_FILE PROGCONS_READ_TRACE_RUN
unset PROGCONS_UI_SESSION_NAVIGATION

python -m progcons.cli background start api --host 0.0.0.0 --port 8000 --root-path /api
curl --retry 10 --retry-connrefused --retry-delay 1 --max-time 5 \
  -fsS -w '\n' http://127.0.0.1/api/ready

python scripts/check_ui_transport.py \
  --api-url http://127.0.0.1:8000 --briefing-date 2026-10-10 --all-pages \
  --output-json reports/performance/nav-smokeB1-parity.json \
  > reports/performance/nav-smokeB1-parity-console.txt 2>&1
python - <<'PY'
import json
r = json.load(open('reports/performance/nav-smokeB1-parity.json'))
print('version:', r['version'], 'equal:', r['equal'], 'pages:', r['checked_pages'])
assert r['version'] == '0.16.60' and r['equal'] and r['checked_pages'] > 0
PY
```

API version=0.16.60, database=ok와 parity equal=True를 확인하고 같은 터미널에서 이어서 실행한다. 기존과 데이터가 같으면 pages=132다. **warm-feed-cache를 추가 실행하지 않는다.** 이 명령은 현재 날짜만 준비하고 세대를 바꿔 과거 날짜 예열을 무효화할 수 있다.

```bash
export PROGCONS_UI_SESSION_NAVIGATION=true
export PROGCONS_SCREEN_TRACE_FILE="$PWD/logs/performance/nav-smokeB1-server.jsonl"
export PROGCONS_READ_TRACE_FILE="$PWD/logs/performance/nav-smokeB1-reads.jsonl"
export PROGCONS_READ_TRACE_RUN=navSmokeB1
python -m progcons.cli background start ui --server.address=0.0.0.0 --server.headless=true
curl --retry 10 --retry-connrefused --retry-delay 1 --max-time 5 \
  -fsS -w '\n' http://127.0.0.1/_stcore/health
```

.env의false보다 위 셸 export=true가 우선한다. 이것은 기능 검증용 일시적B 설정이며 기본 운영 정책을 ON으로 승격한 것이 아니다.

## 4. 16GB: 실제 브라우저 기능 점검

```powershell
Set-Location C:\Users\ckstn\Music\progcons-news-poc-2\progcons-news-poc
curl.exe --noproxy "*" --connect-timeout 5 --max-time 10 -f http://192.168.0.78/api/ready
curl.exe --noproxy "*" --connect-timeout 5 --max-time 10 -f http://192.168.0.78/_stcore/health
.\venv\Scripts\python.exe scripts/check_session_navigation.py `
  --base-url http://192.168.0.78/ --briefing-date 2026-10-10 `
  --expect-navigation session --run-label navSmokeB1 --headed `
  --output-dir reports/performance/nav-smokeB1
```

앞의 통신 확인 두 개가 성공하고 API 버전0.16.60·UI ok이면 점검 명령을 실행한다. 연결 timeout이면 기능 점검을 시작하지 말고 Windows80번 리스너·포트 프록시·방화벽부터 복구한다.

성능 부하가 아니라 기능 점검이다. **상태 분리 검사를 위해 브라우저 컨텍스트2개를 사용한다.** 메뉴·상세에서 실제 navigation_mode=session, 새 문서 없음, 새 WebSocket0을 요구한다. 홈은 새 문서·연결로 시작하며 history/reload·날짜·시간대·테마 링크는 기능 보존을 점검하고 연결0을 강제하지 않는다.

검사 범위는 메뉴→상세, 날짜·시간대·테마 보존, 다른 세션에 상태가 번지지 않는지, 뒤로/앞으로, 새로고침·직접 상세 URL, 날짜 변경·시간대 링크·테마 링크다. 결과navigation-check.json의 passed=true와 cleanup_errors 부재를 확인한다. URL이나 완료 마커가 맞지 않으면 timeout/오류로 기록한다. 실패하면 그 지점의 파일을 보관하고 A/B 부하는 시작하지 않는다. 일부 컨트롤의 위치·외형이 달라질 수 있으므로 사람이 화면도 확인한다.

이 단계는3분 무부하/회복 기록이 필요하지 않다. 이전 날짜로도 이동해 기능을 확인하므로 DB fallback과 엔진 생성이 생겨도 기능 실패로 판정하지 않는다. 이 실행을 캐시 적중 성능 기준으로 재사용하지 않는다.

보낼 파일:

| 위치 | 파일 |
|---|---|
| 16GB | reports/performance/nav-smokeB1/ 폴더 전체 압축: navigation-check.json, checks.jsonl, browser-timing.jsonl |
| 32GB | reports/performance/nav-smokeB1-parity.json |
| 32GB | logs/performance/nav-smokeB1-server.jsonl |
| 32GB | logs/performance/nav-smokeB1-reads.jsonl |

기능 smoke가 확인되기 전에는 아래 A/B를 진행하지 않는다.

## 5. 기능 확인 후 A→B→B→A

아래는 후속 실행 설계다. 초기 B 기능 점검은 이 성능 순서에 포함하지 않는다. 같은 코드0.16.60와 runner2026-10-17.2에서 네 번을 비교한다. 이전 screenGrowth1은 runner·계측 조건이 다르므로 새A1을 대신하지 않는다.

| 실행 | UI_SESSION_NAVIGATION | expect-navigation | 서버/부하기 라벨 | 파일 접두사 |
|---|---|---|---|---|
| A1 | false | links | navA1 | nav-A1 |
| B1 | true | session | navB1 | nav-B1 |
| B2 | true | session | navB2 | nav-B2 |
| A2 | false | links | navA2 | nav-A2 |

매번 UI를 중지하고 시험 날짜 parity/예열을 실행한다. 예: A1 준비 터미널은 다음과 같다. API는 그대로 유지한다.

```bash
python -m progcons.cli background stop ui
unset PROGCONS_SCREEN_TRACE_FILE PROGCONS_READ_TRACE_FILE PROGCONS_READ_TRACE_RUN
export PROGCONS_UI_SESSION_NAVIGATION=false
python scripts/check_ui_transport.py \
  --api-url http://127.0.0.1:8000 --briefing-date 2026-10-10 --all-pages \
  --output-json reports/performance/nav-A1-parity.json \
  > reports/performance/nav-A1-parity-console.txt 2>&1
python - <<'PY'
import json
r = json.load(open('reports/performance/nav-A1-parity.json'))
assert r['equal'] and r['version'] == '0.16.60'
print('PARITY OK:', r['checked_pages'])
PY
export PROGCONS_SCREEN_TRACE_FILE="$PWD/logs/performance/nav-A1-server.jsonl"
export PROGCONS_READ_TRACE_FILE="$PWD/logs/performance/nav-A1-reads.jsonl"
export PROGCONS_READ_TRACE_RUN=navA1
python -m progcons.cli background start ui --server.address=0.0.0.0 --server.headless=true
```

별도32GB 모니터 터미널:

```bash
cd /home/ckstn/progcons-news-poc
source venv/bin/activate
python scripts/monitor_resources.py --view all --interval 5 \
  --output logs/performance/nav-A1-resources.jsonl
```

무부하3분 후16GB에서 실행한다.

```powershell
.\venv\Scripts\python.exe scripts/bench_streamlit_ui.py `
  --base-url http://192.168.0.78/ --briefing-date 2026-10-10 `
  --scenario growth --headed --users 5 --visits 12 --timeline-seconds 180 --seed 42 `
  --screen-timing --expect-navigation links --run-label navA1 `
  --output-dir reports/performance/nav-A1
```

종료 후 회복3분을 기록하고 모니터만Ctrl+C로 멈춘다. B1/B2/A2는 표의옵션·라벨·파일 접두사와 --expect-navigation을 바꿔 반복한다. 서버경로·모니터파일·부하기출력폴더·parity파일도 실행별로 분리한다. UI를 매번 새로 시작해 기능 smoke나 앞선 실행의 세션을 재사용하지 않는다.

각 실행에서16GB 결과폴더ZIP,32GB parity·server·reads·resources의5개 자료를 수집한다. 모두 캐시 적중·SQL0·DB엔진 미생성 조건이 유지됐는지 확인하고, 그렇지 않으면 해당 조건을 별도로 분류한다.

## 6. 비교와 판정

scripts/compare_session_navigation.py는 같은워크로드해시·계획·실제방문/페르소나/행동/URL, 애플리케이션/Streamlit/runner 버전, backend 설정, 전체응답 parity, 읽기조건, 실제navigation mode와 연결재사용을 검증한다. --expect-navigation은 검증 기대값이므로 워크로드 해시에서 제외하고 summary에 별도 기록한다.

```bash
python scripts/compare_session_navigation.py \
  --a-dir reports/performance/nav-A1 --b-dir reports/performance/nav-B1 \
  --a-server logs/performance/nav-A1-server.jsonl --b-server logs/performance/nav-B1-server.jsonl \
  --a-reads logs/performance/nav-A1-reads.jsonl --b-reads logs/performance/nav-B1-reads.jsonl \
  --a-parity reports/performance/nav-A1-parity.json --b-parity reports/performance/nav-B1-parity.json \
  --output-json reports/performance/nav-A1-B1-comparison.json
```

A2/B2도 같은 방식으로 비교한다. eligible_for_comparison=false이면 개선율을 내지 않는다. 메뉴·상세의 평균/p50/p95와 새 연결 수를 우선 보고 홈은 신규 방문 비용으로 구분한다. CPU/RSS·데이터 동일성·오류·취소·접속자 상태분리를 함께 본다. 조건당2회와 행동별 작은 표본으로 통계적 유의성을 단정하지 않는다.

B에서 marker_observed_since_navigation_ms는 같은 문서가 시작된 이후의 시각이므로 메뉴·상세 행동 지연으로 A와 직접 비교하면 안 된다. 행동별 비교는 diagnostic_action_ms를 사용한다. 서버단계는 포함 시간이며 브라우저/서버 차이를 순수 네트워크·paint로 부르지 않는다.

## 7. 복귀

.env의 PROGCONS_UI_SESSION_NAVIGATION은 기본false다. 실험중 셸에서true를 내보냈다면 UI를 멈추고 export를 해제한 뒤 재시작한다. READ_TRACE_FILE/RUN과SCREEN_TRACE_FILE도 해제하면 진단 마커가 꺼진다. 공유 캐시·직접 조회·지연 초기화는 계속 유지한다.

```bash
python -m progcons.cli background stop ui
unset PROGCONS_UI_SESSION_NAVIGATION PROGCONS_SCREEN_TRACE_FILE PROGCONS_READ_TRACE_FILE PROGCONS_READ_TRACE_RUN
python -m progcons.cli background start ui --server.address=0.0.0.0 --server.headless=true
```

코드 전체 복귀는 API/UI를 중지하고 적용 때 출력된 실제 백업 경로로 실행한다.

```bash
python scripts/apply_read_init_update.py --rollback backups/reader-init-0.16.60-실제시간
```

업데이트 이후 코드나 .env를 직접 수정했다면 자동 복귀를 거절한다. 검사를 제거하거나 버전 번호만 수정해 우회하지 않는다.

## 8. 배포 전 검증

현재0.16.60 검증: **565 passed, 5 skipped / 141.39초** 및 변경 파일 Ruff 통과. 수정 전 자동 시간대 문제 재현과 배포/재점검 범위는 [B1 실패·B2 안내](NAV_SMOKEB1_FIX_AND_RETRY_20261017.md)에 정리했다.

이전0.16.59 전체 회귀 테스트: **562 passed, 5 skipped / 144.02초**. 변경 Python 파일의 Ruff 검사도 통과했다. 네이티브 메뉴·상세·날짜 상태 보존과 두 세션 상태 분리는 Streamlit AppTest로 확인했다. 문서·WebSocket 판정과 비교 거절 조건은 대역 데이터로 검증했다.

실제 Chromium의 화면 배치·history·WebSocket 재사용과 노트북 성능 개선율은 이 결과에 포함하지 않는다. 4절의 기능 점검 이후 5절의 같은 조건 A/B로 확인한다. 배포 ZIP은 기존0.16.58에 실제 업데이터를 적용해 재적용·원상 복귀·기존 .env 비대상 키 및 data/logs/reports/venv 보존도 점검한다.
