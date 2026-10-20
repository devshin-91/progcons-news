# React 통합 및 Streamlit / React A/B 실행

작성: 2026-10-18. 소스 기준은 백엔드 0.16.65, 프론트 0.3.0이다. 기존 성능 검증 기록과 무료/유료 모델 라우팅 코드를 유지하면서 프론트와 비교 도구를 같은 저장소에 추가했다.

**2026-10-18 사용자 32GB/16GB 환경에서 A/B 스모크와 ABBA 실측을 완료했고, 업로드된 실행·서버 로그로 비교 게이트 통과를 검증했다. 홈 평균 65.1%, 전체 상세 82.4%, 6단계 누적 행동 지연 69.0% 감소를 관측했다. 총 48방문·실제 최대 동시 3의 결과이며 [실측 보고서](performance/FRONTEND_AB_20261018.md)에 조건·표본·한계·재현 방법을 기록했다. 아래는 재현 절차이며, 가상 테스트의 숫자는 개선율로 쓰지 않는다.**

2026-10-18 해시 수정: A/B 도구 버전 `2026-10-18.2`부터 응답의 같은 시각을 나타내는 날짜 문자열은 UTC로 정규화한다. 이전 도구로 만든 계획·proof는 재사용하지 않는다. 두 노트북의 도구를 함께 갱신한 뒤 새 계획을 만든다. [수정 내용과 적용 방법](FRONTEND_AB_HASH_FIX.md)을 참고한다.

2026-10-18 그래프 어댑터 수정: Streamlit의 React Aria radio input을 `.check()`로 누를 때 부모 radiogroup이 포인터를 가로막는 실측 오류를 확인했다. 부하기에서 사용하는 `bench_frontend_ab.py`는 표시된 `Knowledge Graph` 라벨을 정상 클릭하고 checked 상태·워드클라우드 제거·차트와 새 완료 마커를 확인한다. `force=True` 또는 DOM 이벤트 강제 발생을 사용하지 않는다. 수정 후 실제 장비의 A 스모크와 A1/A2에서 그래프 전환 통과를 확인했다. 기존 실패한 스모크는 유지하며, API/UI 재시작·프론트 재빌드·캐시 초기화는 이 수정에 필요하지 않다.

## 1. 비교 대상과 완료 기준

| A: 프론트 교체 전 | B: React 통합 후 |
|---|---|
| 최적화된 Streamlit, session navigation=true | API 모드 React 정적 빌드 |
| 기존 Nginx 80번 | 같은 Nginx의 8081번 |
| UI → 공통 함수 → Redis/DB | 브라우저 → API → 공통 함수 → Redis/DB |
| shared snapshot·local lazy 유지 | 동일 서버 snapshot·클라이언트 캐시 off |

'프론트 없는 시스템'과 비교하는 것이 아니라 기존 화면을 React로 교체한 총효과다. API 경유·직렬화·차트 구현·디자인 차이도 포함된다. React가 더 빠르다고 전제하지 않으며 회귀도 그대로 표시한다.

공통 여정은 홈 → 계획에 고정한 분야 → 동일 이슈의 전체 상세 → 출처 펼치기 → 관계 그래프 → 분야 목록 복귀다. office/lurker는 홈 중심, deep_reader/explorer는 전체 여정을 수행한다. 기존 growth 도착·체류 모델을 재사용하고 방문별 분야·이슈 ID까지 단일 plan으로 고정한다.

B의 `build:ab`는 사실·관점·댓글 분포·워드클라우드를 함께 렌더링하고 키워드 모듈을 정적으로 포함한다. 완료 마커와 실제 DOM을 모두 기다려 비용을 탭/지연 로딩 뒤로 미루지 않는다. SVG와 Plotly의 표현은 다르므로 순수 React 프레임워크만의 효과라고 해석하지 않는다.

## 2. 기존 프로젝트에 파일만 적용

전체 저장소를 새로 받는 경우에는 압축을 풀면 된다. 기존 32GB/16GB checkout에는 허용된 프론트·문서·A/B 도구만 적용할 수 있다. 기존 Python backend core, `.env`, data, logs, venv, DB 볼륨은 대상에서 제외한다. 변경 파일은 `backups/frontend-ab-*`에 보관한다.

32GB WSL에서 기존 venv를 활성화한 뒤:

