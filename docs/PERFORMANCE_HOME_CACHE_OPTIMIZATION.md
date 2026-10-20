# 홈 캐시 공통 스냅샷 최적화 — 0.16.54

## 변경 이유와 범위

기준 시험에서 다양한 홈 키의 p95는 Locust 391.24ms / nGrinder 398.36ms였다. 0.16.54 ready 확인 이후 Locust OFF/ON 비교는 양쪽 312건 모두 200, 다양한 키 p95 397.73→61.30ms(이번 쌍에서 약 84.6% 감소), 압력 API CPU 평균 34.473→6.606% / DB 61.405→1.274%였다. Redis 측정 경계 miss/퇴출 증가는 OFF 193/68, ON 0/0이었다. ON 사전 예열 주변에는 miss/퇴출 각 1이 있고 전역 메모리 시작 상태도 달라 해석을 구분한다. [실측 결과 7절](PERFORMANCE_RESULTS_20261016.md)을 참고한다. 앞선 snapshot1은 실행 버전 불일치가 뒤늦게 확인돼 주 비교 대신 참고값으로 유지한다.

이전에는 top_limit/category_limit 조합마다 완성된 홈 응답을 캐시해, 미스마다 날짜 전체 조회·저장 분석 로딩·브리핑 구성을 반복했다. 이제 공개 홈을 최대 한도(top 20/category 100)로 한 번 만들고 **동일한 날짜·generation·시간 경계에서 공통 스냅샷 하나**를 공유한다. 각 요청에는 top_issues/categories와 category_limit/category_has_more/archive_updated_at을 다시 계산한다. all_categories·시간대 브리핑·Manager 주요 이슈·전역 updated_at은 보존한다.

| 항목 | 이전 | 공유 모드 |
| --- | --- | --- |
| 날짜별 캐시 키 | 한도 조합마다 별도 | 같은 날짜/세대/시간 경계에서 1개 |
| 여러 한도의 첫 조회 | 각 변형이 홈을 생성할 수 있음 | 첫 스냅샷 생성 이후 한도별 가공 |
| 게시/복원 무효화 | generation 변경 | 동일 |
| 현재 날짜 | refresh bucket / 기본 60초 TTL | 동일 |
| 과거 날짜 | 3,600초 TTL | 동일 |
| 예열 | 5/6/100 한도의 응답 3개 | 공통 스냅샷 1개 (`warmed=1`) |
| Redis 실패/비공개 조회 | DB 직접 조회 | 동일 |

동시에 처음 도착한 미스들을 하나로 합치는 분산 잠금은 추가하지 않았다. 처음 스냅샷 생성 비용·약 1MB 응답 전송·Redis JSON 역직렬화는 남는다. 여러 프로세스가 같은 generation을 공유해도 동일 키의 동시 최초 생성이 완전히 한 번이라는 보장은 없다.

새 홈 키만 `:snapshot-v1` 접미사를 사용한다. 기존 topic 캐시·generation·TTL·Redis 용량·Nginx 설정은 바꾸지 않는다. 기존 홈 키는 즉시 삭제되지 않고 TTL/LRU에 따라 사라진다. 따라서 Redis 전체 메모리가 적용 직후 곧바로 감소해야 한다는 기준을 쓰지 않는다.

`HOME_SHARED_SNAPSHOT_ENABLED=true`가 새 기본값이다. false로 두고 재시작하면 이전 한도별 캐시/예열 방식으로 되돌아간다. 이 설정 하나로 같은 코드에서 비교할 수 있다.

## 로컬 검증과 실제 서버 검증의 구분

