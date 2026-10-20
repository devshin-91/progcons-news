> **완료된 절차의 기록:** 기능 점검과 탐색 ABBA까지 완료했습니다. 현재 상태는 [종합 기록](PERFORMANCE_END_TO_END_20261017.md), 지금 적용은 [0.16.62 안내](OPTIMIZATION_APPLY_0_16_62.md)를 따릅니다. 아래 “미측정·다음 작업·기본 OFF”는 해당 시점의 설명입니다.

# navSmokeB3 결과·날짜 부하기 보완·재점검

## 1. 이번 실측에서 확인한 것

서버 0.16.60, Streamlit 1.66.0, UI PID 337507, run_id=navSmokeB3. 검사 시작 시각은 KST 2026-10-17 07:33:56이다. 전체 판정은 passed=false이며 날짜 입력 단계에서 멈췄다. 메뉴 최적화의 동작과 전체 기능 점검 통과 여부를 구분한다.

| 행동 | 브라우저 행동 시간 | 새 문서 | 새WebSocket | 결과 |
|---|---:|---|---:|---|
| 메뉴→정치 | 392.3716ms | 없음 | 0 | 성공 |
| 정치→상세9924 | 1459.6465ms | 없음 | 0 | 성공 |
| 뒤로 | 317.8508ms | 없음 | 0 | 성공 |
| 앞으로 | 306.6488ms | 없음 | 0 | 성공 |
| 상세 새로고침 | 1006.8115ms | 있음 | 1 | 성공 |
| 다른컨텍스트 상세URL 직접진입 | 805.2402ms | 있음 | 1 | 성공 |
| 홈 복귀 | 1005.8661ms | 있음 | 1 | 성공 |
| 날짜2026-10-10→2026-10-09 | 30초 대기 후실패 | 미판정 | 미판정 | URL이기존날짜에머묾 |

홈 신규 컨텍스트 2개와 세션 분리·날짜/시간대/테마 보존 검사도 통과했다. 메뉴·상세·history에서 문서와 연결 재사용을 실제로 확인했다. 새로고침·직접 진입·홈 복귀는 명시적인 문서 이동이므로 연결을 다시 여는 것이 정상이다.

브라우저 성공 기록 9개의 render_id가 서버 기록 9개와 일치하고, 서버 read trace_id도 조회 기록 9개와 연결된다. 모두 outcome=ok·SQL 0회·SQL 오류 0회·지연 초기화 ON·DB 엔진 미생성이다. 홈 1개와 상세 132개, 전체 133개 응답의 API/직접 조회 해시도 일치한다. 계측은 이번에 정상적으로 활성화됐다.

이 수치는 행동당 1회인 기능 점검 결과다. 같은 조건의 A/B를 수행한 것이 아니므로 개선율·처리 한계·동시 사용자 수로 해석하지 않는다. 날짜 이후 restore_date·slot·theme 검사는 미실행이다.

## 2. 날짜 입력 보완의 근거와 범위

기존 부하기는 stDateInput 내부 input에 fill하고 Enter를 눌렀다. 날짜 행동에서 URL 변경과 서버의 새 렌더가 모두 없었다. 로컬 Streamlit 1.65.0 배포 JS는 role=spinbutton 세그먼트와 stDateInputField의 onPaste 처리 경로를 사용한다. 일반 input이 실제 선택 상태를 반영하지 않을 가능성을 확인했다. 서버 1.66.0의 실제 DOM은 이번 로그에 없으므로 정확한 위젯 형태는 재점검에서 구분한다.

runner 2026-10-17.3은 세그먼트가 있으면 DateInput의 보이는 필드에 날짜 문자열의 DOM paste 이벤트를 전달한다. 앱의 붙여넣기 핸들러가 처리하도록 하며 URL·세션 상태를 직접 변경하지 않는다. 시스템 클립보드도 읽거나 수정하지 않는다. 구형 일반 입력은 보이는 input에 fill→Enter→Tab으로 확정한다. 검사 결과에 date_input_strategy를 기록한다.

기존의 URL 날짜 변경·새 성공 마커·서버 일치 검사는 유지한다. 날짜 URL로 이동해 위젯 검사를 우회하지 않는다. 프로그램으로 붙여넣는 위젯 경로의 검증이며 실제 키보드 타이핑·캘린더 마우스 선택 전체 UX를 검증했다는 뜻은 아니다. 실제 Chromium 결과가 통과하기 전에는 날짜 실패가 해결됐다고 단정하지 않는다.

## 3. 이번 적용은 16GB만

| 환경 | 적용 |
|---|---|
| 32GB | 기존0.16.60 API/UI·navSmokeB3 계측을그대로유지. 업데이트·재시작불필요 |
| 16GB | scripts/bench_streamlit_ui.py, scripts/check_session_navigation.py 두파일만교체 |