```bash
cd /home/ckstn/progcons-news-poc
source venv/bin/activate
archive=/mnt/c/Users/ckstn/Downloads/progcons-news-poc-0.16.65-frontend-ab-integrated.zip
python - "$archive" <<'PY'
import subprocess,sys,tempfile
from pathlib import Path
from zipfile import ZipFile
archive=Path(sys.argv[1])
with ZipFile(archive) as z:
    data=z.read('progcons-news-poc/scripts/apply_frontend_update.py')
with tempfile.TemporaryDirectory() as d:
    script=Path(d)/'apply_frontend_update.py';script.write_bytes(data)
    subprocess.run([sys.executable,str(script),'--archive',str(archive),'--target',str(Path.cwd())],check=True)
PY
```

이 방식은 서버의 기존 백엔드를 0.16.65로 업그레이드하지 않는다. 기존 서버가 0.16.63이면 A/B 양쪽 모두 그 버전을 유지하며 실제 버전을 plan·proof·로그에 기록한다. 백엔드까지 업그레이드하려면 별도 적용·확인을 끝낸 뒤 동일 버전으로 고정한다. 서로 다른 버전을 A/B에 섞지 않는다.

16GB Windows도 통합 ZIP에서 스크립트·requirements를 가져오거나 같은 updater를 기존 프로젝트 경로에 실행할 수 있다. 기존 활성 venv를 재사용한다.

## 3. 32GB: 프론트와 두 진입점 준비

재부팅 직후에도 시작할 수 있다. Docker 엔진이 실행 중인지 먼저 확인한다. Python venv와 Node.js는 서로 별개다. WSL에서 Windows용 npm을 호출하지 않도록 Node 경로와 플랫폼을 확인한다.

```bash
cd /home/ckstn/progcons-news-poc
source venv/bin/activate
docker info >/dev/null
command -v node
command -v npm
node -p "process.platform"
```

Node 플랫폼은 `linux`여야 한다. `/mnt/c/...`의 Windows npm이나 `cmd.exe`가 나타나면 WSL에 Node.js를 설치/선택한 뒤 진행한다. Node.js 22.12 이상을 사용한다.

DB/Redis 컨테이너도 재부팅 후 꺼져 있을 수 있다. 기존 볼륨을 유지하며 시작하고 두 서비스가 healthy가 될 때까지 상태를 확인한다.

```bash
docker compose -f compose.yaml up -d db redis
docker compose -f compose.yaml ps db redis
```

이제 프론트를 빌드하고 Nginx에 두 진입점을 연다.

```bash
cd /home/ckstn/progcons-news-poc/frontend
npm ci
npm run build:ab
cd ..
docker compose -f compose.yaml -f compose.frontend-ab.yaml config --quiet
docker compose -f compose.yaml -f compose.frontend-ab.yaml up -d --no-deps nginx
curl --max-time 10 -fsS http://127.0.0.1:8081/build-info.json
```

`build-info`는 frontend-ab, api/off/full이어야 한다. 이 파일의 성공은 정적 프론트 제공만 확인한다. **API/UI 기동과 `/api/health` 확인은 바로 다음 4절에서 한다.** API가 꺼진 상태에서는 현재 `/api/health`가 502일 수 있다. 기존 A는 80번으로 유지된다. 별도 API/DB를 만들지 않는다. 이 단계의 Nginx 재시작은 실측 전에 한 번 수행하고 A/B 사이에는 바꾸지 않는다. Vite dev/preview로 부하를 비교하지 않는다.

Windows LAN에서 B에 접근하려면 8081도 기존 80과 같은 WSL 포트 전달 경로가 필요할 수 있다. 현재 WSL IP와 Wi-Fi IP를 확인하고, 기존 규칙과 충돌하지 않는 경우에만 관리자 PowerShell에서 해당 8081 규칙을 추가한다.

```powershell
Get-NetIPAddress -InterfaceAlias 'Wi-Fi' -AddressFamily IPv4
wsl -d Ubuntu ip -4 -o addr show eth0
netsh interface portproxy show all
# 아래 두 IP를 위에서 확인한 현재 값으로 바꾼다.
netsh interface portproxy add v4tov4 listenaddress=192.168.0.78 listenport=8081 connectaddress=172.18.1.139 connectport=8081 protocol=tcp
```

방화벽이 막는 경우 8081 TCP 인바운드를 시험하는 사설 네트워크 범위에 허용한다. 이전 IP를 현재 값으로 가정하지 않는다. 기존 80·SSH·nGrinder 포트는 변경하지 않는다. 8081이 다른 서비스에 사용 중이면 먼저 충돌을 해결한다.

## 4. 32GB: 기존 최적화 + 계측 + API/UI 기동

