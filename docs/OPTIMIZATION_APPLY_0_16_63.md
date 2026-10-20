> 0.16.64 무료 라우터 업그레이드는 `FREE_FIRST_LUNA_BATCH.md`와 전용 `apply_free_llm_update.py`를 사용한다. 이 문서의 ZIP 적용 도구는 0.16.63용이다.

> **0.16.62 적용 도중 AttributeError가 났다면:** 파일·.env는 이미 적용됐고 확인 코드가 잘못된 것입니다. 현재 0.16.62를 계속 사용해도 됩니다. 이번 0.16.63은 안내의 설정 검사와 회귀 검증을 보완한 후속판이며 조회·UI 구현 변경은 없습니다.

# 0.16.63: 검증된 조회·탐색 설정 적용

**현재 두 노트북 구성에서 실행할 배포 절차다.** 완료된 A1r2/B1/B2/A2 부하를 다시 실행하지 않는다. 실제 장비 적용은 사용자가 아래 명령으로 수행하며 압축본 생성만으로 서버 설정이 바뀌지는 않는다.

## 1. 어디에 적용하는가

| 장비 | 이번 작업 |
|---|---|
| 32GB Windows의 WSL2 Ubuntu 서버 | 0.16.63 파일과 기존 `.env`의 최적화 7항목 병합, API/UI 재시작 |
| 16GB Windows 부하기 | 이미 runner 2026-10-17.3이면 추가 적용·부하 실행 불필요 |
| 별도 프론트엔드 압축본 | 변경 없음 |

현재와 같은 API/UI/DB/Redis 동거 구성을 대상으로 한다. 별도 호스트 UI에 DB 권한이 없는 구성은 `PROGCONS_UI_FORCE_API=true`가 필요하므로 이 동거형 설정을 그대로 적용하지 않는다.

## 2. 바뀌는 설정과 보존 항목

| 항목 | 적용값 |
|---|---|
| HOME_SHARED_SNAPSHOT_ENABLED | true |
| PROGCONS_UI_FORCE_API | false |
| PROGCONS_LOCAL_BACKEND_LAZY | true |
| PROGCONS_UI_SESSION_NAVIGATION | **true** |
| PROGCONS_READ_TRACE_FILE / RUN | 빈 값 |
| PROGCONS_SCREEN_TRACE_FILE | 빈 값 |

`.env.example`을 기존 `.env`에 통째로 덮어쓰지 않는다. 업데이트 스크립트가 다른 DB 주소·암호·API 키·모델·일정·연구 설정을 보존하고 위 항목만 중복 없이 바꾼다. 변경 전 파일과 `.env`를 `backups/reader-init-0.16.63-시각/`에 보관하고 반환된 경로를 출력한다. data·logs·reports·venv·DB 볼륨을 교체하거나 DB 스키마를 수정하지 않는다.

0.16.55~0.16.62 및 동일한 0.16.63 checkout에 적용할 수 있다. 과거 성능 실측은 서버 0.16.54~0.16.60/부하기 0.16.61 시점의 결과다. 0.16.63는 문서·배포 설정을 통합한 버전이며 새 성능 수치를 추가하지 않는다. 애플리케이션 조회·화면 구현은 0.16.61과 같고 버전 표기만 갱신했다.

## 3. 32GB에서 적용 — 이 블록만 실행

파일을 32GB Windows Downloads에 `progcons-news-poc-0.16.63-performance-consolidated.zip`으로 저장한다. 다운로드가 다른 이름으로 저장됐으면 아래 `archive` 한 줄을 실제 이름으로 수정한다. 기존 모니터는 Ctrl+C로 종료하고 양쪽 앱 탭을 닫는다.

아래 괄호 블록은 실패하면 다음 단계로 이어지지 않는다. 긴 블록 전체를 붙여넣는다. 이번에는 캐시를 기다리는 고정 시각 조건·부하용 TTL 예열이 필요 없다.

