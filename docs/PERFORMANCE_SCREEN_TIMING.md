> **완료된 절차의 기록:** 기능 점검과 탐색 ABBA까지 완료했습니다. 현재 상태는 [종합 기록](PERFORMANCE_END_TO_END_20261017.md), 지금 적용은 [0.16.62 안내](OPTIMIZATION_APPLY_0_16_62.md)를 따릅니다. 아래 “미측정·다음 작업·기본 OFF”는 해당 시점의 설명입니다.

> 2026-10-17 후속 갱신: [smoke 결과와 시험 날짜 예열 정정](SCREEN_TIMING_SMOKE1_AND_GROWTH_GUIDE_20261017.md), [growth 실측 결과](SCREEN_GROWTH1_DIAGNOSIS_20261017.md)를 확보했다. 아래0.16.58 명령은 당시 기록이다. 현재0.16.60 적용·예열·기능 점검은 [내부 이동 A/B](PERFORMANCE_SESSION_NAVIGATION_AB.md)를 따른다. warm-feed-cache는 현재 날짜용이므로 과거 시험 날짜를 직접 예열하지 않는다.

# 화면 지연 진단 — 0.16.58

0.16.57 적용과 API/UI 상태 확인은 완료했다. 다음 단계는 기존 최적화 세 가지를 ON으로 고정하고 서버의 화면 구성과 브라우저의 표시 대기를 계측하는 것이다. **이번 변경은 계측 추가이며 새 성능 최적화나 새 프론트엔드 도입이 아니다.**

## 1. 무엇을 측정하는가

| 위치 | 기록 | 의미와 한계 |
|---|---|---|
| 32GB WSL | script_prefix_ms | 해당 전체 스크립트 실행의 import·설정·전역 UI 호출부터 fragment 시작 전까지. 전체 재실행마다 기록. fragment 단독 자동 갱신은 null |
| 32GB WSL | fragment_wall_ms | fragment 함수의 실행 시간. Streamlit 화면 명령 생성·일부 직렬화/큐 전달 비용 포함. 브라우저 렌더링이나 전체 WebSocket 전송 완료 시간이 아님 |
| 32GB WSL | data_read | 기존 캐시/DB 조회 호출 구간 |
| 32GB WSL | home_render / detail_render | 홈/상세의 Python 화면 구성 구간 |
| 32GB WSL | navigation / issue_cards / perspectives / comments / sources / chart_build | 해당 화면 함수의 포함 시간과 호출 수. 하위 구간과 중복될 수 있음 |
| 16GB Windows | operation_ms | 기존 이동/클릭과 기존 ready 조건을 완료하기까지 |
| 16GB Windows | completion_check_ms | 그 뒤 새 서버 완료 식별자를 확인하는 대기·계측 시간 |
| 16GB Windows | diagnostic_action_ms | 이동/클릭 시작부터 완료 식별자 확인까지. 계측 모드의 행동 지연 |
| 16GB Windows | navigation | 새 문서 이동의 DNS·연결·TTFB·응답·DOMContentLoaded 등. 같은 문서 동작은 null. load_event_ms=0이면 아직 load 이벤트가 완료되지 않았을 수 있음 |
| 16GB Windows | page_ws_window | 해당 페이지의 행동 구간 동안 생성된 WebSocket 수·수신 프레임 수·프레임 payload 바이트 수. wire traffic·압축 후 네트워크 바이트·연결 수용량과 다름 |

서버가 한 화면 구성을 마치면 UUID를 JSONL에 기록하고 숨겨진 DOM 마커를 보낸다. 브라우저 MutationObserver가 그 마커를 처음 관측한 시간을 기록한다. 부하기는 이전 식별자와 다른 값, 같은 실행 라벨, 현재 URL의 메뉴·날짜·토픽과 맞는 마커를 요구한다. 오류/불완전 화면은 성공으로 처리하지 않는다.

**DOM 마커 관측은 화면 전체의 최종 paint나 Plotly 렌더링 완료를 보장하지 않는다.** 원래 부하기의 ready는 브리핑/상세 영역과 마지막 확인 문구가 보이는지 검사했으며 고정된 1초 대기는 없었다. 새 진단도 전체 UX나 브라우저 paint를 직접 측정했다고 표현하지 않는다. 먼저 서버 구성 시간이 큰지, 문서/연결 및 표시 대기가 큰지 범위를 좁히기 위한 계측이다.

서버와 브라우저는 서로 다른 시계를 사용하며 Streamlit 메시지 전송과 화면 구성은 겹칠 수 있다. 두 시간을 단순히 빼서 네트워크·순수 렌더링 시간으로 부르지 않는다. 부모/자식 단계도 합산하지 않는다. script_prefix는 해당 스크립트의 파이썬 시작 지점부터이며 Python 프로세스 기동·요청 대기열·이전 WebSocket 연결 이전 시간은 포함하지 않는다.