실측 동안 수집·분석·게시·DB retention 작업과 다른 부하기를 중지/동일 상태로 통제한다. 모델 호출 시험은 하지 않는다. 기존 `.env`를 덮어쓰지 않고 이번 셸에서 계측을 지정한다.

```bash
cd /home/ckstn/progcons-news-poc
source venv/bin/activate
export HOME_SHARED_SNAPSHOT_ENABLED=true
export PROGCONS_UI_FORCE_API=false
export PROGCONS_LOCAL_BACKEND_LAZY=true
export PROGCONS_UI_SESSION_NAVIGATION=true
export PROGCONS_READ_TRACE_FILE=logs/performance/frontend-ab/reads.jsonl
export PROGCONS_READ_TRACE_RUN=frontend-ab-campaign
export PROGCONS_SCREEN_TRACE_FILE=logs/performance/frontend-ab/screens.jsonl
python -m progcons.cli background status api
python -m progcons.cli background status ui
```

상태 확인은 항상 성공 종료할 수 있으므로 `status && restart` 같은 종료 코드 분기로 실행 여부를 판단하지 않는다. API/UI 각각의 출력에 따라 다음 중 해당하는 명령만 실행한다. 시작 전 상태와 기존 실행 옵션을 기록해 시험 후 복원에 사용한다.

| 프로세스 상태 | 실행 방법 |
|---|---|
| 0개 / 실행 중인 프로세스 없음 (재부팅 직후 포함) | 아래 `start` 명령 |
| 정확히 1개, Docker에서 접근 가능한 주소로 실행 중 | 아래 `restart` 명령으로 기존 옵션 유지 |
| 2개 이상 | PID와 실행 경로를 확인하고 중복 원인을 해결한 뒤 진행 |

꺼진 프로세스만 시작한다. API와 UI 모두 꺼져 있으면 두 줄을 모두 실행한다. API는 Nginx에서 접근할 수 있도록 `0.0.0.0:8000`, UI는 `0.0.0.0:8501`로 연다.

```bash
python -m progcons.cli background start api --host 0.0.0.0 --port 8000 --root-path /api
python -m progcons.cli background start ui --server.address=0.0.0.0 --server.port=8501
```

이미 정확히 1개 실행 중인 프로세스는 같은 셸의 계측 설정을 적용하도록 재시작한다. `restart`에는 새 옵션을 붙이지 않는다.

```bash
python -m progcons.cli background restart api
python -m progcons.cli background restart ui
```

기존 프로세스가 `127.0.0.1`에만 바인딩되어 있으면 `restart`도 그 주소를 유지한다. 이 경우 해당 프로세스의 기존 옵션을 기록하고 `background stop api` 또는 `background stop ui`로 종료한 뒤, 위의 `start` 명령에 필요한 기존 추가 옵션을 보존해 시작한다. 무조건 두 프로세스를 종료하지 않는다.

기동은 비동기이므로 로그에서 시작 완료를 확인한다. 오류가 있으면 이를 해결한 뒤 진행한다.

```bash
tail -n 50 logs/api.log
tail -n 50 logs/ui.log
ss -ltnp 'sport = :8000 or sport = :8501'
curl --max-time 10 -fsS http://127.0.0.1:8000/health
curl --max-time 10 -fsS http://127.0.0.1:8501/_stcore/health
curl --max-time 10 -fsS http://127.0.0.1/api/health
curl --max-time 10 -fsS http://127.0.0.1/_stcore/health
curl --max-time 10 -fsS http://127.0.0.1:8081/api/health
```

직접 API 접속 실패 + 8000 리스너 없음이면 API 미기동/시작 실패다. 직접 접속은 정상인데 Nginx 경유만 502이면 `docker compose -f compose.yaml -f compose.frontend-ab.yaml logs --tail=50 nginx`로 upstream 주소·연결 오류를 확인한다. 기존 API/UI 실행 옵션·root-path가 유지됐는지 브라우저로도 확인한다. 계측은 A/B에서 같은 조건으로 유지한다. `/ready` 반복 호출은 SQL을 추가하므로 부하 도중 health 폴링에 쓰지 않는다.

별도 32GB 터미널에서 무부하 3분 → 부하 → 회복 3분을 기록한다.

```bash
python scripts/monitor_resources.py --view all --include-nginx --interval 5 --output logs/performance/frontend-ab/resources.jsonl
```