- 표시 개수 20×100=2,000가지 순차 조합이 홈 생성 함수 한 번과 스냅샷 하나를 공유하고, 표시 개수·has_more·archive_updated_at·전체 목록을 보존하는지 검사했다. SQL이 단 한 문장이라는 뜻은 아니다.
- 실제 SQLite DB에 게시/미게시·미래 공개·과거/현재/미래 날짜·Manager 편집을 구성해 직접 DB 홈과 캐시 미스/적중 응답 전체가 같은지 비교했다. 한도 밖 입력의 기존 clamp도 유지한다.
- 날짜 갱신·게시/복원 무효화·세대 변경 경쟁·손상된 Redis 응답·연결 장애·ready_only=false 우회·이전 방식 전환을 검증한다.
- 실제 32GB WSL/PostgreSQL/Redis와 Windows 생성기의 OFF/ON 한 쌍 비교를 완료했다. 성능 측정 성공과 모든 출력 필드의 동등성 검증을 구분하며, 후속 내용 확인·nGrinder 결과는 아래에 기록한다.
- 후속 실제 서버 출력에서 0.16.54 / shared_snapshot True와 대표 한도 (5,100), (1,1), (20,100)의 정규화 후 전체 필드 일치를 확인했다. nGrinder ON도 312건 모두 200, 다양한 키 p95 62.06ms / 압력 API 평균 6.386%로 Locust ON 패턴을 재현했다. 회복 구간 3건은 508~615ms로 원인 미확인이다. [실측 결과 8절](PERFORMANCE_RESULTS_20261016.md)을 참고한다. 아래 정확성/nGrinder 명령은 완료한 절차 이력이며 즉시 반복할 필요는 없다.

### 이번 검증 실행 기록

변경 경로의 캐시/스냅샷 18개 테스트와 Ruff 검사가 통과했다. 전체 모음 첫 실행은 506 통과 / 4 실패 / 1 선택 시험 생략이었다. 테스트 런타임을 우회하면서 생긴 API 자식 프로세스의 fastapi 경로 누락 3건과 프로세스 종료 대기 1건을 기존 모듈이 정상 로드되는 테스트 venv에서 재검증했고, API 기동 3 + Manager/schedule 2 + 캐시 18 = 23개가 통과했다. 전체 510개 테스트의 통과를 분할 실행으로 확인했으며 하나의 전체 실행이 처음부터 모두 통과했다고 기록하지 않는다. 선택 생략은 외부 nGrinder JVM 회귀 환경을 요구하는 시험이다. 문서의 네 파일 적용·백업·재적용 거부·복구 명령도 임시 프로젝트에서 실행해 .env/data 보존을 검증했다. 테스트 환경 보정은 배포 파일이나 의존성 요구사항에 포함하지 않는다.

## 32GB Windows/WSL: 코드 적용

### 서버에서 pytest를 실행할 때

부하 발생기를 실행해 둘 필요는 없다. 32GB 서버 venv에 Playwright 선택 패키지가 없으면 브라우저 부하기 테스트 6건은 건너뛴다. 기존 테스트가 이를 필수 import하던 문제를 `tests/test_lifecycle_scenarios.py`의 fake_playwright()에서 수정했다. 전체 pytest를 실행할 때는 압축본의 최신 테스트 파일도 사용한다. 이 테스트 수정은 앱 코드나 버전을 바꾸지 않으며 Playwright/Chromium을 서버에 추가 설치할 필요도 없다.

이번 홈 캐시 변경만 확인하려면 최신 테스트 파일 두 개를 사용해 실행한다.

```bash
python -m pytest -q tests/test_feed_cache.py tests/test_home_snapshot.py
```

브라우저 관련 6건은 Playwright가 있는 환경에서 6건 통과, 없는 환경을 재현했을 때 6건 skip을 확인했다. 순수 시나리오 모델/HTTP 테스트는 이 skip 대상이 아니다. 확장 검증 중 실제 시간 0.2초를 사용하는 기존 HTTP 과부하 회복 테스트가 동시 실행에서 간헐적으로 실패했지만 단독 재실행은 통과했다. 이 타이밍 테스트 코드는 이번 선택 패키지 수정에서 변경하지 않았다.

