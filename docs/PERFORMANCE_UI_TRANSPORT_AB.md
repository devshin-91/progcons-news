# Streamlit API 경유 / 공통 함수 직접 호출 A/B — 0.16.55

2026-10-17 갱신: **실제 A1r2→B1→B2→A2 측정 완료.** [결과 보고서](API_DB_READ_PATH_AB_RESULTS_20261017.md)를 따른다. 아래 0.16.55 적용 절차는 당시 이력이다. 현재 0.16.57 적용은 [검증된 최적화 적용](OPTIMIZATION_APPLY_0_16_57.md) 절차를 사용한다. 새 개선율을 이전 홈 캐시 최적화의 84.59%와 합치거나 곱하지 않는다.

## 1. 실제 코드를 확인한 결과

기존 0.16.54에 이미 두 경로와 전환 설정이 있었다. API를 거치지 않으면 공유 캐시를 사용할 수 없다는 앞선 설명은 부정확했다. **LocalBackend와 FastAPI는 같은 feed_cache 함수를 사용한다.** 따라서 새 조회 계층을 중복 구현하거나 기본 운영 모드를 임의로 바꾸지 않았다.

| 기능 | Streamlit 내부 호출 | API 경유 | 공통 경로 |
| --- | --- | --- | --- |
| 홈·브리핑·분야 목록 | `LocalBackend.home()` | `GET /home` | `load_home_cached()` → Redis / DB fallback |
| 상세·저장된 의견·그래프 | `LocalBackend.page()` | `GET /topics/{id}/page` | `load_page_cached()` → Redis / DB fallback |
| 분리된 상세/의견/기사 프레이밍 | LocalBackend의 topic/opinion/article_framings | 해당 읽기 API | 각각 같은 캐시 함수; 현재 UI는 page 묶음 사용 |
| 내부 수집·분석·예약 | 기존 서비스·DB 접근 | 이번 변경 대상 아님 | 트랜잭션·게시/무효화 유지 |
| 관리 쓰기 | 기존 관리 서비스/API | 기존 경로 유지 | 이번 읽기 비교에 쓰기·LLM 호출 포함하지 않음 |
| 외부 브라우저·향후 React | HTTP API | API 유지 | 외부 사용자에게 DB 연결을 넘기는 변경 없음 |

```mermaid
flowchart TD
    ui["Streamlit · 32GB WSL"] -->|"A: 내부 HTTP"| api["FastAPI :8000"]
    ui -->|"B: Python 직접 호출"| service["공통 홈 / 상세 캐시 함수"]
    api --> service
    service --> redis["Redis 공통 스냅샷"]
    service --> db["PostgreSQL · 미스 / 장애 시"]
```

`PROGCONS_UI_FORCE_API=true`는 A, false는 B다. 미지정이면 `PROGCONS_API_URL`이 있을 때 API, 없으면 로컬이다. 데모 모드는 별도다. 이번 시험은 research의 실제 복원 DB를 사용하며 기존 실행 프로필은 유지한다. A의 내부 API URL을 `http://127.0.0.1:8000`으로 고정하고 **16GB는 A/B 모두 같은 LAN Nginx `http://192.168.0.78/`로 접속**한다.

B는 캐시를 없앤 raw SQL 모드가 아니다. 순수 SQL 우회는 캐시/조회 비용까지 함께 바뀌므로 별도 실험으로 분리한다. 현재 공개 UI의 홈과 상세가 첫 비교 범위다.

## 2. 추가한 기능과 측정 범위

