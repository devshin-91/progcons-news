> **완료된 절차의 기록:** 기능 점검과 탐색 ABBA까지 완료했습니다. 현재 상태는 [종합 기록](PERFORMANCE_END_TO_END_20261017.md), 지금 적용은 [0.16.62 안내](OPTIMIZATION_APPLY_0_16_62.md)를 따릅니다. 아래 “미측정·다음 작업·기본 OFF”는 해당 시점의 설명입니다.

# navSmokeB1 결과와 0.16.60 수정·재점검

## 1. 결과 판정

2026-10-17 KST07:05의 navSmokeB1은 **실패**다. 홈 두 컨텍스트까지 성공했고 첫 메뉴 이동에서 URL 조건 대기30초가 만료됐다. 상세·세션 분리·history·날짜·테마 점검은 아직 실행되지 않았다. A/B 성능 측정을 시작하지 않는다.

| 자료 | 확인 결과 |
|---|---|
| navigation-check.json | passed=false, menu TimeoutError |
| API/직접 조회 parity | 서버0.16.59, 전체133응답 일치, 상세132페이지 검사, 공유 스냅샷ON |
| 서버 화면 기록 | 홈2회·정치1회, 모두 outcome=ok, session 모드 |
| 정치 화면 | fragment65.0618ms, 내부 조회13.7464ms |
| UI 조회3회 | 모두SQL0·SQL오류0·엔진 미생성·지연 초기화ON |
| 실제 환경 | Streamlit1.66.0, UI PID325903 |

서버는 정치 화면을 정상 생성했다. 이 로그에서 API/DB 지연이나 네트워크 접속 실패가 원인이라는 증거는 없다. 실패한 메뉴 행동에는 새 문서·WebSocket 계측 결과가 남지 않았으므로 연결 재사용 성공도 아직 단정하지 않는다. 첫 홈2719.151ms·다른 컨텍스트 홈1495.3451ms는 각각1회 관측값이며 성능 개선율로 사용하지 않는다.

## 2. 재현한 원인과 수정

기존 순서는 메뉴 헤더 생성→홈 데이터 조회·렌더→시간대 자동 선택이었다. URL에 slot이 없는 첫 방문에서 메뉴 주소는 기본morning으로 먼저 생성됐고 홈은evening을 선택했다. 버튼 콜백은 현재 상태evening으로 이동했다. 실제 브라우저 URL도 politics/date2026-10-10/slot=evening/theme=light였지만, 부하기는 앞서 기록한morning 주소와 일치하기를 기다렸다.

같은 첫 방문 조건을 AppTest에 추가해 기존 코드의 A링크/B버튼 **두 경우 모두 morning != evening으로 실패함을 재현**했다. 0.16.60은 화면 본문에서 시간대를 결정한 뒤 고정 헤더를 생성한다. 일반 링크와 버튼의 이동 메타데이터가 최종 선택 상태를 사용한다. 헤더는 기존 fixed 위치를 유지하고 오류·빈 화면·분석 대기 화면에서도 생성한다. 추가 API/DB 조회는 없다. API/DB/캐시 로직과 기존 최적화 기본값을 바꾸지 않는다.

기존 테스트는 slot=afternoon을 명시한 상태여서 자동 선택 첫 방문을 놓쳤다. 이번 회귀 테스트는 slot 없는 과거 날짜 방문에서 헤더 주소와 선택 시간대가 일치하는지, B버튼 클릭 후 공개 URL도 같은지 확인한다. 이 수정은 A/B 양쪽에 공통 적용한다.

## 3. 적용 범위

| 환경 | 이번 작업 |
|---|---|
| 32GB Windows/WSL Ubuntu | 0.16.60 ZIP을 업데이터로 적용하고 API/UI 재시작 |
| 16GB Windows | 기존0.16.59의 부하기5개 파일 유지, navSmokeB2로 재실행 |

ZIP: progcons-news-poc-0.16.60-nav-slot-fix.zip. 16GB 부하기5개 파일은0.16.59와 바이트가 동일하다. 서버 버전만 올려서 실행 중인 코드를 구분한다. 이전 navSmokeB1 파일은 보존하고 덮어쓰지 않는다. 재시도는 라벨·서버 경로·부하기 폴더 모두 새B2를 사용한다. 다른 앱 브라우저 탭은 양쪽에서 닫는다.

## 4. 32GB: 적용과 재점검 준비

ZIP을 32GB Windows Downloads에 저장한다. 아래는 WSL Ubuntu에서 **같은 터미널**로 순서대로 실행한다. 기존 앱의 data/logs/reports/DB/venv는 유지한다. 업데이터는 원본 .env와 대상 파일을 백업하고 지정한7개 설정만 병합한다. 실험 옵션은 기본false이며 아래export로 UI에만true를 준다.

### 4-1. 서비스 중지·업데이트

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

출력version=0.16.60과backup 경로를 확인한다. 실패하면 다음 단계로 진행하지 않는다. 최신 파일을 덮어써도 살아 있는 프로세스는 이전 코드를 유지하므로 중지·재시작을 생략하지 않는다.

### 4-2. API 재시작·시험 날짜 예열

```bash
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
  --output-json reports/performance/nav-smokeB2-parity.json \
  > reports/performance/nav-smokeB2-parity-console.txt 2>&1
python - <<'PY'
import json
with open('reports/performance/nav-smokeB2-parity.json') as f:
    r = json.load(f)
print('version:', r['version'], 'equal:', r['equal'], 'pages:', r['checked_pages'])
assert r['version'] == '0.16.60' and r['equal'] and r['checked_pages'] > 0
PY
```

