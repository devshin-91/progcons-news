> **완료된 절차의 기록:** 기능 점검과 탐색 ABBA까지 완료했습니다. 현재 상태는 [종합 기록](PERFORMANCE_END_TO_END_20261017.md), 지금 적용은 [0.16.62 안내](OPTIMIZATION_APPLY_0_16_62.md)를 따릅니다. 아래 “미측정·다음 작업·기본 OFF”는 해당 시점의 설명입니다.

# 검증된 조회 최적화 적용 — 0.16.57

2026-10-17 갱신. **적용 대상은 32GB Windows 노트북의 WSL2 Ubuntu 서버다.** 16GB Windows 부하기는 현재 runner 2026-10-16.2를 그대로 사용한다. 새 프론트엔드는 포함하지 않는다.

## 1. 이번 배포에서 적용되는 것

| 설정 | 적용 값 | 동작 |
|---|---|---|
| HOME_SHARED_SNAPSHOT_ENABLED | true | 같은 날짜·세대·게시 경계의 홈 조회가 공유 스냅샷 사용 |
| PROGCONS_UI_FORCE_API | false | 같은 서버의 Streamlit이 공통 조회 서비스를 직접 호출 |
| PROGCONS_LOCAL_BACKEND_LAZY | true | 캐시 적중 시 DB 모델·엔진·로더 초기화를 생략하고 미스에 준비 |
| PROGCONS_READ_TRACE_FILE | 빈 값 | 실험용 조회 trace 비활성 |
| PROGCONS_READ_TRACE_RUN | 빈 값 | initA2 등 과거 실행 라벨 재사용 방지 |

위 다섯 항목을 **기존 .env에 병합**한다. DB URL·비밀번호·OpenAI 키·모델·RIGHTS_PROFILE·스케줄·연구/보관 설정·API URL 등 다른 값은 바꾸지 않는다. .env 전체를 템플릿으로 덮어쓰지 않는다. 중복되거나 소문자로 적힌 대상 키는 하나의 대문자 항목으로 정리한다. 주석·다른 항목·여러 줄 문자열·CRLF를 보존하며 해석할 수 없는 .env는 수정 전에 거절한다.

코드 Settings와 Streamlit 설정에서도 지연 초기화 기본값은 true다. 명시적인 false는 A/B 재현·복귀를 위해 계속 지원한다. FORCE_API의 기존 자동 판정 코드는 그대로이며 이 단일 서버 배포의 .env를 false로 설정한다. UI와 DB/API가 분리된 다른 배포에서 DB 접근 없이 사용하는 경우 FORCE_API=true를 유지해야 하므로 이 전용 적용 절차를 그대로 사용하지 않는다.

프로젝트 ZIP에는 비밀정보가 든 실제 .env를 넣지 않았다. .env.example은 신규 설치용이며 기존 .env 수정은 아래 업데이트 도구가 수행한다. **일반 압축 해제만으로 기존 .env 값이 바뀌지는 않는다.**

## 2. 왜 적용하는가: 실제 검증 결과

[상세 A/B/B/A 결과](LOCAL_READER_INIT_ABBA_RESULTS_20261017.md)는 0.16.56에서 같은 코드의 옵션만 바꾼 실험이다. 이번 0.16.57은 검증된 구현을 ON 기본값과 운영 .env로 반영하는 배포이며, 새 버전의 노트북 성능을 새로 측정했다고 주장하지 않는다.

| 지표 | A1r4 OFF | B1 ON | B2 ON | A2 OFF |
|---|---:|---:|---:|---:|
| 첫 내부 홈 조회 / ms | 292.94 | 34.52 | 39.65 | 281.40 |
| 부하 중 UI 최대 RSS / MiB | 229.16 | 201.68 | 205.57 | 225.78 |
| 브라우저 home p95 / ms | 2150.07 | 1986.63 | 1918.66 | 2417.99 |

첫 내부 조회는 두 실행씩 평균 287.17→37.09ms, 87.1% 감소다. RSS 최대값 평균은 약 23.85MiB 낮았다. 브라우저 홈 평균은 1573.06→1481.38ms로 약 5.8% 낮게 관측됐다. 첫 내부 조회의 87.1%를 화면 전체 개선율로 표현하지 않는다. 조건당 2회이므로 통계적 유의성·최대 처리량은 확정하지 않는다.