```bash
(
set -eu
cd /home/ckstn/progcons-news-poc
source venv/bin/activate
archive=/mnt/c/Users/ckstn/Downloads/progcons-news-poc-0.16.63-performance-consolidated.zip

python - "$archive" <<'PY'
import ast
import subprocess
import sys
import tempfile
from pathlib import Path
from zipfile import ZipFile

archive = Path(sys.argv[1]).resolve()
assert archive.is_file(), f'ZIP not found: {archive}'
with ZipFile(archive) as z:
    prefix = 'progcons-news-poc/'
    tree = ast.parse(z.read(prefix + 'src/progcons/__init__.py').decode())
    versions = [ast.literal_eval(n.value) for n in tree.body
                if isinstance(n, ast.Assign)
                and any(isinstance(t, ast.Name) and t.id == '__version__' for t in n.targets)]
    assert versions == ['0.16.63'], f'Wrong ZIP version: {versions}'
    updater = z.read(prefix + 'scripts/apply_read_init_update.py')
with tempfile.TemporaryDirectory(prefix='progcons-apply-62-') as folder:
    script = Path(folder) / 'apply_read_init_update.py'
    script.write_bytes(updater)
    subprocess.run([sys.executable, str(script), '--archive', str(archive),
                    '--target', str(Path.cwd())], check=True)
PY

# OS export가 .env보다 우선하므로 실험 때 남긴 값을 해제한다.
unset HOME_SHARED_SNAPSHOT_ENABLED PROGCONS_UI_FORCE_API PROGCONS_LOCAL_BACKEND_LAZY
unset PROGCONS_UI_SESSION_NAVIGATION
unset PROGCONS_READ_TRACE_FILE PROGCONS_READ_TRACE_RUN PROGCONS_SCREEN_TRACE_FILE

python - <<'PY'
import progcons
from pydantic_settings import BaseSettings, SettingsConfigDict
from progcons.config import PROJECT_ENV_FILE, Settings

# FORCE_API belongs to the UI connection settings, not general Settings.
class UiTransportCheck(BaseSettings):
    model_config = SettingsConfigDict(env_file=PROJECT_ENV_FILE, extra="ignore")
    progcons_ui_force_api: bool | None = None

s = Settings()
ui = UiTransportCheck()
assert progcons.__version__ in {'0.16.63', '0.16.64', '0.16.65'}  # Reader settings also apply after the LLM upgrade
assert s.home_shared_snapshot_enabled
assert ui.progcons_ui_force_api is False
assert s.progcons_local_backend_lazy
assert s.progcons_ui_session_navigation
assert not s.progcons_read_trace_file and not s.progcons_read_trace_run
assert not s.progcons_screen_trace_file
print('version:', progcons.__version__)
print('package:', progcons.__file__)
print('shared/local/lazy/session: ON, tracing: OFF')
PY

python -m progcons.cli background stop ui
python -m progcons.cli background stop api
python -m progcons.cli background start api --host 0.0.0.0 --root-path /api
python -m progcons.cli background start ui \
  --server.address=0.0.0.0 --server.headless=true

curl --retry 10 --retry-connrefused --retry-delay 1 --max-time 5 \
  -fsS -w '\n' http://127.0.0.1:8000/ready
curl --retry 10 --retry-connrefused --retry-delay 1 --max-time 5 \
  -fsS -w '\n' http://127.0.0.1/api/ready
curl --retry 10 --retry-connrefused --retry-delay 1 --max-time 5 \
  -fsS -w '\n' http://127.0.0.1/_stcore/health
)
```

기대값은 import와 직접 API/Nginx API가 모두 version 0.16.63, UI health는 ok다. updater 결과는 applied 또는 already-current이며 백업 경로를 보관한다. 파일이 동일해도 `.env` 실험값만 되돌리는 경우 새 설정 백업이 생길 수 있다. 같은 버전인데 코드가 다르면 보호를 위해 거절하며 그 오류 목록을 확인한다.

최초 editable 설치가 아니거나 패키지 경로가 다른 폴더면 여기서 해결해야 한다. 새로운 venv를 만들거나 DB를 초기화해 해결할 문제로 보지 않는다. 다시 시작한 API 버전이 이전 값이면 실제 PID/실행 경로를 확인하고 같은 포트를 쓰는 다른 프로세스를 먼저 식별한다.

## 4. 16GB에서 확인만 하기

```powershell
curl.exe --noproxy '*' --connect-timeout 5 --max-time 10 -i http://192.168.0.78/api/ready
curl.exe --noproxy '*' --connect-timeout 5 --max-time 10 -i http://192.168.0.78/_stcore/health
```

API ready 0.16.63·UI ok를 확인한다. 브라우저 한 탭으로 메뉴→상세→뒤로가기→날짜→테마→새로고침을 간단히 확인한다. 이번은 계측 OFF의 적용 확인이며 과거의 모든 부하를 다시 돌리는 단계가 아니다. 완료 뒤 앱 탭을 켜두면 평소처럼 자동 갱신이 발생할 수 있다.

## 5. 되돌리기

탐색 방식만 되돌릴 경우 `.env`의 `PROGCONS_UI_SESSION_NAVIGATION=false`와 충돌하는 셸 export를 확인하고 UI만 재시작한다. 공유 캐시·직접 조회·지연 초기화는 유지할 수 있다.

파일과 `.env` 전체를 이전 상태로 복구하려면 적용 출력의 실제 backup 경로를 사용한다. 아래는 경로 교체가 필요한 참고 형식이며 그대로 실행하는 명령이 아니다.

```bash
python scripts/apply_read_init_update.py --rollback /실제/적용출력의/backup경로
```

업데이트 이후 수동 편집이 있으면 rollback이 해당 파일을 덮어쓰지 않고 거절한다. 편집을 보존한 상태에서 차이를 검토한다. rollback 뒤에는 복원된 환경에 맞춰 API/UI를 재시작하고 버전을 확인한다.

## 6. 검증 범위

업데이트·기존.env 보존·중복 옵션 정리·백업·재적용·실패 복구·rollback과 탐색 관련 자동 시험 **42개가 통과**했다. 새 ZIP을 실제 0.16.61 및 0.16.62 ZIP에서 추출한 임시 checkout에 적용해 재적용·복구와 비밀값/data/logs/reports/venv 보존도 확인했다. 기록은 `docs/validation/performance-release-0.16.63.json`에 포함했다. 사용자 노트북의 최종 기동·브라우저 확인은 위 절차로 수행한다. 이미 끝난 성능 측정값을 0.16.63에서 새로 측정한 값으로 표시하지 않는다.