프론트와 백엔드는 같은 캐시를 사용한다. 아래 사전 검사 읽기는 미스를 예열할 수 있지만 기존 TTL을 늘리거나 generation을 변경하지 않는다. TTL 실패 시 무시하고 진행하지 않는다. 필요하다면 기존 `warm-feed-cache` 절차로 캠페인 시작 전에만 새 generation을 준비하고, 이후 같은 generation에서 모든 arm을 실행한다. FLUSH나 Redis 용량 변경은 하지 않는다.

## 5. 스모크: A와 B의 기능을 먼저 확인

32GB에서 짧은 공통 계획을 만든다. 4방문에는 전체 상세 여정이 포함된다.

```bash
python scripts/bench_frontend_ab.py plan --api-url http://127.0.0.1:8000 --date 2026-10-10 --visits 4 --users 4 --timeline 10 --dwell 0 --output frontend/dist-ab/ab-smoke-plan.json
```

각 arm 직전, **32GB에서** plan과 run label을 지정해 proof를 만든다. A-smoke를 마친 뒤 같은 블록의 `label`만 B-smoke로 바꿔 실행한다.

```bash
label=A-smoke
python scripts/frontend_ab_server_check.py --plan frontend/dist-ab/ab-smoke-plan.json --run-label "$label" --output-json "logs/performance/frontend-ab/$label-proof.json" --publish-json frontend/dist-ab/ab-proof.json
```

`passed=true`, 최소 TTL≥900초, parity 일치를 확인한다. proof는 5분 안에 같은 run label로 사용한다. 실패한 proof는 공개 파일을 바꾸지 않으며 부하기도 이전 run의 proof를 거절한다.

16GB PowerShell의 기존 프로젝트/venv에서:

```powershell
python -m pip install -r requirements-frontend-ab.txt
python -m playwright install chromium
$server = '192.168.0.78'  # 현재 LAN IP로 수정
curl.exe --noproxy '*' --max-time 10 "http://${server}:8081/api/health"
New-Item -ItemType Directory -Force reports/frontend-ab | Out-Null
Invoke-WebRequest "http://${server}:8081/ab-smoke-plan.json" -OutFile reports/frontend-ab/smoke-plan.json
python scripts/bench_frontend_ab.py run --variant streamlit --base-url "http://${server}" --api-url "http://${server}/api" --plan reports/frontend-ab/smoke-plan.json --server-evidence-url "http://${server}:8081/ab-proof.json" --run-label A-smoke --output reports/frontend-ab/A-smoke --headed
```

32GB에서 B-smoke proof를 새로 만든 뒤 16GB에서:

```powershell
python scripts/bench_frontend_ab.py run --variant react --base-url "http://${server}:8081" --api-url "http://${server}:8081/api" --plan reports/frontend-ab/smoke-plan.json --server-evidence-url "http://${server}:8081/ab-proof.json" --run-label B-smoke --output reports/frontend-ab/B-smoke --headed
```

A/B 모두 방문·행동 실패/생략/cleanup 오류 0과 responses_stable=true를 확인한다. Streamlit 버전별 위젯 DOM 차이나 그래프 준비 문제는 이 단계에서 해결한 뒤 본 실험으로 간다. 이 스모크를 실측 개선 결과에 합산하지 않는다. 출력 폴더/JSON은 덮어쓰지 않으므로 재시도 때 새 run label/폴더를 사용한다.

## 6. 본 실험: 단일 growth 계획, A1 → B1 → B2 → A2

32GB에서:

```bash
python scripts/bench_frontend_ab.py plan --api-url http://127.0.0.1:8000 --date 2026-10-10 --visits 12 --users 5 --timeline 180 --seed 42 --output frontend/dist-ab/ab-plan.json
```

16GB에서 한 번만 다운로드한다.

```powershell
Invoke-WebRequest "http://${server}:8081/ab-plan.json" -OutFile reports/frontend-ab/plan.json
```

각 run 직전 32GB에서 다음 proof 블록을 실행한다. label은 A1/B1/B2/A2 순서로 바꾼다. 매번 새로 plan을 만들지 않는다.

```bash
label=A1
python scripts/frontend_ab_server_check.py --plan frontend/dist-ab/ab-plan.json --run-label "$label" --output-json "logs/performance/frontend-ab/$label-proof.json" --publish-json frontend/dist-ab/ab-proof.json
```

proof 직후 16GB에서는 아래 변수를 표에 맞게 바꾸고 같은 명령을 실행한다.

| 순서 | `$label` | `$variant` | `$base` |
|---|---|---|---|
| 1 | A1 | streamlit | `"http://${server}"` |
| 2 | B1 | react | `"http://${server}:8081"` |
| 3 | B2 | react | `"http://${server}:8081"` |
| 4 | A2 | streamlit | `"http://${server}"` |