새 압축본을 32GB Windows의 Downloads에 `progcons-news-poc.zip`이라는 이름으로 저장한다. 실제 저장 위치가 다르면 첫 명령의 ZIP 경로만 바꾼다. 기존 서비스 폴더 전체를 덮어쓰지 않고, 아래 네 파일만 적용한다. DB 스키마/볼륨·data·logs·.env·생성기 파일은 교체하지 않는다.

32GB WSL에서 기존 venv를 활성화한 뒤 실행한다.

```bash
cd /home/ckstn/progcons-news-poc
python -m zipfile -e /mnt/c/Users/ckstn/Downloads/progcons-news-poc.zip /tmp/progcons-home-snapshot-0.16.54
python - <<'PY'
import ast
import shutil
import tomllib
from pathlib import Path

source = Path('/tmp/progcons-home-snapshot-0.16.54/progcons-news-poc')
target = Path.cwd()
files = ('src/progcons/feed_cache.py', 'src/progcons/config.py',
         'src/progcons/__init__.py', 'pyproject.toml')
assert tomllib.loads((source / 'pyproject.toml').read_text())['project']['version'] == '0.16.54'
for name in files:
    assert (source / name).is_file() and (target / name).is_file(), name
    if name.endswith('.py'):
        ast.parse((source / name).read_text())
backup = target / 'backups/before-home-snapshot-0.16.54'
backup.mkdir(parents=True, exist_ok=False)
for name in files:
    saved = backup / name
    saved.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(target / name, saved)
for name in files:
    pending = (target / name).with_suffix('.snapshot-tmp')
    shutil.copy2(source / name, pending)
    pending.replace(target / name)
print('Backup:', backup)
PY
export HOME_SHARED_SNAPSHOT_ENABLED=true
python -m progcons.cli background restart api
python -m progcons.cli background restart ui
curl --max-time 5 -fsS -w '\n' http://127.0.0.1/api/ready
curl --max-time 5 -fsS -w '\n' http://127.0.0.1/_stcore/health
```

ready가 0.16.54 / database ok이고 UI health가 ok인지 확인한다. `background restart`는 현재 프로세스의 포트/추가 인자를 유지한다. backup 폴더가 이미 있으면 원본 덮어쓰기를 방지하기 위해 복사가 시작되지 않는다. 적용 중 에러가 나면 아래 복구 절차를 먼저 사용한다.

### 파일 버전과 실행 버전이 다를 때

사용자 환경에서 src/progcons/__init__.py는 0.16.54인데 Python import와 두 /ready는 0.16.52를 반환했다. 패키지 경로는 해당 프로젝트 src였고 공유 스냅샷 구현은 존재했다. .pyc 캐시 제거와 API/UI 재시작 뒤 두 /ready가 0.16.54로 일치했다. 이 증상이 재현되면 아래처럼 소스의 재생성 가능한 바이트코드만 지우고 새 Python import 및 실제 서비스를 모두 확인한다. 실행 버전을 확인하기 전에 성능 시험을 시작하지 않는다.

```bash
python - <<'PY'
from pathlib import Path
for path in Path('src/progcons').rglob('*.pyc'):
    path.unlink()
PY
python -c "import progcons; print(progcons.__file__, progcons.__version__)"
python -m progcons.cli background restart api
python -m progcons.cli background restart ui
curl --max-time 5 -fsS -w '\n' http://127.0.0.1:8000/ready
curl --max-time 5 -fsS -w '\n' http://127.0.0.1/api/ready
```

이 export는 현재 셸에서 시작/재시작하는 프로세스에 적용된다. 지속 운영 시 기존 .env의 HOME_SHARED_SNAPSHOT_ENABLED 값을 true로 맞춘다. 기본값도 true지만 환경변수 false가 있으면 우선하므로 상태를 확인한다.

16GB PowerShell에서 연결을 확인한다.

```powershell
Invoke-RestMethod http://192.168.0.78/api/ready
```

브라우저로 2026-10-10 홈·분야·주요 이슈·상세 링크와 표시 개수를 확인한다. 화면 검증 뒤 부하기 외 브라우저 조작을 멈추고 아래 시험을 시작한다.