| 항목 | 동작 |
| --- | --- |
| 선택 계측 | `PROGCONS_READ_TRACE_FILE`이 비어 있으면 꺼짐. 기본 조회 모드·TTL·Redis 정책 변경 없음 |
| UI 기록 | 실제 `api/local` 모드, home/topic_page 조회 시간, 실행 태그·버전·PID·식별자 |
| API 기록 | home/page의 공통 함수 실행 시간·SQL 횟수/시간. UI의 trace ID를 헤더로 전달해 연결 |
| SQL 관측 | SQLAlchemy cursor 실행 횟수·합산 시간·오류 수. 쿼리문·파라미터·응답 원문·접속 정보 기록 안 함 |
| 브라우저 | `perf_counter()` 측정, run-label·입력 계획 지문·실제 행동 후 URL 추가. 방문 동작·기존 seed 모델 유지 |
| 동일성 검사 | API와 로컬의 정규화 후 전체 필드 hash 비교. 홈 5/100 및 해당 날짜의 선택/all 상세 페이지 |
| A/B 판정 | 같은 입력·실제 방문/행동/URL·완료 수·실제 모드·API 연결 로그·백엔드 설정 지문·버전 확인 |

UI A의 시간은 HTTP 전송·응답 수신·JSON 파싱을 포함한다. UI B는 직접 함수 호출이다. API 쪽 span은 캐시/DB 함수 실행만 감싸며 JSON 응답 직렬화와 네트워크를 포함하지 않는다. **UI A/B를 같은 범위끼리 비교**하고 API span은 내부 원인 분해에만 쓴다. 로그 쓰기 자체는 기록한 duration 밖이지만 전체 렌더에는 작은 추가 비용이 있으므로 A/B 모두 동일하게 켠다.

SQL 시간은 cursor execute를 감싼 값이다. 결과 fetch·ORM 가공·pool 대기·전체 트랜잭션 시간·driver pre-ping 전체를 의미하지 않는다. UI A의 SQL 값 null은 API 프로세스에서 관찰해야 한다는 뜻이다. B에서 관측한 0은 이 호출에 SQLAlchemy 문장이 없었다는 뜻이며 단독으로 Redis hit를 입증하지 않는다. Redis 전역 카운터·기존 서버 기록도 함께 본다.

설정 지문은 DB/Redis 식별·스냅샷·게시 관련 주요 값의 hash다. 데이터 내용이나 generation/현재 캐시 상태·모든 설정을 같다고 증명하지 않는다. SQL listener는 Engine당 한 번 설치하고 요청별 ContextVar로 동시 기록을 분리한다. 기록 실패는 조회 결과를 바꾸지 않고 경고한다. 잘린 JSONL은 비교 도구에서 실패 처리한다.

## 3. 적용 전 보관 — 양쪽의 역할

| 32GB WSL | 16GB Windows |
| --- | --- |
| 0.16.55 서버 코드와 trace 모듈·검사 도구 반영 | 브라우저 runner·비교 도구 두 파일 반영 |
| API/UI 기동과 실제 모드 전환, DB/Redis 동일하게 유지 | 같은 LAN URL·날짜·seed·일정으로 브라우저만 실행 |
| read trace + 자원 모니터 + parity 결과 보관 | ui-summary/events/visits + scenario-plan 보관 |

DB 재복원, Redis FLUSH, 새 수집·분석, Locust/nGrinder 재설치는 필요 없다. 다른 부하기는 종료한다. 기존 `PROGCONS_UI_FORCE_API`, `PROGCONS_API_URL`, `HOME_SHARED_SNAPSHOT_ENABLED`의 실행 환경/설정값을 적어 두어 종료 후 복귀할 수 있게 한다. Windows/WSL CPU 여유와 수집 활동도 기록한다. .env와 운영 데이터는 덮어쓰지 않는다.

### 3.1. 32GB: 0.16.54에서 필요한 파일만 적용

Downloads에 최신 ZIP을 `progcons-news-poc-0.16.55-ui-ab.zip`으로 저장한다. 아래는 원래 서버 위치 기준이다. 현재 코드가 이미 0.16.55라면 지정한 11개 파일이 ZIP과 모두 일치하는지 검사하고 재적용 없이 종료한다. 버전만 0.16.55이고 파일이 다르면 불일치 목록을 표시하고 중단한다. 다른 기준 버전에서 버전 검사를 삭제하거나 값을 임의로 바꾸지 않는다.

