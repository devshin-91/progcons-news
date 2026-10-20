# 작업 시작과 주요 이슈 공개 시각 분리

2026-10-07 · 운영 0.16.51. 코호트 전용판의 시간별 수집·연구 예약은 변경하지 않는다.

## 확정된 일정

| KST 작업 시작 | 분야별 게시 | 주요 이슈 예정 공개 |
| --- | --- | --- |
| 03시 | READY 완료 즉시 | 당일 06시 아침 |
| 09시 | READY 완료 즉시 | 당일 12시 오후 |
| 15시 | READY 완료 즉시 | 당일 18시 저녁 |
| 21시 | READY 완료 즉시 | 익일 00시 새벽 |

기본 `MANAGER_CYCLE_HOURS=6`, `MANAGER_FIXED_BRIEFING_SCHEDULE=true`, `CATEGORY_AGENTS_ENABLED=true`, `FEED_TIMEZONE=Asia/Seoul`을 사용한다. 하루 네 회차를 유지하면서 각 브리핑 경계의 세 시간 전에 준비한다. 두 분야 분석 슬롯·공통 165분 예산·API 제한·기사 및 댓글 범위·분야별 댓글 기준은 유지한다.

기존에도 일부 회차의 Manager 결과를 다음 6시간 경계까지 숨기는 기능이 있었다. 이번 변경은 6시간 회차를 03시 기준으로 정렬하고, 다음 작업 시각과 세 시간 뒤의 주요 이슈 공개 시각을 별도로 계산한다. 예를 들어 03시 회차의 다음 작업은 09시, 예정 공개는 06시다. 기본 조회·로그·runtime-info에 이 구분을 반영했다.

## 준비·실패·지연 처리

- Manager는 완료된 분야와 부분 성공한 게시물을 편집해 snapshot을 DB에 저장한다. 일찍 끝나면 예정 시각 전에는 주요 메뉴에 보이지 않는다. 분야 메뉴에는 이미 완료된 글이 보인다.
- 독자 조회가 `main_visible_at`을 확인하므로 scheduler가 경계 시각에 꺼져 있어도 미리 저장된 snapshot은 예정 시각 이후 읽을 수 있다. 예약 공개 작업은 LLM 분석 없이 캐시 무효화·예열만 한다. 분석 작업의 장시간 잠금을 기다리지 않는다.
- 경계 시각까지 snapshot을 준비하지 못하면 미완성 결과를 공개하지 않는다. 늦게 완료하면 실제 완료 시각부터 공개하고 예정 시각·지연을 표시한다. 지연 결과의 주요 시간대는 원래 목표 시간대로 유지한다. 다른 날의 새벽 브리핑으로 잘못 이동시키지 않는다.
- 일부 분야 실패가 있으면 완료 결과를 보존하고 부분 결과임을 표시한다. 현재 구조는 Manager가 최종 snapshot을 저장한 뒤 공개한다. 진행 중 Manager의 미확정 결과를 중간에 주요 메뉴로 승격시키지 않는다.
- 21시 회차의 주요 이슈는 다음 날 새벽이다. 개별 Agent 글의 날짜는 실제 READY 시각을 그대로 사용한다. 자정 전 글의 게시 날짜를 다음 날로 바꾸지 않는다.
- 회차끼리 실행이 겹치지 않게 기존 잠금·선점·동일 window 재실행 차단을 유지한다. `--run-now`는 즉시 현재 window를 실행하고 이후 정규 예약은 옮기지 않는다. 00~03시의 현재 window는 전날 21시 회차이며 이미 실행된 경우 건너뛴다.
- 화면 자동 조회는 기존 기본 60초다. 서버에서 공개 가능해지는 시각과 열린 브라우저에서 다음 갱신으로 보이는 시각은 최대 한 갱신 주기 차이가 날 수 있다. PC 정지·네트워크 장애에서 정시 도달을 보장하는 것은 아니다.

