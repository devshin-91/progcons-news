# 로컬 조회 초기화 최적화: 실제 노트북 A/B/B/A 검증 결과

작성일: 2026-10-17 (한국 시간) · 실측 애플리케이션 0.16.56

후속 운영 배포는 [0.16.57 적용 안내](OPTIMIZATION_APPLY_0_16_57.md)를 따른다. 아래 8절의 OFF 상태와 기본값 설명은 실험 종료 당시 0.16.56의 기록이다.

## 1. 판정

**캐시가 준비된 로컬 조회에서 DB 의존성의 지연 초기화를 적용할 근거를 확보했다.** OFF→ON→ON→OFF 네 번 모두 같은 시나리오와 응답을 유지했다. ON에서 사라졌던 DB 모듈·엔진·로더 준비 비용이 마지막 OFF에서 다시 나타났으며, ON의 Streamlit RSS도 두 번 모두 더 낮았다.

이 결과는 UI 프로세스를 새로 시작한 뒤 캐시에 적중하는 첫 내부 조회의 개선이다. 캐시 미스의 DB 처리 속도, 최대 수용량, AWS 성능, 새 프론트엔드 성능은 이번 실험의 측정 대상이 아니다. 브라우저 행동 지연에는 네트워크·Streamlit 실행·렌더링·부하기 대기가 포함된다.


| 집계 지표 | A: OFF 두 번 | B: ON 두 번 | 해석 |
|---|---|---|---|
| 첫 내부 홈 조회: 실행별 첫 값의 평균 | 287.17ms | 37.09ms | 87.08% 감소 |
| 첫 backend_open: 실행별 첫 값의 평균 | 274.47ms | 23.11ms | DB 준비를 캐시 미스 시점으로 연기 |
| 부하 중 UI RSS 최대값: 실행별 값의 평균 | 227.47MiB | 203.62MiB | 23.84MiB 감소 |
| 홈 브라우저 행동 평균: 각 조건 24회 | 1573.06ms | 1481.38ms | 5.83% 낮게 관측 |
| 홈 브라우저 행동 p95: 각 조건 24회 | 2150.07ms | 1918.66ms | 10.76% 낮게 관측 |


첫 조회는 각 조건 두 개뿐이다. 87% 수준의 개선을 모든 화면이나 모든 요청에 적용해서는 안 된다. 브라우저 지연 감소는 이번 표본에서 관측한 경향이며 통계적 유의성을 입증한 결과는 아니다. p95는 두 실행의 p95를 평균하지 않고 원시 행동 표본을 합쳐 nearest-rank 방식으로 다시 계산했다.

## 2. 환경과 변경 범위

32GB Windows 노트북의 WSL2 Ubuntu가 서버이고 16GB Windows 노트북이 Playwright 부하기다. 서버 관측에서 WSL 메모리는 약 15,915MiB, 논리 CPU는 12개였다. 따라서 물리 RAM 32GB 전체가 WSL에 배정된 시험으로 해석하지 않는다.

16GB의 `bench_streamlit_ui.py` runner는 2026-10-16.2로 고정했다. 32GB의 FastAPI는 PID 125500으로 네 시험 동안 유지됐고, Streamlit은 매 실행 새 PID로 시작했다. Docker Nginx가 80번 포트에서 API와 Streamlit을 분기하고 PostgreSQL·Redis는 같은 서버에서 실행했다.

| 경로 | 역할 |
|---|---|
| 16GB → 192.168.0.78:80 → Windows portproxy → WSL 172.18.1.139:80 | 외부 요청 전달 |
| Nginx `/` 및 WebSocket → Streamlit 8501 | 실제 브라우저 부하 |
| Nginx `/api/` → FastAPI 8000 | 상태 확인·API 및 응답 동일성 검사 |
| Streamlit LocalBackend → 공통 조회 서비스 → Redis / PostgreSQL | 이번 양쪽 조건의 실제 내부 조회 경로 |

양쪽 모두 `PROGCONS_UI_FORCE_API=false`, `HOME_SHARED_SNAPSHOT_ENABLED=true`다. A는 `PROGCONS_LOCAL_BACKEND_LAZY=false`, B는 `true`이며 이것만 실험 요인으로 바꿨다. UI·게시 데이터·API/직접 호출 선택·캐시 키·TTL·권한 정책은 같은 조건으로 유지했다. 기존 API 경로 대 직접 조회 비교와 별개 실험이다.