모든 실행의 사전/부하 중/사후 trace는 0/20/0, 방문 실패·생략 0, 홈1+상세132개 응답 동일성이 확인됐다. SQL 0인 캐시 적중 부하다. 캐시 미스나 Redis 장애에는 기존 DB 경로를 사용하고 그때 초기화 비용이 남는다. fallback·동시 생성·실패 재시도는 회귀 테스트로 검증했으며 이번 노트북 부하가 장애 성능을 검증한 것은 아니다.

## 3. 32GB: 서비스 중지 후 코드와 .env 함께 갱신

Windows Downloads에 `progcons-news-poc-0.16.57-optimized.zip`을 저장한다. 기존 0.16.55 또는 0.16.56 프로젝트에 적용할 수 있다. DB 복원·볼륨 삭제·init-db·의존성 추가가 필요하지 않다. 부하 시험을 종료하고 아래는 32GB WSL에서 실행한다.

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

archive = Path('/mnt/c/Users/ckstn/Downloads/progcons-news-poc-0.16.57-optimized.zip')
with ZipFile(archive) as z:
    updater = z.read('progcons-news-poc/scripts/apply_read_init_update.py')
with tempfile.TemporaryDirectory() as folder:
    script = Path(folder) / 'apply_read_init_update.py'
    script.write_bytes(updater)
    subprocess.run([sys.executable, str(script), '--archive', str(archive),
                    '--target', str(Path.cwd())], check=True)
PY
```

ZIP 파일명뿐 아니라 내부 버전도 검사한다. 출력 status=applied와 version=0.16.57, backup 경로를 확인한다. 도구는 지정한 코드·문서와 다섯 .env 항목을 갱신한다. 기존 로그·결과·data·DB/볼륨·venv는 보존하고 Python .pyc를 제거한다.

백업은 `backups/reader-init-0.16.57-시간/`이다. 원래 .env도 보관하므로 백업 폴더를 외부에 공유하지 않는다. Ubuntu에서 백업 폴더는 700, 백업 .env는 600 권한으로 생성한다. 교체 중 오류 시 완료한 파일을 되돌린다. 동일 버전·파일·설정이면 already-current이며, 동일 코드에서 실험용 .env만 바뀌었다면 설정만 백업·재적용한다. 0.16.57 코드 파일을 직접 수정한 상태에서는 덮어쓰기를 거절한다.

## 4. 32GB: 셸의 옛 실험 값을 해제하고 재시작

OS/셸 환경변수는 .env보다 우선한다. 마지막 A2의 `export ...=false`가 남아 있으면 .env만 고쳐도 현재 셸에서 OFF로 시작할 수 있다. 같은 터미널에서 다음을 실행한다.

```bash
unset HOME_SHARED_SNAPSHOT_ENABLED PROGCONS_UI_FORCE_API PROGCONS_LOCAL_BACKEND_LAZY
unset PROGCONS_READ_TRACE_FILE PROGCONS_READ_TRACE_RUN
export PYTHONPATH="$PWD/src${PYTHONPATH:+:$PYTHONPATH}"

python - <<'PY'
import os
import progcons
from dotenv import dotenv_values
from progcons.config import Settings

settings = Settings()
env = dotenv_values('.env')
print('version:', progcons.__version__)
print('package:', progcons.__file__)
for key in ('HOME_SHARED_SNAPSHOT_ENABLED', 'PROGCONS_UI_FORCE_API',
            'PROGCONS_LOCAL_BACKEND_LAZY', 'PROGCONS_READ_TRACE_FILE', 'PROGCONS_READ_TRACE_RUN'):
    print(key, repr(env.get(key)))
assert progcons.__version__ == '0.16.57'
assert settings.home_shared_snapshot_enabled is True
assert settings.progcons_local_backend_lazy is True
assert env['PROGCONS_UI_FORCE_API'] == 'false'
assert not settings.progcons_read_trace_file and not settings.progcons_read_trace_run
assert 'PROGCONS_UI_FORCE_API' not in os.environ
print('최적화 설정 OK')
PY

python -m progcons.cli warm-feed-cache
python -m progcons.cli background start api --host 0.0.0.0 --root-path /api
python -m progcons.cli background start ui \
  --server.address=0.0.0.0 --server.headless=true

curl --retry 10 --retry-connrefused --retry-delay 1 --max-time 5 \
  -fsS -w '\n' http://127.0.0.1/api/ready
curl --retry 10 --retry-connrefused --retry-delay 1 --max-time 5 \
  -fsS -w '\n' http://127.0.0.1/_stcore/health