```bash
cd /home/ckstn/progcons-news-poc
source venv/bin/activate
python -m progcons.cli background stop ui
python -m progcons.cli background stop api
python - <<'PY'
import ast
import shutil
import tomllib
from pathlib import Path
from zipfile import ZipFile

target = Path.cwd()
archive = Path('/mnt/c/Users/ckstn/Downloads/progcons-news-poc-0.16.55-ui-ab.zip')
files = ('streamlit_app.py', 'src/progcons/api.py', 'src/progcons/ui_support.py',
         'src/progcons/config.py', 'src/progcons/read_trace.py',
         'src/progcons/__init__.py', 'pyproject.toml',
         'scripts/check_ui_transport.py', 'scripts/compare_ui_transport.py',
         'tests/test_ui_connection.py', 'tests/test_ui_transport_ab.py')
current_version = tomllib.loads((target / 'pyproject.toml').read_text())['project']['version']
with ZipFile(archive) as z:
    broken = z.testzip()
    if broken:
        raise SystemExit(f'ZIP CRC 오류: {broken}; 교체하지 않았습니다.')
    source_version = tomllib.loads(z.read('progcons-news-poc/pyproject.toml').decode())['project']['version']
    if source_version != '0.16.55':
        raise SystemExit(f'ZIP 버전은 {source_version}입니다. 0.16.55 ZIP이 필요하며 교체하지 않았습니다.')
    payloads = {name: z.read('progcons-news-poc/' + name) for name in files}
if current_version == '0.16.55':
    differences = [name for name, data in payloads.items()
                   if not (target / name).is_file() or (target / name).read_bytes() != data]
    if not differences:
        print('0.16.55 파일 11개가 이미 모두 일치합니다. 재적용 생략; 4절 재시작/ready 확인으로 진행하세요.')
        raise SystemExit(0)
    raise SystemExit('디스크 버전은 0.16.55지만 파일이 다릅니다. 교체하지 않았습니다. 불일치: '
                     + ', '.join(differences))
if current_version != '0.16.54':
    raise SystemExit(f'현재 폴더: {target} / 디스크 버전: {current_version}. '
                     '이 절차는 0.16.54 기준입니다. 교체하지 않았습니다.')
for name, data in payloads.items():
    if name.endswith('.py'):
        ast.parse(data.decode(), filename=name)
backup = target / 'backups/before-ui-transport-0.16.55'
backup.mkdir(parents=True, exist_ok=False)
missing = []
for name in files:
    old = target / name
    if old.exists():
        saved = backup / name
        saved.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(old, saved)
    else:
        missing.append(name)
(backup / 'new-files.txt').write_text('\n'.join(missing))
for name, data in payloads.items():
    destination = target / name
    destination.parent.mkdir(parents=True, exist_ok=True)
    pending = destination.with_suffix(destination.suffix + '.ui-ab-tmp')
    pending.write_bytes(data)
    pending.replace(destination)
print('applied 0.16.55; backup:', backup)
PY
```

### 기존 명령에서 14번째 줄 AssertionError가 발생한 경우

초기 안내의 14번째 Python 줄은 **디스크 pyproject.toml 버전이 0.16.54인지 확인하는 조건**이었다. 실패하면 그 실행에서는 ZIP 열기·백업 생성·파일 교체 전에 중단된다. 다만 그 앞에서 실행한 stop ui/api는 이미 적용됐을 수 있다. 이 오류만으로 API 실행 버전이나 ZIP 버전을 알 수는 없다.

이미 ZIP을 덮어썼거나 부분 적용한 경우, 다른 프로젝트 폴더·이전 버전에서 실행한 경우 모두 가능하다. 아래 읽기 전용 확인으로 실제 값을 본다.