계측은 PROGCONS_SCREEN_TRACE_FILE을 비워 두면 꺼져 있고 마커도 없다. PROGCONS_READ_TRACE_FILE도 켜면 화면 기록의 reads[].trace_id로 기존 SQL/캐시 읽기 JSONL과 연결한다. 본문·SQL 문장·매개변수·인증정보·WebSocket payload 내용은 저장하지 않는다. 부하기 방문 URL과 날짜/메뉴/토픽 식별자는 기록한다.

## 2. 양쪽 파일 적용

서버 버전 0.16.58, 브라우저 runner 2026-10-17.1이다. 서버 설정·DB/캐시 로직·화면 콘텐츠는 0.16.57의 최적화 상태를 유지한다. 새 의존성 추가는 없다.

### 32GB WSL

Windows Downloads에 progcons-news-poc-0.16.58-screen-timing.zip을 저장하고 다음을 실행한다.

```bash
cd /home/<user>/progcons-news-poc
source venv/bin/activate
python -m progcons.cli background stop ui
python -m progcons.cli background stop api
python - <<'PY'
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile
archive = Path('/mnt/c/Users/<user>/Downloads/progcons-news-poc-0.16.58-screen-timing.zip')
with ZipFile(archive) as z:
    updater = z.read('progcons-news-poc/scripts/apply_read_init_update.py')
with tempfile.TemporaryDirectory() as folder:
    script = Path(folder) / 'apply.py'
    script.write_bytes(updater)
    subprocess.run([sys.executable, str(script), '--archive', str(archive),
                    '--target', str(Path.cwd())], check=True)
PY
```

기존 업데이트 도구가 코드와 문서를 선택 교체하고 .env의 최적화 세 항목을 ON/직접 조회로 유지하며 실험용 READ_TRACE_FILE/RUN은 빈 값으로 정리한다. 나머지 .env·DB·데이터·로그·결과·venv는 보존하고 .env 원본도 백업한다. 출력된 backups/reader-init-0.16.58-시간 경로는 복귀용으로 보관한다.

### 16GB Windows PowerShell

같은 ZIP을 Downloads에 저장한다. 서버용 .env·DB·서비스는 적용하지 않고 부하기의 세 파일만 교체한다.

```powershell
Set-Location C:\Users\<user>\Music\progcons-news-poc-2\progcons-news-poc
$archive = "$env:USERPROFILE\Downloads\progcons-news-poc-0.16.58-screen-timing.zip"
@'
import sys
from pathlib import Path
from zipfile import ZipFile
archive = Path(sys.argv[1])
files = ('scripts/bench_streamlit_ui.py', 'scripts/screen_timing.py', 'scripts/analyze_screen_timing.py')
with ZipFile(archive) as z:
    version = z.read('progcons-news-poc/src/progcons/__init__.py').decode()
    assert '__version__ = "0.16.58"' in version
    contents = {name: z.read('progcons-news-poc/' + name) for name in files}
for name, data in contents.items():
    path = Path(name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
print('부하기 3개 파일 적용 완료')
'@ | .\venv\Scripts\python.exe - $archive
```

## 3. 첫 실행: 서버 계측 준비

양쪽의 기존 앱 브라우저 탭을 닫는다. 32GB WSL의 **한 준비 터미널**에서 실행한다. 첫 진단 라벨은 screenSmoke1이다. 재시도 시 화면·읽기 로그와 부하기 run-label을 모두 새 이름으로 맞춘다.

```bash
cd /home/<user>/progcons-news-poc
source venv/bin/activate
mkdir -p logs/performance reports/performance
export HOME_SHARED_SNAPSHOT_ENABLED=true
export PROGCONS_UI_FORCE_API=false
export PROGCONS_LOCAL_BACKEND_LAZY=true
export PROGCONS_SCREEN_TRACE_FILE="$PWD/logs/performance/screen-smoke1-server.jsonl"
export PROGCONS_READ_TRACE_FILE="$PWD/logs/performance/screen-smoke1-reads.jsonl"
export PROGCONS_READ_TRACE_RUN=screenSmoke1
python -m progcons.cli warm-feed-cache
python -m progcons.cli background start api --host 0.0.0.0 --port 8000 --root-path /api
python -m progcons.cli background start ui --server.address=0.0.0.0 --server.headless=true
curl --retry 10 --retry-connrefused --retry-delay 1 --max-time 5 -fsS -w '\n' http://127.0.0.1/api/ready
curl --retry 10 --retry-connrefused --retry-delay 1 --max-time 5 -fsS -w '\n' http://127.0.0.1/_stcore/health
```

ready 버전은 0.16.58, database=ok, UI health는 ok다. 이 두 health 요청은 화면 렌더링을 발생시키지 않는다. 모니터링도 UI 조회를 발생시키지 않는다. 기존 로그의 누적 수치가 감소하기를 기다리지 않는다. 이 첫 smoke는 계측 연결 검증이므로 3분 무부하/회복 기록은 필요하지 않다.

## 4. 16GB: 사용자 1명부터