## 양쪽: 동일 Locust 계획으로 첫 개선 측정

먼저 Locust 한 번으로 결과와 응답·서버 기록을 확인한다. 새 계획을 생성하지 않고 이미 보관한 cache-pressure-5rps.json(312건/193변형)을 그대로 쓴다. 날짜·5 peak RPS·users 5·120초·seed·identity 인코딩은 유지한다. nGrinder/Playwright를 동시에 실행하지 않는다. 수집/게시 작업 상태도 기준 시험과 동일하게 두고 시험 중 새 작업을 시작하지 않는다.

32GB WSL 새 터미널의 venv에서 기록을 시작한다.

```bash
cd /home/ckstn/progcons-news-poc
python scripts/monitor_resources.py --view all --interval 5 --output logs/performance/locust-pressure-snapshot1-server.jsonl
```

3분 무부하 후 16GB 프로젝트의 활성 venv PowerShell에서 실행한다. 생성기 코드는 이번 변경에 포함되지 않아 재설치할 필요가 없다.

```powershell
New-Item -ItemType Directory -Force reports/performance/locust-pressure-snapshot1 | Out-Null
python -m locust -f scripts/locust_read_api.py --headless --host http://192.168.0.78 --users 5 --spawn-rate 5 --workload-plan reports/performance/plans/cache-pressure-5rps.json --result-dir reports/performance/locust-pressure-snapshot1 --csv reports/performance/locust-pressure-snapshot1/native --csv-full-history --html reports/performance/locust-pressure-snapshot1/native.html --stop-timeout 15
```

종료 후 32GB 기록을 3분 더 유지하고 Ctrl+C로 종료한다. 16GB 결과 폴더 ZIP과 32GB `logs/performance/locust-pressure-snapshot1-server.jsonl`을 보관한다. 계획은 변경하지 않았다면 다시 제출하지 않아도 된다.

판정은 312건 완료·오류/생략/미기록 0·응답 필드/날짜/본문 크기·경로별 지연과 API/DB CPU·Redis miss/퇴출 증가를 함께 본다. preflight는 이전 방식에서 기준 키 하나, 공유 방식에서는 공통 스냅샷을 예열한다. 이 효과는 설계의 일부이며 결과 표본에서는 두 방식 모두 제외된다. 최초 완전 cold 생성 비용은 별도로 평가한다. 메모리 전체 합계에는 이전 캐시도 남아 있으므로 새 키만 보려면 읽기 전용으로 조회한다.

```bash
docker compose exec -T redis redis-cli --scan --pattern 'progcons:home-v14-fixed-editions:*:snapshot-v1'
```

기존 Locust pressure run1은 참고 기준값이다. 단일 순차 비교에는 캐시 이력·응답 내용·시계·다른 서버 작업의 차이가 남는다. 개선이 보이면 같은 0.16.54에서 flag false/true만 바꾼 반복 비교를 설계하고, 그 뒤 같은 계획의 nGrinder로 재확인한다. 당장 모든 UI/도구 시험을 반복하지 않는다. Redis FLUSH나 용량 증설을 비교와 섞지 않는다.

## 완료한 비교 절차: 같은 0.16.54에서 OFF / ON

2026-10-16 09:44 / 09:59 KST에 아래 한 쌍을 완료했다. 결과는 실측 문서 7절에 기록했다. 재실행 명령을 이력으로 남기며 지금 다음 단계는 이 절 아래의 응답 내용 확인이다.

첫 snapshot1은 완료했으므로 재실행하지 않는다. 다음 두 실행은 이름을 각각 `locust-pressure-ab-off1`, `locust-pressure-ab-on1`로 구분한다. 16GB 부하기·공통 계획은 그대로 사용하고, 32GB에 코드를 다시 복사할 필요는 없다.

