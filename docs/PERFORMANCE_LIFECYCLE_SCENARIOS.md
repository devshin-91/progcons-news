# 2·3단계 실행: 16GB 생성기에서 할 일

2026-10-16 / 생성기 revision `2026-10-16.1`. 1단계의 실제 UI 실행은 실패 없이 완료됐다. [측정 기록](PERFORMANCE_CHECKPOINT_20261016.md)에 조건과 해석을 남겼다. 이 문서는 시나리오의 **구현과 실행 방법**이다. 이후 2·3단계와 서버 관측까지 실행했고 [실측 결과](PERFORMANCE_RESULTS_20261016.md)에 별도 기록했다.

## 1. 적용 범위

이 생성기 시나리오를 추가하던 단계에서는 32GB 서비스·Nginx·모니터를 유지했고 서버 업데이트나 DB 복원은 필요 없었다. 이후 홈 캐시 최적화에서는 서버만 0.16.54로 변경했다. 전체 이력은 [통합 케이스 스터디](PERFORMANCE_CASE_STUDY_20261016.md)에 있다. **16GB 프로젝트**에 같은 압축본의 다음 세 파일을 함께 반영한다. 기존 `bench-read-api`도 계속 사용할 수 있다.

- `scripts/bench_streamlit_ui.py`: 기존 `--profile early` 유지, 새 `--scenario growth|burst` 지원
- `scripts/simulation_model.py`: 공통 방문 일정·시간대·캐시 키 계획
- `scripts/bench_read_scenario.py`: 3B 읽기 API 압력·회복 측정

현재 16GB에서 Playwright가 이미 실행됐으므로 브라우저를 다시 설치할 필요는 없다. CLI는 프로젝트 루트의 활성 venv에서 실행한다. UI 주소는 `/`, API 주소는 `/api`다.

| 위치 | 실험 중 할 일 | 저장되는 결과 |
| --- | --- | --- |
| 32GB / WSL Ubuntu | API·UI·Nginx 유지, API/UI PID·RSS·CPU·가용 RAM·Swap·DB/Redis 관측 | 서버 모니터 JSONL, 앱 로그 |
| 32GB / Windows | 현재 IP·portproxy·방화벽 연결 유지 | 변경했다면 설정과 시각 기록 |
| 16GB / Windows | 아래 시나리오를 **하나씩** 실행, 생성기 CPU·RAM도 관찰 | 각 output-dir의 계획·CSV·요약 JSON |

서버와 생성기 모두 무부하·실험·종료 후 회복을 기록한다. 종료 후에는 3~5분 관찰한다. 동일 날짜·조회 모드·수집 활동·캐시 조건을 기록하고 UTC 시각으로 비교한다.

## 2. 먼저 실행할 2단계: 시간대별 유입과 체류

```powershell
python scripts/bench_streamlit_ui.py --base-url http://192.168.0.78/ --briefing-date 2026-10-10 --scenario growth --headed --users 5 --visits 12 --timeline-seconds 180 --seed 42 --output-dir reports/performance/stage2-growth
```

가상 하루의 도착 시각만 180초로 압축한다. 모든 방문이 같은 실험 시작 시각을 공유한다. **체류·클릭·네트워크 대기는 실제 초**이며 24시간 운영을 재현하는 시험은 아니다. 마지막 방문의 체류·클릭 때문에 총 실행은 180초보다 길 수 있다.

| 페르소나 | 계획 비중 | 가상 시간대별 상대 도착 가중치 | 실제 체류 |
| --- | ---: | --- | ---: |
| office | 30% | 07~09·11~13·17~19시 8, 나머지 1 | 8~12초 |
| deep_reader | 20% | 14~18·22~02시 6, 나머지 1 | 65~90초 |
| lurker | 40% | 전 시간 1 | 5~12초 |
| explorer | 10% | 12~24시 2, 나머지 1 | 15~30초 |

이 값은 실측 사용자 통계가 아니라 명시한 실험 가정이다. 비중은 최대 나머지 방식으로 정수화한다. 위 12방문은 office 4, deep_reader 2, lurker 5, explorer 1로 계획된다. 작은 방문 수로 시간대 분포를 검증하지 않는다. 같은 seed는 같은 계획을 만들지만 네트워크와 실행 결과는 달라질 수 있다.

office/lurker는 홈 중심, explorer/deep_reader는 메뉴·상세를 조회한다. 과거 날짜 데이터가 실제로 있음을 확인한 뒤에만 `--archive-date YYYY-MM-DD`를 추가하면 deep_reader가 날짜를 변경한다. 날짜를 지정하지 않으면 과거 날짜 경로는 시험하지 않는다. `--dwell-seconds`를 추가하면 모든 체류를 덮어쓰므로 초기 페르소나 실험에서는 생략한다.

서버 요청 없이 계획만 보려면 같은 명령에 `--plan-only`를 추가하고 별도 output-dir을 쓴다. 기본 최대 실행 시간은 600초다. 더 긴 실험은 `--max-duration`도 조정해야 하며 시간 초과 시 부분 결과와 취소 방문을 남긴다.

## 3. 3A: 같은 이슈로 유입 급증·반복 조회

2단계 결과와 자원 회복을 확인한 다음 실행한다.

```powershell
python scripts/bench_streamlit_ui.py --base-url http://192.168.0.78/ --briefing-date 2026-10-10 --scenario burst --headed --users 5 --visits 10 --timeline-seconds 120 --refreshes 3 --refresh-interval 2 --seed 42 --output-dir reports/performance/stage3a-burst
```