```

기대 출력은 버전 0.16.57, 설정 순서대로 true / false / true / 빈 값 / 빈 값, ready의 database=ok, UI health의 ok다. ready의 버전만으로 UI의 옵션을 확인한 것은 아니므로 위 설정 확인과 UI 재시작을 함께 수행한다.

systemd·다른 기동 스크립트를 사용하는 경우 그 서비스에 지정된 OS 환경변수도 함께 확인한다. DB 주소 등 오류가 나오면 기존 설정 문제를 먼저 해결하고 버전 검사나 명시적 DB 검사를 제거하지 않는다. 위 설정 확인은 새 Python 프로세스 기준이며, 이후 같은 셸에서 시작하는 서비스에 적용한다.

선택적으로 서비스 기동 후 데이터 동일성을 확인할 수 있다. 이는 읽기 검사이며 캐시를 예열할 수 있다. 새 A/B의 첫 조회를 측정할 때는 UI 시작 전에 수행한다.

```bash
mkdir -p reports/performance
python scripts/check_ui_transport.py \
  --api-url http://127.0.0.1:8000 --briefing-date 2026-10-10 --all-pages \
  --output-json reports/performance/optimized-0.16.57-parity.json
```

## 5. 16GB: 배포 불필요, 통신 확인만 선택

16GB 노트북은 앱 서버를 실행하지 않는다. 기존 부하기 코드와 venv를 그대로 두면 된다. Windows PowerShell에서 다음 상태 확인만 가능하다.

```powershell
curl.exe --noproxy "*" --connect-timeout 5 --max-time 10 http://192.168.0.78/api/ready
curl.exe --noproxy "*" --connect-timeout 5 --max-time 10 http://192.168.0.78/_stcore/health
```

32GB 로컬은 성공하지만 16GB가 timeout이면 Windows portproxy·LAN listener·방화벽·WSL 주소를 점검한다. [통신/시뮬레이션 상세](PERFORMANCE_SIMULATION_REFERENCE.md)를 따른다. 이전에 같은 IP여도 포트프록시 listener가 없어 규칙 삭제·재등록으로 해결한 사례가 있었다. UI/API 옵션 오류로 단정하지 않는다.

## 6. 복귀와 이후 실험

지연 초기화만 이전 방식으로 돌리려면 .env의 PROGCONS_LOCAL_BACKEND_LAZY=false로 수정하고 UI를 재시작한다. 이후 같은 셸에 강제한 true가 남아 있지 않게 한다. FORCE_API는 false로 유지하면 API/직접 조회 전환과 혼합하지 않는다.

코드와 .env를 함께 되돌릴 때는 API/UI를 멈추고 적용 시 출력된 실제 백업 경로로 실행한다.

```bash
python scripts/apply_read_init_update.py \
  --rollback backups/reader-init-0.16.57-실제시간
```

업데이트 이후 대상 코드나 .env를 추가 수정했다면 자동 복귀를 거절해 수동 변경을 보호한다. 원본 파일과 백업 해시가 모두 맞을 때만 복귀한다. 완료 후 서비스는 원래 환경으로 다시 시작한다.

기존 0.16.56 A/B/B/A 결과는 계속 유효하다. 이번 배포 때문에 모든 비즈니스 시나리오를 처음부터 재실행할 필요는 없다. 추가 최적화의 기준은 공유 캐시·직접 조회·지연 초기화를 모두 ON으로 고정하고, Streamlit 재실행·전송·렌더링 등을 별도로 계측하는 것이다. 새 프론트엔드 A/B는 이후 별도 실험으로 진행한다.

## 7. 이 배포의 검증 기록

구현 환경에서 관련 설정·UI·trace·업데이트 테스트 73개 통과 후 전체 회귀 테스트 **535개 통과, 선택 의존성 등에 따른 5개 건너뜀 (111.97초)**을 확인했다. 변경 Python 파일 Ruff 검사도 통과했다. 이는 0.16.57의 코드·설정 배포 검증이며 실제 노트북의 성능 측정은 0.16.56 A/B/B/A 보고서와 구분한다.

업데이트 테스트는 0.16.55/0.16.56에서 적용, .env의 다른 값·여러 줄 문자열·BOM·CRLF 보존, 대상 키 중복 정리, 원본 백업과 권한, 잘못된 ZIP·잘못된 .env 거절, 교체 실패 시 복구, 재적용, 수동 수정 이후 복귀 거절, 정상 복귀를 확인한다. 실제 0.16.56 ZIP을 푼 임시 사본에 최종 패키지 도구를 실행해서 적용·재적용·복귀와 data/logs/reports/venv 보존도 확인했다.