기존 한도별 캐시가 남아 있는 상태에서 false만 켜면 예열된 변형이 재사용될 수 있다. 각 실행 전에 기존 `warm-feed-cache` 명령으로 generation을 새로 만든다. 이 명령은 DB를 수정하지 않고 캐시 세대를 바꾸고 오늘 홈을 예열한다. 시험 날짜 2026-10-10은 과거 날짜이므로 해당 새 세대에서 Locust preflight가 기준 키/공유 스냅샷을 처음 예열한다. 오늘을 시험하는 경우에는 이 설명을 그대로 적용하지 않는다. 게시·수집·다른 브라우저 조작을 두 실행 동안 멈춘 상태로 유지한다. Redis FLUSH/용량 변경/namespace 변경은 하지 않는다. 기존 세대 키는 즉시 삭제되지 않아 전역 메모리 이력은 남는다.

### A. 32GB WSL — OFF 준비와 기록

활성 venv의 프로젝트 셸에서 실행한다. ready에서 0.16.54, cache 출력에서 false, warm 결과에서 status warmed / warmed 3을 확인한다. disabled/unavailable/superseded이면 시험을 시작하지 말고 해당 출력을 확인한다.

```bash
cd /home/ckstn/progcons-news-poc
export HOME_SHARED_SNAPSHOT_ENABLED=false
python -m progcons.cli background restart api
python -m progcons.cli background restart ui
curl --max-time 5 -fsS -w '\n' http://127.0.0.1/api/ready
python -c "from progcons.config import Settings; print('shared_snapshot =', Settings().home_shared_snapshot_enabled)"
python -m progcons.cli warm-feed-cache
python scripts/monitor_resources.py --view all --interval 5 --output logs/performance/locust-pressure-ab-off1-server.jsonl
```

3분 무부하 후 16GB에서 A를 실행한다. 종료 후 서버 기록을 3분 더 유지하고 Ctrl+C로 종료한다.

### A. 16GB PowerShell — 같은 요청 계획

```powershell
New-Item -ItemType Directory -Force reports/performance/locust-pressure-ab-off1 | Out-Null
python -m locust -f scripts/locust_read_api.py --headless --host http://192.168.0.78 --users 5 --spawn-rate 5 --workload-plan reports/performance/plans/cache-pressure-5rps.json --result-dir reports/performance/locust-pressure-ab-off1 --csv reports/performance/locust-pressure-ab-off1/native --csv-full-history --html reports/performance/locust-pressure-ab-off1/native.html --stop-timeout 15
```

### B. 32GB WSL — ON 준비와 기록

A 종료 후 같은 셸에서 실행한다. ready 0.16.54, shared_snapshot true, warm 결과 status warmed / warmed 1을 확인한다. false 환경변수를 운영 셸에 남기지 않는다.

```bash
export HOME_SHARED_SNAPSHOT_ENABLED=true
python -m progcons.cli background restart api
python -m progcons.cli background restart ui
curl --max-time 5 -fsS -w '\n' http://127.0.0.1/api/ready
python -c "from progcons.config import Settings; print('shared_snapshot =', Settings().home_shared_snapshot_enabled)"
python -m progcons.cli warm-feed-cache
python scripts/monitor_resources.py --view all --interval 5 --output logs/performance/locust-pressure-ab-on1-server.jsonl
```

같이 3분 전/후 무부하를 기록한다. 이후 지속 운영하는 .env 값도 true인지 확인한다.

### B. 16GB PowerShell — 같은 요청 계획

```powershell
New-Item -ItemType Directory -Force reports/performance/locust-pressure-ab-on1 | Out-Null
python -m locust -f scripts/locust_read_api.py --headless --host http://192.168.0.78 --users 5 --spawn-rate 5 --workload-plan reports/performance/plans/cache-pressure-5rps.json --result-dir reports/performance/locust-pressure-ab-on1 --csv reports/performance/locust-pressure-ab-on1/native --csv-full-history --html reports/performance/locust-pressure-ab-on1/native.html --stop-timeout 15
```