120초를 준비 20%·집중 40%·회복 40% 구간으로 나누고 방문 도착을 각각 15%·70%·15% 확률로 배치한다. 적은 방문 수에서는 정확히 15/70/15로 나뉘지 않는다. 사전에 실제 홈의 첫 공개 관점 링크를 한 번 찾아 고정하며 hot_issue_reader 80%가 그 이슈를 공유한다. explorer 20%는 다른 탐색 경로를 사용한다. 체류 후 방문당 3번, 각 2초 간격으로 현재 페이지를 새로고침한다.

사전 링크 탐색은 측정 방문 수에서 제외되고 캐시를 예열할 수 있다. `hot_topic_id`로 실제 공유 이슈를 확인한다. 새로고침은 Streamlit 재접속을 포함할 수 있으므로 같은 WebSocket을 계속 유지했다는 뜻은 아니다. 이 실험은 정상 조회 급증이며 봇 차단 정책 검증을 포함하지 않는다.

## 4. 3B: 유효 캐시 키를 바꾼 읽기 압력과 회복

3A와 동시에 실행하지 않는다. 아래는 낮은 시작 조건이다.

```powershell
python scripts/bench_read_scenario.py --base-url http://192.168.0.78/api --briefing-date 2026-10-10 --users 5 --rate 5 --duration 120 --seed 42 --output-dir reports/performance/stage3b-cache-pressure
```

`rate`는 전체 최대 요청/초다. 준비 24초는 1 RPS, 압력 48초는 5 RPS, 회복 48초는 1 RPS로 **총 312개**를 계획한다. 사전 기준 홈 조회 1건은 집계에서 제외한다. 압력 구간의 80%는 홈 API의 유효한 `top_limit=1..20`, `category_limit=1..100` 조합을 순회하고, 20%는 기준 키를 조회한다. 준비·회복은 기준 키를 쓴다. 이 조건에서는 서로 다른 변형 키 192개와 기준 키 1개가 계획된다.

이는 현재 서버 캐시 키의 실제 구성에 맞춘 다양성 실험이다. **실제 캐시 미스를 측정했다고 간주하지 않는다.** 이미 예열된 키, Redis 사용 여부, 서버 버전에 따라 효과가 달라진다. Redis hit/miss 전후 차이와 API·DB 자원을 함께 확인한다. Redis 전역 카운터에는 다른 클라이언트도 포함된다. 결과 크기도 바뀌므로 지연 변화 전부를 캐시 효과로 단정하지 않는다.

GET 조회만 사용하며 응답 본문은 저장하지 않는다. API 경로·서버 캐시 정책이 변경되면 키 구성을 다시 확인해야 한다. 이 도구는 읽기 패턴에 대한 자원 압력을 만들며 악성 봇 탐지·인증·제한 정책의 합격 여부는 판정하지 않는다.

## 5. 결과 해석과 다음 도구

| 결과 | 확인할 값 | 해석 |
| --- | --- | --- |
| UI `scenario-plan.json` | 도착 시각·가상 시간·페르소나·체류 | 실행 전 계획 |
| UI `ui-visits.csv` | 실제 시작·도착 지연·방문 상태 | 계획을 실제로 재현했는지 |
| UI `ui-summary.json` | finished/failed/capacity_skipped/cancelled, action_latency_ms | 방문 성공과 동작별 지연; HTTP p95와 비교하지 않음 |
| API `api-events.csv`, `api-summary.json` | 구간별 오류·지연·요청/생략·variant 수 | 준비→압력→회복의 변화; 지연에는 오류 응답도 포함 |

새 `--scenario`는 정해진 시각에 도착시키는 방식이다. `users` 상한에 도달하면 방문·요청을 뒤로 미루지 않고 **skipped-capacity**로 기록한다. 이는 서버 오류와 별도이며 계획을 다 실행하지 못했다는 뜻이다. 생성기 자원과 실제 체류를 확인한 뒤 방문 규모·상한을 조정한다. 기존 `--profile early|growth|burst`는 기존처럼 상한까지 기다리는 방식이며 새 시간대 시나리오는 `--scenario`를 사용해야 한다.

정상 exit code 0, 방문/요청 오류 1, 용량 생략·취소·사전 탐색/정리 실패 등 불완전 실행 2를 구분한다. `peak_active_contexts`는 생성기가 관리한 브라우저 context 수이며 서버의 실제 WebSocket 수가 아니다. 별도 세션 상태 간섭 assertion과 메모리 누수 판정은 아직 포함하지 않았다.

이번 추가 코드는 일정·용량 생략·오류·취소·자원 정리·기존 early 호환성을 자동 테스트했다. UI 실행부는 브라우저 대역으로 검증했고, 이 작업 환경의 Chromium 다운로드 실패로 **신규 시나리오의 실제 브라우저 통합 실행은 미확인**이다. 이 문장을 작성한 뒤 사용자 Windows에서 growth/burst도 실행했고 그 결과와 서버 관측은 실측 결과 문서에 기록했다.

2·3단계의 실제 결과를 확보한 뒤, 같은 날짜·조회 비율·예열·관측 조건을 고정해 Locust와 nGrinder의 비교 실험을 추가한다. 도구 교체 자체를 최적화 성과로 삼지 않고 변경 전후 오류율·처리량·지연·CPU/RAM·DB 부하를 비교한다. 두 도구의 공통 계획·실행 파일과 [별도 안내](PERFORMANCE_LOAD_TOOLS.md)를 추가했다. 현재는 도구 실측·최적화·추가 진단까지 완료했고 [실측 결과](PERFORMANCE_RESULTS_20261016.md)에 기록했다. 이 문서의 명령은 완료한 시나리오의 재현 절차다.