```powershell
$label='A1'
$variant='streamlit'
$base="http://${server}"
python scripts/bench_frontend_ab.py run --variant $variant --base-url $base --api-url "$base/api" --plan reports/frontend-ab/plan.json --server-evidence-url "http://${server}:8081/ab-proof.json" --run-label $label --output "reports/frontend-ab/$label" --headed
```

users 값는 동시 컨텍스트 상한이며 실제 peak와 구분한다. 용량 생략이 생기면 해당 비교를 무효로 두고, 생성기 여유를 확인해 새 계획으로 양쪽 전체를 맞춘다. 임의로 B만 상한을 늘리지 않는다. 한 run은 도착 180초 이후 마지막 방문 체류까지 이어진다. 기본 max duration은 600초다.

## 7. 결과 모으기와 수치 계산

각 폴더에는 summary, immutable plan, server proof, 방문 결과, 행동 JSONL, B의 브라우저 측정 JSON이 생성된다. 데이터 원문은 저장하지 않고 응답 해시와 이슈 식별/라벨을 기록한다. 실제 뉴스 라벨/실측 로그는 공개 저장소 커밋 전에 공개 범위를 확인한다.

32GB의 `reads.jsonl`, `screens.jsonl`, `resources.jsonl`을 16GB의 예를 들어 `reports/frontend-ab/server/`로 가져온 뒤:

```powershell
python scripts/bench_frontend_ab.py compare --runs reports/frontend-ab/A1 reports/frontend-ab/B1 reports/frontend-ab/B2 reports/frontend-ab/A2 --server-reads reports/frontend-ab/server/reads.jsonl --server-screens reports/frontend-ab/server/screens.jsonl --output reports/frontend-ab/comparison.json
```

`comparison.json`과 `comparison.md`가 만들어진다. 계획·실제 메뉴/이슈·응답 해시·버전·브라우저 조건·generation·TTL 창·조회 trace·SQL 0 조건을 확인한다. 실패·생략·누락·설정 차이가 있으면 `eligible_for_comparison=false`로 개선율을 비워 둔다. 실패 조건을 정상 통과로 바꾸지 않는다.

산출값은 행동별 표본 수, 평균·p50·p95·p99와 `(A−B)/A×100` 감소율이다. 음수는 회귀다. 두 run/arm의 작은 ABBA는 기술적인 반복 비교이며 통계적 유의성·CI를 주장하지 않는다. 요청/WS 계수는 각 행동 창의 값이고 서버/브라우저 전체 트래픽·CPU를 대신하지 않는다.

CPU·RSS·Nginx/DB/Redis 자원은 summary의 UTC 측정 창으로 `resources.jsonl`을 대조한다. 현재 비교기는 자원 감소율·최대 동시 사용자 수·비용을 자동 산출하지 않는다. 그 값은 별도 구간 분석과 필요하면 단계 부하로 검증한다. API SQL과 브라우저 화면 완료 지연은 서로 다른 계층이다.

## 8. 실험 범위와 정리

A/B 둘 다 같은 공유 배포에 있고 B 때도 Streamlit 프로세스는 살아 있다. 그래서 화면 교체 후 Streamlit을 제거했을 때의 전체 메모리 절감이나 최대 수용량을 이 비교로 단정하지 않는다. 프론트 CPU로 옮겨간 비용도 서버 절감과 구분한다.

종료 후 모니터를 회복 3분 뒤 Ctrl+C로 끝낸다. 이번 셸의 계측 export를 해제한다. 시작 전 API/UI가 실행 중이었다면 기록한 기존 운영 실행 설정으로 복원한다. 시험을 위해 처음 켠 프로세스라면 계속 운영할지 결정해 유지하거나 `background stop api` / `background stop ui`로 해당 프로세스만 종료한다. 꺼진 프로세스에 `restart`를 실행하지 않는다. B 포트가 더 필요 없으면 아래 명령으로 기존 Nginx 구성만 다시 적용할 수 있다. DB·볼륨 제거 명령은 필요하지 않다.

```bash
docker compose -f compose.yaml up -d --no-deps nginx
```

Windows의 8081 전달/방화벽도 이번 실험에서 새로 만든 항목만 정리한다. 기존 80 경로는 유지한다. 공개 저장소에는 소스·실험 설계·요약 결과를 넣고 개인 `.env`, DB 백업, 본문/댓글, 원본 운영 로그는 제외한다.