```bash
cd /home/ckstn/progcons-news-poc
python - <<'PY'
import tomllib
from pathlib import Path
from zipfile import ZipFile

root = Path.cwd()
print('현재 폴더:', root)
print('디스크 버전:', tomllib.loads((root / 'pyproject.toml').read_text())['project']['version'])
files = ('streamlit_app.py', 'src/progcons/api.py', 'src/progcons/ui_support.py',
         'src/progcons/config.py', 'src/progcons/read_trace.py',
         'src/progcons/__init__.py', 'pyproject.toml',
         'scripts/check_ui_transport.py', 'scripts/compare_ui_transport.py',
         'tests/test_ui_connection.py', 'tests/test_ui_transport_ab.py')
with ZipFile('/mnt/c/Users/ckstn/Downloads/progcons-news-poc-0.16.55-ui-ab.zip') as z:
    print('ZIP 버전:', tomllib.loads(z.read('progcons-news-poc/pyproject.toml').decode())['project']['version'])
    different = [name for name in files if 'progcons-news-poc/' + name not in z.namelist()
                 or not (root / name).is_file()
                 or (root / name).read_bytes() != z.read('progcons-news-poc/' + name)]
print('ZIP과 다른/없는 파일:', different if different else '없음 — 11개 모두 일치')
PY
```

디스크/ZIP 모두 0.16.55이고 11개가 일치하면 파일 재적용은 필요 없다. 4절 API 시작 및 두 ready 0.16.55 확인으로 진행한 뒤 5절에서 UI를 시작한다. 파일이 다르거나 다른 버전이면 이 출력으로 현재 상태를 먼저 구분하고, 버전 문자열만 고쳐 검사를 통과시키지 않는다. API의 기존 프로세스가 새 디스크 파일을 자동 로드했다고 가정하지 않는다.

### 3.2. 16GB: 생성기 두 파일만 적용

새 ZIP도 해당 노트북 Downloads에 둔다. 프로젝트 루트 PowerShell에서 실행한다. 백업 폴더가 이미 있으면 기존 작업을 확인하고 이 적용을 반복하지 않는다.

```powershell
Set-Location C:\Users\ckstn\Music\progcons-news-poc-2\progcons-news-poc
$unpacked = Join-Path $env:TEMP 'progcons-ui-ab-0.16.55'
Expand-Archive -LiteralPath "$env:USERPROFILE\Downloads\progcons-news-poc-0.16.55-ui-ab.zip" -DestinationPath $unpacked -Force
$sourceRoot = Join-Path $unpacked 'progcons-news-poc'
$backup = Join-Path $PWD 'backups\before-ui-transport-0.16.55'
New-Item -ItemType Directory -Path $backup -ErrorAction Stop | Out-Null
Copy-Item scripts\bench_streamlit_ui.py (Join-Path $backup 'bench_streamlit_ui.py')
Copy-Item (Join-Path $sourceRoot 'scripts\bench_streamlit_ui.py') scripts\bench_streamlit_ui.py -Force
Copy-Item (Join-Path $sourceRoot 'scripts\compare_ui_transport.py') scripts\compare_ui_transport.py -Force
.\venv\Scripts\Activate.ps1
```