ON은 캐시 적중 시 ORM 모델·DB 엔진·조회 로더를 준비하지 않는다. 캐시 미스 또는 Redis 장애에는 그 시점에 초기화하고 기존 DB 조회 경로로 진행한다. DB 준비 비용을 영구 제거한 것이 아니라 필요할 때로 연기한 것이다.

## 3. 측정 유효성

모든 실행은 growth, seed=42, users=5, visits=12, timeline=180초, headed 조건이다. 실행 시간은 약 200.5초이며 방문의 체류 완료까지 포함한다. users=5는 부하기 컨텍스트 상한이고 실제 최대 활성 컨텍스트는 4였다.

- 네 실행 모두 방문 12/12 완료, home 12·menu 3·detail 3의 브라우저 행동 18개, 실패·생략·취소 0.
- 서버 UI trace는 실행마다 home 15·topic_page 5의 총 20행. 브라우저 행동 수와 내부 조회 수는 같은 지표가 아니다.
- 각 라벨의 부하 전/부하 중/부하 후 trace 수는 모두 **0 / 20 / 0**.
- 버전 0.16.56과 backend_config_sha256이 같으며 SQL 관측은 모든 행에서 유효했다. 총 80행 모두 SQL 실행 0·SQL 오류 0·읽기 오류 0.
- 각 실행의 홈 1개와 상세 페이지 132개에서 API/로컬 정규화 응답이 같았다. 네 실행 사이에서도 동일한 133개 응답 해시를 확인했다.
- 시나리오 계획·실제 방문/페르소나/행동/URL 조합이 같다. `compare_ui_transport.py --experiment local-init`의 기준 쌍과 역순 쌍 포함 네 조합 모두 eligible=true, issues=[]였다.

워크로드 SHA256:
`619521bf4c298b25e7744d637a56827bd7c85c14587b04abdae64133196df3b9`

백엔드 설정 SHA256:
`97ae6dea1353cd00aa463cea007db2dab94eefa53b0c54ae0908be634cd89288`

설정 해시 자체가 캐시 상태까지 보장하지는 않는다. 이번에는 응답 해시·SQL trace·Redis 카운터와 초기화 단계를 함께 대조했다. 비교 스크립트는 run_id의 모든 UI 행을 선택하므로 사전/사후 오염 여부와 첫 초기화 단계는 별도로 검사했다.


| 실행 | 옵션 | 부하 구간 (2026-10-17 KST) | UI PID | 서버 표본: 전/중/후 |
|---|---|---|---|---|
| A1r4 | OFF | 02:37:04–02:40:24 | 168893 | 27 / 24 / 21 |
| B1 | ON | 02:51:31–02:54:52 | 185723 | 25 / 23 / 22 |
| B2 | ON | 03:10:48–03:14:08 | 203360 | 25 / 24 / 24 |
| A2 | OFF | 03:26:22–03:29:42 | 220164 | 29 / 23 / 22 |


## 4. 첫 내부 조회: 원인과 역전 재현


| 단계 / ms | A1r4 OFF | B1 ON | B2 ON | A2 OFF |
|---|---|---|---|---|
| 첫 home 전체 | 292.94 | 34.52 | 39.65 | 281.40 |
| backend_open | 280.49 | 22.62 | 23.61 | 268.46 |
| local_settings | 28.43 | 20.69 | 21.42 | 21.67 |
| db_import | 135.08 | 미실행 | 미실행 | 132.35 |
| engine_build | 86.60 | 미실행 | 미실행 | 86.40 |
| loader_import | 26.96 | 미실행 | 미실행 | 25.80 |
| cache_read | 12.32 | 11.81 | 15.96 | 12.81 |
| cache_decode | 8.04 | 7.08 | 7.96 | 7.69 |


OFF 두 번 모두 DB import 약 132–135ms, 엔진 생성 약 86ms, 로더 import 약 26ms가 실행됐다. ON 두 번은 해당 단계가 없고 전체 40개 조회에서 engine_initialized=false였다. OFF의 40개 조회는 true였다. A2에서 첫 home이 281.40ms로 되돌아왔으므로 단순히 실험이 진행될수록 빨라진 현상만으로 결과를 설명하기 어렵다.

단계는 포함 시간이므로 backend_open과 그 하위 단계를 합산하지 않는다. cache_read 역시 Redis·decode의 상위 구간이다. 첫 조회 후 홈의 내부 p50은 OFF 9.71ms, ON 9.88ms로 비슷하다. 이 변경의 주요 효과는 정상 상태의 모든 캐시 조회를 단축하는 것보다 **UI 최초 조회의 불필요한 준비를 줄이는 것**이다.