ready 버전0.16.60·database=ok·parity equal=True를 확인한다.

**warm-feed-cache는 추가 실행하지 않는다.** 시험 날짜2026-10-10 예열은 위parity가 수행한다. 현재 날짜 준비·캐시 세대 변경으로 과거 날짜 예열을 무효화하지 않는다.

### 4-3. B모드 UI와 새 기록 시작

```bash
export PROGCONS_UI_SESSION_NAVIGATION=true
export PROGCONS_SCREEN_TRACE_FILE="$PWD/logs/performance/nav-smokeB2-server.jsonl"
export PROGCONS_READ_TRACE_FILE="$PWD/logs/performance/nav-smokeB2-reads.jsonl"
export PROGCONS_READ_TRACE_RUN=navSmokeB2
python -m progcons.cli background start ui --server.address=0.0.0.0 --server.headless=true
curl --retry 10 --retry-connrefused --retry-delay 1 --max-time 5 \
  -fsS -w '\n' http://127.0.0.1/_stcore/health
```

UI ok이면16GB로 이동한다. 이 기능 점검은 무부하/회복3분 모니터 기록을 요구하지 않는다. 화면에서 이전 날짜도 방문하므로 기능 점검 중 DB fallback 자체를 실패로 판정하지 않는다.

## 5. 16GB: 기존 부하기로 B2 재실행

파일을 다시 교체하거나 패키지를 재설치할 필요가 없다. 먼저통신을확인한다.

```powershell
Set-Location C:\Users\ckstn\Music\progcons-news-poc-2\progcons-news-poc
curl.exe --noproxy "*" --connect-timeout 5 --max-time 10 -f http://192.168.0.78/api/ready
curl.exe --noproxy "*" --connect-timeout 5 --max-time 10 -f http://192.168.0.78/_stcore/health
```

API0.16.60·UI ok이면 실행한다.

```powershell
.\venv\Scripts\python.exe scripts/check_session_navigation.py `
  --base-url http://192.168.0.78/ --briefing-date 2026-10-10 `
  --expect-navigation session --run-label navSmokeB2 --headed `
  --output-dir reports/performance/nav-smokeB2
```

이 점검은 두 브라우저 컨텍스트를 이용한 기능 점검이다. 메뉴·상세는 새 문서 없음·새WebSocket0·실제session모드를 요구하고, 날짜·시간대·테마·뒤로/앞으로·새로고침·직접URL·다른세션 상태를 확인한다. 사람이 헤더 배치와 버튼도 확인한다. passed=true와cleanup_errors 부재까지 확인해야 다음 A/B로 넘어간다. 실패하면 결과를 그대로 보낸다.

## 6. 보낼 파일과 후속 단계

| 환경 | 경로 |
|---|---|
| 16GB | reports/performance/nav-smokeB2/ 폴더 전체ZIP |
| 32GB | reports/performance/nav-smokeB2-parity.json |
| 32GB | logs/performance/nav-smokeB2-server.jsonl |
| 32GB | logs/performance/nav-smokeB2-reads.jsonl |

B1의 결과는 실패 진단 자료로 보존한다. B2 기능 점검을 통과하면 [A→B→B→A 절차](PERFORMANCE_SESSION_NAVIGATION_AB.md)의 같은0.16.60 조건으로 새A1부터 비교한다. B1 결과·이전0.16.58 성장 진단은 새A1을 대신하지 않는다. 아직 성능 개선율은 없다.

## 7. 되돌리기

실험 기능만 끄려면32GB의 준비 터미널에서 실행한다. .env의기본false가다시적용된다.

```bash
python -m progcons.cli background stop ui
unset PROGCONS_UI_SESSION_NAVIGATION PROGCONS_SCREEN_TRACE_FILE PROGCONS_READ_TRACE_FILE PROGCONS_READ_TRACE_RUN
python -m progcons.cli background start ui --server.address=0.0.0.0 --server.headless=true
```

코드 전체 원상 복귀가 필요하면API/UI를중지한뒤업데이트출력의실제backup경로를사용한다.

```bash
python scripts/apply_read_init_update.py --rollback backups/reader-init-0.16.60-실제시간
```

업데이트 이후 코드나 .env를 수동 수정했다면 자동 복귀를 거절한다. 검사를 제거하거나 버전만 수정해서 우회하지 않는다.

## 8. 배포 전 검증

0.16.60 전체 회귀 테스트는 **565 passed, 5 skipped / 141.39초**다. 변경 Python 파일의 Ruff 검사를 통과했다. 첫 방문의 자동 시간대 선택 문제는 수정 전 두 경우 모두 실패, 수정 후 통과를 확인했다. 관련 AppTest·이동/화면 계측 테스트45개도 통과했다.

개발 환경의 Streamlit1.65.0 AppTest 결과다. 실제 서버는1.66.0이므로 서버의 프레임워크를 변경하지 않고 B2 Chromium 점검으로 URL history·연결 재사용·화면 배치를 확인한다. 실제 브라우저 점검을 통과했다거나 성능이 개선됐다는 결과는 아직 없다.

배포 ZIP은 실제0.16.59 압축본을 풀어 새 업데이터로 적용·재적용·원상 복귀하고, 비대상 .env 설정과 data/logs/reports/venv의 보존을 검증한다. 부하기5개 파일은 이전 ZIP과 바이트 비교로 동일함을 확인했다.