추가 의존성은 없다. 설치가 아직 안 된 경우에만 [기존 Playwright/Chromium 준비](PERFORMANCE_CASE_STUDY_20261016.md#4-생성기-설치와-실행-준비)를 따른다. 반영 확인:

```powershell
python scripts/bench_streamlit_ui.py --help
python scripts/compare_ui_transport.py --help
```

## 4. 공통 준비: 32GB API를 관측 상태로 시작

서버 프로젝트·활성 venv의 Bash에서 실행한다. 이 실험은 WSL 로컬 파일 JSONL을 기준으로 한다. Nginx·DB·Redis는 유지한다.

```bash
export HOME_SHARED_SNAPSHOT_ENABLED=true
export PROGCONS_READ_TRACE_FILE="$PWD/logs/performance/ui-transport-ab-reads.jsonl"
export PROGCONS_READ_TRACE_RUN=api-observer
python -m progcons.cli background start api --host 0.0.0.0 --root-path /api
curl --max-time 5 -fsS -w '\n' http://127.0.0.1:8000/ready
curl --max-time 5 -fsS -w '\n' http://127.0.0.1/api/ready
```

두 ready에서 version 0.16.55와 database ok를 확인한다.

이전 .pyc 문제처럼 구버전이 남으면 로드 경로를 확인하고 프로젝트 src의 .pyc만 제거한 뒤 API/UI를 재시작한다.

별도 셸에서 환경변수만 바꿔도 이미 실행 중인 API/UI에는 반영되지 않는다. 아래 UI 전환에서도 반드시 재시작한다.

## 5. 각 실행의 32GB 준비 — A1 예시

같은 셸에서 API 경유 A1을 지정한다. API는 앞에서 기동한 상태를 유지하고 UI만 전환한다. 태그를 바꾸기 전 이전 실행의 방문과 회복 관측이 끝났는지 확인한다.

```bash
export PROGCONS_API_URL=http://127.0.0.1:8000
export PROGCONS_UI_FORCE_API=true
export PROGCONS_READ_TRACE_RUN=A1
export PROGCONS_READ_TRACE_FILE="$PWD/logs/performance/ui-transport-ab-reads.jsonl"
python -m progcons.cli background stop ui
python -m progcons.cli warm-feed-cache
python scripts/check_ui_transport.py --api-url http://127.0.0.1:8000 --briefing-date 2026-10-10 --all-pages --output-json reports/performance/ui-transport-A1-parity.json
python -m progcons.cli background start ui --server.address=0.0.0.0 --server.headless=true
curl --max-time 5 -fsS -w '\n' http://127.0.0.1/_stcore/health
```

parity의 equal true와 checked_pages가 0보다 큰지 확인한다. all-pages는 기본 상한 200개를 넘으면 조용히 잘라내지 않고 중단한다. 필요하면 실제 건수를 확인하고 --max-pages를 명시한다.

warm-feed-cache는 generation을 갱신하고 현재 날짜 홈을 준비한다. 대상은 과거 날짜이므로 뒤의 parity 검사로 **10월 10일 홈과 모든 공개 page를 같은 절차로 예열**한다. FLUSH나 재복원은 하지 않는다. Redis가 중단됐다면 DB fallback이 가능하므로 실제 SQL·Redis 카운터도 확인한다.

수동 브라우저 조회도 같은 측정 태그에 섞이므로 시험 중 다른 브라우저 세션을 열어 두지 않는다. UI 자동 refresh 자체는 포함된다.

별도 32GB WSL 터미널에서 새 서버 기록을 시작한다.

```bash
cd /home/ckstn/progcons-news-poc
source venv/bin/activate
python scripts/monitor_resources.py --view all --interval 5 --output logs/performance/ui-transport-A1-server.jsonl
```

무부하 3분을 기록한 뒤 16GB를 실행한다. 서버 모니터는 종료 뒤 3분까지 유지하고 Ctrl+C로 종료한다. trace 파일은 API/UI가 같은 경로에 계속 append한다. 원본을 보관하고 새 반복 세트에는 새 trace 파일명을 사용한다.

## 6. 16GB 브라우저 실행 — A1 예시

```powershell
python scripts/bench_streamlit_ui.py --base-url http://192.168.0.78/ --briefing-date 2026-10-10 --scenario growth --headed --users 5 --visits 12 --timeline-seconds 180 --seed 42 --run-label A1 --output-dir reports/performance/ui-transport-A1
```

run-label은 실행 식별용이며 **서버의 모드를 원격 변경하거나 증명하는 옵션이 아니다.** 실제 모드는 서버 trace로 확인한다. 기존 결과 파일이 있으면 새 폴더명을 사용한다. 생성기 0.16.55 패키지를 전체 설치할 필요는 없으며 UI runner 버전은 `2026-10-16.2`로 표시된다. 공통 API 계획 버전의 같은 문자열과는 별개다.

처음에는 A1 한 번의 결과·trace·자원 기록을 확인한다. **이어서 B1 → B2 → A2**로 반복한다. 각 실행의 5절 준비·3분 무부하·동일 CLI·3분 회복을 유지하고 아래 값만 바꾼다.

| 실행 | 32GB FORCE_API | 32GB READ_TRACE_RUN / 16GB run-label | 파일명 접미사 |
| --- | --- | --- | --- |
| A1 | true | A1 | A1 |
| B1 | false | B1 | B1 |
| B2 | false | B2 | B2 |
| A2 | true | A2 | A2 |

`PROGCONS_API_URL`, 공유 스냅샷 true, 데이터·캐시 준비 방식·날짜·UI refresh·users·visits·seed·headed는 유지한다. 각 UI 전환은 stop/start로 새 설정을 로드한다. warm/동일성 검사·모니터 출력 파일도 각 태그로 바꾼다. max context·실제 도착 지연·생략을 확인한다. A/B의 실제 방문/행동 URL이 달라졌다면 그대로 유효 비교로 인정하지 않는다.

## 7. 파일 수집과 자동 비교

32GB에서는 다음을 보관한다.

- `logs/performance/ui-transport-ab-reads.jsonl` — 네 실행의 누적 UI/API trace
- `logs/performance/ui-transport-{A1,B1,B2,A2}-server.jsonl` — 실행별 자원 기록
- `reports/performance/ui-transport-{A1,B1,B2,A2}-parity.json` — 홈/전체 page 동일성·예열 결과

16GB에서는 `reports/performance/ui-transport-{A1,B1,B2,A2}/` 네 폴더 전체를 보관한다. scenario-plan, ui-summary, ui-events, ui-visits가 필요하다. 32GB의 누적 trace를 16GB 프로젝트의 `reports/performance/ui-transport-ab-reads.jsonl`로 복사한다. 이 복사는 사용 중인 파일 전송 방법을 쓰며 모니터 파일까지 자동 복사되는 것은 아니다.

16GB PowerShell:

```powershell
python scripts/compare_ui_transport.py --a reports/performance/ui-transport-A1 --b reports/performance/ui-transport-B1 --a-trace reports/performance/ui-transport-ab-reads.jsonl --b-trace reports/performance/ui-transport-ab-reads.jsonl --output-json reports/performance/ui-transport-pair1.json
python scripts/compare_ui_transport.py --a reports/performance/ui-transport-A2 --b reports/performance/ui-transport-B2 --a-trace reports/performance/ui-transport-ab-reads.jsonl --b-trace reports/performance/ui-transport-ab-reads.jsonl --output-json reports/performance/ui-transport-pair2.json
```

출력은 다음처럼 해석한다.

| 필드 | 판정 |
| --- | --- |
| eligible_for_comparison | true여야 이 쌍의 개선율 계산. false/exit 2이면 issues를 먼저 확인 |
| browser_actions_ms | home/menu/detail/reload별 성공 표본·평균·p50/p95/p99 |
| browser_p95_reduction_percent | `(A p95 - B p95) / A p95 ×100`; 양수는 B가 빠름, 음수는 악화 |
| ui_reads | UI의 실제 조회 시간. A API 왕복 전체와 B 함수 직접 호출 비교 |
| backend_reads | A는 trace ID로 연결한 API 함수, B는 로컬 함수의 SQL 실행 횟수·시간 |

방문 실패·생략·취소·상세 누락, 다른 계획/실제 URL, 실제 모드 불일치, API 연결 trace 부재·중복, 다른 백엔드 설정/버전이면 개선율을 내지 않는다. 설정 파일이 같다는 이유만으로 조건 통과를 추정하지 않는다. trace는 자동 refresh도 포함하므로 브라우저 행동과 1:1 개수가 아닐 수 있다. parity 결과와 자원 로그는 별도로 대조하며 이 도구가 자동 합격 처리하지 않는다.

API CPU 감소가 UI CPU 증가로 이동한 것인지 둘 다 본다. process CPU 합과 DB CPU, RSS·Swap, Redis 변화, 부하 뒤 회복을 확인한다. 실제 샘플 간격은 기존처럼 약 8초일 수 있고 서로 다른 PC의 UTC 동기화와 서버 시계 드리프트를 가정하지 않는다. 평균 CPU를 요청별 SQL 시간처럼 해석하지 않는다.

두 쌍의 p95와 개선율이 비슷한 방향인지 보고 실행 간 범위를 제시한다. 작은 표본 p99는 안정적 추정이 아니며 한 쌍이나 두 쌍만으로 통계적 유의성·최대 용량을 주장하지 않는다. 차이가 작으면 추가 반복으로 분산을 확인하고 실용적 개선이 있는지 판단한다. Locust/nGrinder는 외부 API 회귀 확인용이며 이 UI 내부 경로 A/B의 대체 측정이 아니다.

## 8. 종료와 되돌리기

성능 결과를 확인하기 전 B가 무조건 빠르다고 가정해 운영 모드를 변경하지 않는다. 원래 기록한 FORCE_API/API_URL 설정으로 돌아간다. 진단을 끄려면 `.env`의 trace 설정이 비어 있는지 확인하고, 현재 셸에서 내보낸 trace 변수를 해제한 뒤 API/UI를 재시작한다. trace 파일은 결과로 보관한다.

```bash
unset PROGCONS_READ_TRACE_FILE PROGCONS_READ_TRACE_RUN
python -m progcons.cli background stop ui
python -m progcons.cli background stop api
python -m progcons.cli background start api --host 0.0.0.0 --root-path /api
python -m progcons.cli background start ui --server.address=0.0.0.0 --server.headless=true
curl --max-time 5 -fsS -w '\n' http://127.0.0.1/api/ready
```

코드 자체를 0.16.54로 복구해야 한다면 서비스를 중지하고 3.1절 백업의 원본 파일만 같은 상대 위치에 되돌린다. new-files.txt의 신규 파일은 삭제할 수 있다. .env/data/DB와 결과 로그는 변경하지 않는다. 16GB runner는 그 노트북의 별도 백업에서 복구한다. B→A 모드 전환만 필요하면 코드를 되돌리지 않아도 된다.

## 9. 검증 기록과 제한

관련 회귀 검사 **98개 통과**, 변경 Python 파일 Ruff 통과. 전체 프로젝트 모음을 모두 실행했다는 의미는 아니다. 캐시/설정/UI 연결/자동 refresh/브라우저 시나리오/API 기동/신규 계측과 비교 도구의 범위를 검사했다.

코드상 공통 함수·기존 true/false 전환을 확인했고, 실제 FastAPI TestClient/SQLite와 로컬 호출의 전체 응답 일치, 공유 Redis 대역을 통한 API 예열 후 로컬 SQL 0, Redis 없는 DB fallback, trace ID 연결을 검증했다. SQL 오류·동시 요청별 분리·기록 실패 시 조회 보존, Streamlit AppTest의 두 모드·오류 처리도 검사했다. 확장 자동 refresh 회귀에서 계측을 껐는데도 DB factory 속성을 접근하던 문제를 발견해, 활성 span이 있을 때만 접근하도록 수정한 뒤 관련 98개 전체를 재실행했다. 실제 방문/설정/trace가 다른 비교를 거절하는 회귀 검사와 기존 캐시·UI 시나리오 검사를 수행했다.

이 환경의 원래 테스트 venv 실행 경로가 복원 뒤 유효하지 않아 현재 Python의 별도 테스트 venv에서 기존 의존성을 재사용했다. 처음 PYTHONPATH만 주입한 실행의 API 자식 프로세스 3건은 fastapi 경로 누락으로 실패했고, 별도 venv에서 재검증했다. 배포 의존성이나 사용자 테스트를 우회하도록 변경하지 않았다.

문서의 서버 파일 적용·백업·재적용 거절·복구 절차도 임시 프로젝트에서 실행해 .env/data 보존을 확인했다.

Playwright의 실제 Chromium 바이너리가 이 작업 환경에 없어 새 runner의 실제 브라우저 부하는 여기서 실행하지 않았다. 브라우저 모델 대역 및 실제 Streamlit AppTest/API/DB 검증과 사용자 두 노트북의 성능 실측을 구분한다. **실측 개선율은 대기 상태**이며 원래 3단계 결과·0.16.54 캐시 성과는 [기존 결과](PERFORMANCE_RESULTS_20261016.md)에 유지한다.