## 5. 브라우저 결과


| 브라우저 행동 / ms | A1r4 | B1 | B2 | A2 |
|---|---|---|---|---|
| home 평균 | 1583.03 | 1470.02 | 1492.74 | 1563.08 |
| home p50 | 1469.45 | 1377.15 | 1389.28 | 1445.24 |
| home p95 | 2150.07 | 1986.63 | 1918.66 | 2417.99 |
| menu 평균 | 1065.70 | 950.60 | 1001.65 | 1076.86 |
| detail 평균 | 1192.34 | 1194.64 | 1169.72 | 1256.75 |
| detail p95 | 1771.80 | 1790.68 | 1749.93 | 1907.52 |


각 실행 home 12개이며 nearest-rank p95는 이 표본 수에서 최댓값이다. menu·detail은 실행당 3개뿐이므로 그 p95도 최댓값이며 꼬리 지연 일반화에 부족하다. 브라우저 지연에는 Streamlit 재실행·직렬화·전송·DOM 반영과 브라우저 대기 등이 섞인다. 내부 첫 조회의 약 250ms 감소를 화면 전체의 같은 비율 감소로 환산하지 않는다.

## 6. 같은 시각 서버 CPU·RSS·DB·Redis 대조

서버 JSONL을 부하기 `started_at_utc`부터 `elapsed_seconds`까지 부하 구간으로 잘랐다. 그 이전은 무부하, 이후는 회복 구간이다. host와 infrastructure는 한 행으로 수집되지만 원자적 동시 스냅샷은 아니다. `--interval 5` 외에 수집 비용이 있어 실제 행 간격은 대략 8.5초다. CPU 값은 각 구간 표본의 산술평균이고 순간 피크·총 CPU 시간을 정밀하게 보장하지 않는다. 프로세스 CPU 100%는 논리 코어 하나다.


| 지표 | A1r4 | B1 | B2 | A2 |
|---|---|---|---|---|
| UI 부하 전 RSS 평균 / MiB | 72.61 | 72.36 | 72.55 | 72.56 |
| UI 부하 중 RSS 평균 / MiB | 208.42 | 190.17 | 192.43 | 213.12 |
| UI 부하 중 RSS 최대 / MiB | 229.16 | 201.68 | 205.57 | 225.78 |
| UI 회복 RSS 평균 / MiB | 229.16 | 201.68 | 205.57 | 225.78 |
| UI 부하 CPU 평균 / % | 5.99 | 5.83 | 5.62 | 6.18 |
| UI 부하 CPU 최대 표본 / % | 46.98 | 36.42 | 28.23 | 47.45 |
| UI 회복 CPU 평균 / % | 0.32 | 0.33 | 0.35 | 0.34 |
| API 부하 CPU 평균 / % | 0.13 | 0.13 | 0.14 | 0.13 |
| PostgreSQL 부하 CPU 평균 / % | 1.74 | 1.17 | 1.08 | 0.50 |
| Redis 부하 CPU 평균 / % | 0.81 | 0.52 | 0.76 | 0.64 |
| Redis hits 차이 | 40.00 | 40.00 | 40.00 | 40.00 |
| Redis misses 차이 | 0.00 | 0.00 | 0.00 | 0.00 |
| Redis eviction 차이 | 0.00 | 0.00 | 0.00 | 0.00 |
| WSL 사용 Swap 최대 / MiB | 0.00 | 0.00 | 0.00 | 0.00 |


Redis 차이는 마지막 무부하 표본에서 첫 회복 표본까지의 누적 카운터 차이다. hits에는 세대 확인 등 제어 키도 포함되므로 hits 40을 사용자 요청 40개나 적중률 100%로 해석하지 않는다. 모든 실행의 miss·eviction 증가는 0이고 trace에 database_load가 없다. SQL 0과 함께 캐시 적중 경로라는 판단을 뒷받침한다.

PostgreSQL 컨테이너 CPU는 애플리케이션 외 활동도 포함하는 전역 값이다. SQL 0인 이번 시험으로 DB 쿼리 성능이 개선됐다고 주장할 수 없다. 이 JSONL에는 pg_stat_statements·연결 대기·쿼리별 시간이 없으므로 DB 내부 병목 분석은 포함되지 않는다.