```powershell
Set-Location C:\Users\<user>\Music\progcons-news-poc-2\progcons-news-poc
.\venv\Scripts\python.exe scripts/bench_streamlit_ui.py `
  --base-url http://<lan-ip>/ --briefing-date 2026-10-10 `
  --profile early --headed --users 1 --visits 1 --dwell-seconds 5 `
  --screen-timing --run-label screenSmoke1 `
  --output-dir reports/performance/screen-smoke1
```

검증할 항목은 방문 1/1 성공, failed_visits=0, errors={}와 browser-timing.jsonl의 각 행동에 render_id가 있는지다. 브라우저 완료 마커는 실제 Chromium/Streamlit 조합에서 이 smoke로 먼저 검증한다. marker가 없거나 run-label이 다르면 timeout을 실패로 기록하며 다음 부하 단계로 진행하지 않는다. 기존 브라우저 ready 통계를 같은 이름으로 조용히 바꾸는 방식이 아니며 --screen-timing을 명시한 진단 실행이다. 과거 runner 2026-10-16.2와 직접 성능 개선율을 계산하지 않는다.

보낼 파일:

| 위치 | 파일 |
|---|---|
| 16GB | reports/performance/screen-smoke1/ 폴더 전체 압축: ui-summary.json, ui-events.csv, ui-visits.csv, browser-timing.jsonl |
| 32GB | logs/performance/screen-smoke1-server.jsonl |
| 32GB | logs/performance/screen-smoke1-reads.jsonl |

## 5. smoke 확인 후 growth 진단

첫 smoke의 실제 마커·읽기 연결을 확인한 뒤 진행한다. 새 라벨 screenGrowth1과 새 파일 경로로 UI를 재시작하고 위와 같은 세 최적화 옵션을 유지한다. 무부하 3분/회복 3분을 포함한 기존 monitor_resources.py --view all 기록을 별도 터미널에서 함께 수집한다. 동일 growth 계획 users=5, visits=12, timeline=180, seed=42를 사용하되 --screen-timing을 켠다. 이 명령은 smoke 확인 뒤 별도로 안내하며 처음부터 동시에 실행하지 않는다.

서버 구성 시간이 크면 해당 구성 함수를 먼저 조사하고, 서버 시간이 짧지만 브라우저 행동이 길면 문서 이동·WebSocket·브라우저 표시 경로를 추가 조사한다. 순수 paint가 필요한 경우 별도 브라우저 trace가 필요하다. 이 단계에서 아직 새 프론트엔드를 결합하거나 추정만으로 렌더링 병목을 단정하지 않는다.

## 6. 파일 연결 분석과 계측 해제

세 결과가 한 컴퓨터에 모여 있으면 다음으로 식별자를 연결한다. 서버 기록의 unmatched_server_renders에는 자동 갱신이나 중단 후 재실행 등이 포함될 수 있으므로 개수만으로 서버 오류로 판단하지 않는다.

```bash
python scripts/analyze_screen_timing.py \
  --ui-dir reports/performance/screen-smoke1 \
  --server-trace logs/performance/screen-smoke1-server.jsonl \
  --read-trace logs/performance/screen-smoke1-reads.jsonl \
  --output-json reports/performance/screen-smoke1-analysis.json
```

진단이 끝나면 UI를 멈춘 뒤 PROGCONS_SCREEN_TRACE_FILE, PROGCONS_READ_TRACE_FILE, PROGCONS_READ_TRACE_RUN의 export를 해제하고 UI를 재시작한다. .env에 따로 저장했다면 해당 항목도 비운다. 세 최적화 옵션은 그대로 둔다. 이번 셸 export는 영구 변경이 아니다. 코드 복귀가 필요하면 API/UI를 중지하고 업데이트 도구에 --rollback과 이번 백업 경로를 지정한다.

## 7. 구현 환경 검증

전체 회귀 테스트 544개 통과·선택 의존성 등에 따른 5개 건너뜀 (125.40초), 변경 파일 Ruff 검사 통과. 서버 ContextVar 격리·중첩 단계·읽기 식별자 연결·중단/진단 파일 오류 처리, Streamlit AppTest의 실제 화면 구성과 읽기 기록 연결, 브라우저 계측의 새 마커 대기·실패 기록, 연결 분석의 중복/누락 거절을 검증했다. 브라우저 보조 코드의 단위 검증은 대역 페이지로 수행했으며 이 환경에서 실제 Chromium 노트북 부하를 실행한 것은 아니다. 실제 DOM 마커 전달은 위 smoke의 수신 결과로 확인한다.

0.16.57 ZIP의 임시 사본에 이번 업데이트 도구를 실행해 코드·.env 적용, 반복 적용 생략, 원본 복귀와 data/logs/reports/venv 보존을 확인했다. 결과의 버전과 zip 내부 파일의 동일성·구조·Python 구문·문서 내부 링크도 점검했다. 기존 0.16.56 A/B 수치는 이 새 진단의 측정 결과와 구분해 보관한다.