보낼 파일은 16GB의 두 결과 폴더 ZIP과 32GB의 같은 이름 server.jsonl 두 개다. warm 명령의 결과와 ready 버전/설정 확인 출력도 남긴다. 이 한 쌍으로도 실행 순서/전역 캐시 이력을 완전히 제거하지 못하므로 변동이 크면 ON→OFF 순서의 추가 쌍을 검토한다. 최대 수용량이나 cold miss 동시 잠금 검증으로 확대하지 않는다. 응답 내용 확인은 아래 별도 절차로 수행한다.

## 완료한 응답 내용 확인 — 부하 측정이 끝난 뒤

snapshot1에서 다양한 키 body가 약 0.248% 증가해 byte 단위 응답 동일성은 확인되지 않았다. 의미가 같은 날짜 표기와 실제 필드 변화를 구별해야 한다. 부하 측정 전에 임의 조회로 계획의 다양한 키를 예열하지 않는다.

비교가 끝난 뒤 32GB에서 캐시를 우회한 DB 홈과 ON 공유 홈을 동일 날짜·한도로 직접 비교할 수 있다. 아래 명령은 서버에 저장된 데이터를 수정하지 않으며 조회한 공유 키는 예열할 수 있다. 기존 단위 테스트처럼 날짜/시간을 JSON으로 정규화하고 전체 응답을 비교한다. 312건 측정과 분리한 정확성 검사다. 결과 출력만 보관하고 뉴스 본문 전체를 콘솔에 덤프하지 않는다.

```bash
python - <<'PY'
import json
from datetime import date
import progcons
from progcons.config import Settings
from progcons.db import build_session_factory
from progcons.feed_cache import load_home_cached
from progcons.presentation_service import load_home

settings = Settings()
print('version:', progcons.__version__)
print('shared_snapshot:', settings.home_shared_snapshot_enabled)
assert progcons.__version__ == '0.16.54'
assert settings.home_shared_snapshot_enabled
factory = build_session_factory(settings.database_url, create_schema=False)
def encoded(value):
    return json.loads(json.dumps(value, default=lambda v: v.isoformat()))
for top, categories in ((5, 100), (1, 1), (20, 100)):
    day = date(2026, 10, 10)
    direct = load_home(factory, settings, top, categories, ready_only=True,
                       briefing_date=day)
    cached = load_home_cached(factory, settings, top, categories, ready_only=True,
                              briefing_date=day)
    assert encoded(direct) == encoded(cached), (top, categories)
    print('equal:', top, categories)
PY
```

이 검사는 HTTP 압축·날짜 문자열 표기까지 같다는 뜻은 아니다. 서버 데이터가 시간에 따라 변하면 차이를 먼저 확인한다. 대표 한도 세 가지의 필드 비교이며 193개 모든 변형의 내용 검증을 대신하지 않는다. 동일성 확인 후 nGrinder에서 같은 cache-pressure 계획으로 ON 측정을 수행한다.

## 되돌리기

먼저 현재 32GB WSL 셸에서 설정만 바꿔 이전 캐시 방식으로 재시작할 수 있다.

```bash
export HOME_SHARED_SNAPSHOT_ENABLED=false
python -m progcons.cli background restart api
python -m progcons.cli background restart ui
```

지속 적용하려면 .env에도 false를 반영한다. 코드 전체를 복구해야 한다면 백업한 네 파일을 복사하고 재시작한다.

```bash
python - <<'PY'
import shutil
from pathlib import Path
root = Path('/home/ckstn/progcons-news-poc')
backup = root / 'backups/before-home-snapshot-0.16.54'
files = ('src/progcons/feed_cache.py', 'src/progcons/config.py',
         'src/progcons/__init__.py', 'pyproject.toml')
assert all((backup / name).is_file() for name in files)
for name in files:
    shutil.copy2(backup / name, root / name)
PY
python -m progcons.cli background restart api
python -m progcons.cli background restart ui
```

복구는 DB·볼륨을 건드리지 않는다. 원래 버전/health로 돌아왔는지 확인한다.