`ManagerCycle`의 기존 필드를 사용하고 예정 시각은 `report_json.window.main_scheduled_at`에 저장한다. 실제 공개 가능 시각은 기존 `main_visible_at`, 준비 완료는 `finished_at`이다. 지연·부분 상태는 응답에 포함되며 UI에 표시한다. 부분 표시는 분야 오류뿐 아니라 다른 실행·편집 오류가 기록된 completed_with_errors도 포함한다. 새 DB 테이블·컬럼을 추가하지 않는다. 기존 회차의 JSON에 예정 시각이 없어도 옛 공개 시각 기준으로 계속 읽는다. 과거 게시물을 이동·재분석하지 않는다.

## 기존 환경에 적용

진행 중 회차가 끝난 뒤 기존 schedule을 종료하고 코드·문서를 교체한다. `.env`, DB, data, logs, backups, 누적 연구 자료를 유지한다. 코호트 PC에는 이 운영 ZIP을 덮어쓰지 않는다.

운영 프로젝트 루트의 기존 가상환경에서:

```text
python scripts/configure_category_agents.py --briefing-schedule-only
python scripts/configure_category_agents.py --briefing-schedule-only --write
python -m progcons.cli runtime-info
```

첫 명령은 바꿀 키 이름만 보여준다. 두 번째는 `MANAGER_CYCLE_HOURS=6`, `MANAGER_FIXED_BRIEFING_SCHEDULE=true` 두 키만 수정하며 기존 환경 파일의 안전 백업을 만든다. DB·키·모델·보관·연구·댓글 정책은 수정하지 않는다. `.env`를 예제로 통째로 교체하지 않는다. OS 환경변수는 `.env`보다 우선하므로 runtime-info에서 `fixed_briefing_schedule=true`, `cycle_start_hours=[3,9,15,21]`을 확인한다.

기존 방식으로 schedule, API, UI를 재시작한다. background를 사용한 경우:

```text
python -m progcons.cli background start schedule
python -m progcons.cli background restart api
python -m progcons.cli background restart ui
```

중복 schedule을 추가로 띄우지 않는다. 이번 패치 자체에는 init-db, upgrade-schema, 강제 분석이 필요 없다. 0.16.47 이전에서 한 번에 갱신한다면 그 버전의 새 테이블 적용 안내도 확인한다.

이전 00·06·12·18 시작 방식은 `MANAGER_FIXED_BRIEFING_SCHEDULE=false`로 선택할 수 있다. 기존 2·3시간 모드는 해당 간격의 정각 예약을 유지하며 새 고정 일정은 6시간 모드에서만 동작한다.

## 모델과 보존 결정

공개 추출·종합·검증·관점·댓글과 Agent 탐색, 연구 judge의 기본을 Luna로 유지·정렬한다. 편집 역할인 Manager는 기존 Sol이다. mini로 자동 전환하거나 무료 토큰을 전제로 모델을 선택하지 않는다. 기존 `.env`의 명시적 모델 값은 자동 변경하지 않으므로 runtime-info의 analysis_models·research_judge_model로 확인한다. 연구 모델을 바꿔 완료분을 재분석하는 명령은 실행하지 않는다. 독립 연구 목표 200과 기존 표본·지표·보관 정책을 유지한다.

## 검증

Asia/Seoul 및 UTC 입력, 네 시작/공개 시각, 익일 00시, 03시 이전 재시작, 공개 전 주요 숨김·분야 노출, 지연·부분 결과의 목표 날짜 유지, 즉시 실행 후 정규 예약 유지, 2·3시간 및 이전 6시간 호환, 공개 작업의 무분석·잠금 독립, 환경 변경 범위와 백업을 회귀 검사한다. 실제 서버 배포·PostgreSQL·유료 LLM 분석과 하루 네 회차의 완료율은 이 로컬 검증에 포함하지 않는다.


로컬 전체 검증: Linux/Python3.12/OpenAI SDK3.24.0, pytest **464 passed**(169.85초), 전체 Ruff 통과. 실제 Windows·운영 PostgreSQL·유료 API·배포 후 정시 완료율은 별도 확인한다.