0.16.61 ZIP은 수정 부하기와 기록을 포함하는 통합 보관본이다. 이번에는 32GB에 적용하지 않는다. streamlit_app.py와 src/progcons의 실행 로직은 0.16.60과 동일하며 패키지 버전 선언만 보관본에서 61로 올렸다. 서버 실측 버전은 계속 60이다. 현재 기능 점검은 서버 버전 61을 요구하지 않는다.

ZIP을 16GB Windows Downloads에 저장하고 프로젝트 PowerShell에서 실행한다. 기존 부하기 두 파일은 시각을 붙인 백업 폴더에 보존한다.

```powershell
Set-Location C:\Users\ckstn\Music\progcons-news-poc-2\progcons-news-poc
$archive = "$env:USERPROFILE\Downloads\progcons-news-poc-0.16.61-date-runner.zip"
@'
import sys
from datetime import datetime, timezone
from pathlib import Path
from zipfile import ZipFile
files = ('scripts/bench_streamlit_ui.py', 'scripts/check_session_navigation.py')
with ZipFile(sys.argv[1]) as z:
    assert '__version__ = "0.16.61"' in z.read('progcons-news-poc/src/progcons/__init__.py').decode()
    data = {name: z.read('progcons-news-poc/' + name) for name in files}
backup = Path('backups') / ('date-runner-' + datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S%fZ'))
for name in files:
    p = Path(name)
    if p.exists():
        old = backup / name
        old.parent.mkdir(parents=True, exist_ok=True)
        old.write_bytes(p.read_bytes())
for name, content in data.items():
    p = Path(name)
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(content)
print('GENERATOR FILES UPDATED:', len(files), 'BACKUP:', backup)
'@ | .\venv\Scripts\python.exe - $archive
```

print는 PowerShell 한글 파이프 인코딩 문제를 피하려고 영문이다. 16GB의 .env·DB·서비스는 변경하지 않는다.

## 4. 재점검

32GB가 여전히 navSmokeB3로 계측 중이라는 전제다. 라벨은 navSmokeB3 그대로 두고 출력 폴더만 새로 만든다. 기존 B3 결과는 덮어쓰지 않는다.

```powershell
.\venv\Scripts\python.exe scripts/check_session_navigation.py `
  --base-url http://192.168.0.78/ --briefing-date 2026-10-10 `
  --expect-navigation session --run-label navSmokeB3 --headed `
  --output-dir reports/performance/nav-smokeB3-datefix1
```

브라우저를 중간에 닫지 않고 결과를 기다린다. runner_version=2026-10-17.3, date_input_strategy, passed와 cleanup_errors를 확인한다. 날짜 검사가 실패해도 기록을 보존하고 보낸다. 이번 변경에서 앱 UI·헤더 배치·Navigation 옵션은 바꾸지 않는다.

| 환경 | 보낼자료 |
|---|---|
| 16GB | reports/performance/nav-smokeB3-datefix1/ 폴더전체ZIP |
| 32GB | logs/performance/nav-smokeB3-server.jsonl 전체파일을다시복사 |
| 32GB | logs/performance/nav-smokeB3-reads.jsonl 전체파일을다시복사 |

서버 파일은 같은 이름에 새 실행이 추가된다. 기존 실행과 새 실행을 브라우저 render_id와 시각으로 구분한다. 이미 받은 nav-smokeB3-parity.json은 다시 보내지 않아도 된다. 누적 로그가 0으로 돌아오기를 기다리거나 기존 기록을 삭제하지 않는다.

## 5. 성능 A/B로 넘어갈 조건

전체 기능 점검 passed=true를 먼저 확인한다. 후속 A/B는 서버 버전·부하기 버전·데이터·계획을 각 조건에서 동일하게 고정한다. 현재 서버 60을 유지한다면 네 실행 모두 60, runner 2026-10-17.3으로 진행한다. 이후 서버 61로 갱신한다면 네 실행 모두 61로 고정한다. 이전 기능 smoke는 A1을 대신하지 않는다.

## 6. 배포 전 검증

전체 테스트 **568 passed, 5 skipped / 142.25초**, 변경 Python 파일 Ruff 통과. 관련 이동·시나리오 테스트 33개가 통과했다. 세그먼트 위젯은 paste 이벤트를 선택하고 일반 위젯은 보이는 input만 선택하는지, 날짜를 직접 URL로 변경하지 않는지 대역 테스트로 확인했다. 실제 Chromium의 날짜 처리 결과는 후속 점검 대상이다.

배포 ZIP은 0.16.60에서 실제 업데이터를 사용한 적용·재적용·원상 복귀와 설정/데이터/로그/보고서/가상환경 보존을 확인한다. 이는 보관본의 업데이터 검증이며 이번에 32GB 서버 갱신이 필요하다는 뜻은 아니다.