UI의 부하 중 RSS 최대값 평균은 OFF 227.47MiB, ON 203.63MiB로 약 23.85MiB(10.48%) 낮았다. 회복 시 CPU는 약 0.3%로 돌아왔고 RSS는 각 실행의 최종 수준을 유지했다. 짧은 회복 구간의 메모리 유지 자체를 누수로 판정하지 않는다. RSS는 Streamlit 프로세스의 상주 메모리이며 WSL·Docker·Windows 전체 메모리나 순수 전용 메모리와 다르다.

CPU 평균은 OFF 약 6.08%, ON 약 5.73%였으나 낮은 부하와 성긴 샘플링을 고려하면 CPU 절감률을 핵심 성과로 제시하기에는 부족하다.

## 7. 사전 조회 카운터 정정과 제외 기록

`source=ui` 및 `run_id`로 센 값은 로그의 누적 행 수다. 시간이 지나거나 브라우저를 닫는다고 감소하지 않는다. 새 라벨에서 실제 조회가 없으면 처음부터 0을 유지하며, monitor_resources.py와 JSONL을 읽는 확인 명령은 UI 조회를 발생시키지 않는다. 3분 대기는 CPU/RSS의 무부하 기준을 기록하기 위한 것이다.

초기 initA1과 재시도에서 남아 있던 Slimjet의 앱 탭이 localhost로 연결해 약 60초마다 홈을 자동 갱신했다. Windows 연결 목록에서 Slimjet PID 15116의 127.0.0.1:80 연결을 확인했고, 사용자가 탭/브라우저를 종료한 뒤 연결이 사라졌다. 첫 initA1은 부하보다 앞서 초기화와 SQL 7개가 실행돼 이번 첫 조회 비교에서 제외했다. 과거 로그를 지우거나 유효한 결과와 혼합하지 않았다.

수정된 절차는 새 라벨로 UI를 시작하고, 부하 전에 누적 조회 수가 0인지 확인하는 것이다. 양수면 기다리지 말고 접속 탭을 종료한 뒤 새 라벨로 다시 시작한다. 부하가 시작된 이후 증가하는 것은 정상이다. initA1r4·initB1·initB2·initA2는 모두 이 조건을 통과했다.

## 8. 적용 판단과 다음 작업

현재 서버는 마지막 A2 측정을 위해 OFF로 실행된 상태다. 0.16.56 코드는 이미 배포됐으므로 이 결과 문서 때문에 양쪽 노트북의 압축파일을 다시 덮어쓸 필요가 없다. 16GB 부하기도 그대로 사용한다. 로컬 조회 서비스에는 지연 옵션을 켜서 사용하는 것을 권장한다. 코드의 배포 기본값 false는 이번 분석에서 변경하지 않았다.

32GB WSL에서 UI만 전환하는 명령:

```bash
cd /home/ckstn/progcons-news-poc
source venv/bin/activate
python -m progcons.cli background stop ui
export HOME_SHARED_SNAPSHOT_ENABLED=true
export PROGCONS_UI_FORCE_API=false
export PROGCONS_API_URL=http://127.0.0.1:8000
export PROGCONS_LOCAL_BACKEND_LAZY=true
# 현재 셸의 실험 라벨을 운영 조회에 재사용하지 않는다.
unset PROGCONS_READ_TRACE_RUN PROGCONS_READ_TRACE_FILE
python -m progcons.cli background start ui \
  --server.address=0.0.0.0 --server.headless=true
curl --retry 10 --retry-connrefused --retry-delay 1 --max-time 5 \
  -fsS -w '\n' http://127.0.0.1/_stcore/health
```

export는 현재 셸/기동한 프로세스에만 적용된다. 재부팅 후에도 유지하려면 프로젝트의 기존 .env에서 HOME_SHARED_SNAPSHOT_ENABLED=true, PROGCONS_UI_FORCE_API=false, PROGCONS_LOCAL_BACKEND_LAZY=true를 중복 없이 반영하고 실제 실행에 사용하는 서비스 환경에 충돌 값이 없는지 확인한다. 실험용 READ_TRACE_RUN/FILE이 .env에도 남아 있다면 이를 해제해야 과거 라벨에 운영 기록이 섞이지 않는다. 이 보고서는 사용자 노트북 설정을 직접 변경하지 않았다.

캐시 미스·Redis 장애의 DB fallback, 동시 첫 초기화, 실패 후 재시도는 구현 환경 회귀 테스트에서 검증했다. 실제 두 노트북의 이번 부하는 모두 캐시 적중이므로 장애·미스 성능은 별도 운영 검증 범위다. 테스트를 위해 운영 Redis 전체를 비울 필요는 없다.

다음 화면 최적화는 이 초기화 변경을 ON으로 고정한 상태에서 별도 실험으로 진행한다. 먼저 Streamlit 재실행·데이터 직렬화/전송·렌더링 대기를 구분해 어느 부분이 남은 약 1–2초를 차지하는지 측정하고 한 번에 한 요소만 바꾼다. 새 프론트엔드의 A/B는 API/직접 조회와 초기화 실험의 성과를 합산하지 않고 독립적인 기준으로 비교한다. 이번 가벼운 growth 시험만으로 최대 동시접속자나 최대 TPS를 확정하지 않는다.

## 9. 근거 파일과 재현

입력은 사용자가 올린 네 ZIP의 ui-summary.json·ui-events.csv·ui-visits.csv·scenario-plan.json, 각 parity JSON, 각 server JSONL, 최신 누적 reader-init-ab-reads(4).jsonl이다. ZIP 내부 실행 라벨은 initA1r4, initB1, initB2, initA2다. 아래 SHA256은 업로드 원본 바이트 기준이다.


| 파일 | SHA256 |
|---|---|
| reader-init-A1r4.zip | d3d3bdb7835703f6d79bb79ca75046a747afcac1c618c0153d46e1d1059f0f5e |
| reader-init-A1r4-parity.json | 7a88b5b577e9d87b2a8342fd185fb4347ff09ccad44024d2c26d11f9eeb7b32d |
| reader-init-A1r4-server.jsonl | c6e8d3ff8dc18dbc688abec7237c463edf403c0f26b224f0b15b46948bd8fdec |
| reader-init-B1.zip | f2b8fe9f3d207cf688b73906d86f75b2eef7f9a373e4010d162dacecbd2d1a51 |
| reader-init-B1-parity.json | d76f28845472b4891a64caac13275cefc46193ca4ea27a2067d2714fff86028f |
| reader-init-B1-server.jsonl | e2d0ad4f5348a3abff43fa096cc98f12310335988fc2ae3709875370ef2b477b |
| reader-init-B2.zip | 0895fe8f5e7aa19dc10613b6f678844b5af1b7e1eb97db84e95d9153ac76aa08 |
| reader-init-B2-parity.json | 50b260d772509539fea96377b650e11c00b71e4f1c0d471db9747b2f6b7ada63 |
| reader-init-B2-server.jsonl | 9cc061230210de07e043b885aa00b6e200bbf1c467e698669c229fe53d3172c8 |
| reader-init-A2.zip | 630662c99d78b4e3a01e9b473329ed15826aaee80d80fdf4e4e461e108dd6590 |
| reader-init-A2-parity.json | e47dba30cc06f0f8e924ce31fffba70cc11447ccb209bc90afc1dc49e3024db0 |
| reader-init-A2-server.jsonl | e1435185d9b2123175fa9835dfa421fc789b29cbd4d449080950853c068e1487 |
| reader-init-ab-reads(4).jsonl | e2403b25eb51d9701033f76f43946408c22688d6183572be9e0469b8127a1007 |


비교 스크립트 재현 예시는 ZIP 내용이 각 reports/performance 디렉터리에 있고 최신 누적 trace를 원래 경로에 저장한 경우다. 출력 JSON이 이미 존재하면 다른 이름을 사용한다.

```bash
python scripts/compare_ui_transport.py --experiment local-init \
  --a reports/performance/reader-init-A1r4 \
  --b reports/performance/reader-init-B1 \
  --a-trace logs/performance/reader-init-ab-reads.jsonl \
  --b-trace logs/performance/reader-init-ab-reads.jsonl \
  --output-json reports/performance/reader-init-pair1-final.json

python scripts/compare_ui_transport.py --experiment local-init \
  --a reports/performance/reader-init-A2 \
  --b reports/performance/reader-init-B2 \
  --a-trace logs/performance/reader-init-ab-reads.jsonl \
  --b-trace logs/performance/reader-init-ab-reads.jsonl \
  --output-json reports/performance/reader-init-pair2-final.json
```

이 비교 외에 본 보고서 작성 시 부하 구간 밖의 trace 유무, 첫 초기화 단계, PID, 네 parity의 응답 해시 일치, 구간별 자원과 누적 Redis 차이를 별도로 검증했다. 새 브라우저 부하를 실행하거나 서버를 재시작해서 얻은 수치를 추가한 것이 아니라 업로드된 원본을 분석한 결과다.
