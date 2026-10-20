# 연구 호출별 사용량 기록
2026-10-06 추가. 운영판 0.16.48 / cohort 전용판 0.16.44.3 공통.

## 적용
1. 실행 중인 연구 작업과 scheduler를 정상 종료한다.
2. 이번 압축본의 코드·문서를 반영한다. 기존 .env, DB, DB 백업, logs, data, 연구 JSON 및 보고서를 보존한다.
3. 기존 가상환경과 기존 실행 명령으로 연구 작업 또는 scheduler를 다시 시작한다.

새 외부 패키지와 DB 테이블은 추가하지 않았다. 이 변경을 위해 init-db, upgrade-schema, 강제 재분석을 실행할 필요가 없다. .env 교체도 필요 없다.

원자료 보관 기간, DB 백업 보관 기간, 결정 캐시 보관 기간, 연구 목표·임계값·모델·프롬프트·표본 방식·legacy 포함 정책·시간 예산·스케줄 설정은 변경하지 않았다. cohort 전용판의 원자료 보관 기본값 720시간도 유지했다. 크레딧 오류 중단 정책과 재시도 횟수도 이번 로깅 변경으로 바꾸지 않았다.

## 기록 위치
기존 MANAGER_AGENT_LOG_DIR 설정을 그대로 사용하며, 그 아래 api_usage 폴더에 JSONL을 추가한다. 기본 경로는 다음과 같다.

- cohort 전용판: logs/api_usage/cohort.jsonl
- 운영판: logs/api_usage/operations.jsonl

기존 .env에 API_USAGE_ENVIRONMENT를 지정했다면 그 값이 우선한다. cohort 전용판은 지정하지 않아도 cohort로 기록한다. 운영판에서 연구 기능을 사용하면 environment=operations, workload=research로 구분한다.

Manager/Agent 로그 컨텍스트가 없어도 연구 사용량 파일이 기록된다. Windows/POSIX 파일 잠금으로 동시 실행 워커의 JSONL 추가 기록을 보호한다. 기존 schedule.log/research.log 출력 형식은 유지한다. 기존 로그 파일에는 덧붙이며 자동 삭제·새 보관 기간은 도입하지 않았다.

## 호출 한 건의 의미와 항목
실제 Responses API 요청이 완료되거나 오류를 반환할 때 요청마다 한 줄을 기록한다. 댓글 30개 작업이 내부에서 여러 요청으로 나뉘면 나뉜 요청 각각 기록한다. 재시도 역시 별도 줄이다. 로컬 결과 재사용, 대기열 실패 등 실제 API 호출이 없는 작업은 요청 수에 넣지 않는다.

| 항목 | 의미 |
|---|---|
| environment / workload / workflow | 실행 환경, 연구·운영 구분, 작업 경로 |
| research_run_id / family_key / topic_id / category | 연구 실행, 독립 이슈, 대표 Topic, 실제 Topic 분야 |
| model / schema / reasoning_effort | 요청 모델, 응답 스키마, reasoning 설정 |
| prompt_version / metric_version / sampling_version | 연구 결과의 설정 버전 |
| call_id | 실제 API 시도마다 고유한 로컬 ID |
| request_group_id / request_index | 한 parse 작업의 분할·재시도 묶음과 실제 호출 순서 |
| attempt / is_retry / retry_of_call_id | 같은 하위 요청의 시도 번호와 직전 재시도 연결 |
| response_id / request_id | API가 반환한 응답·요청 식별자 |
| success / reason / provider_error_code / http_status | 성공, 실패 종류, 제공자 오류 코드, HTTP 상태 |
| started_at / finished_at | 실제 호출 시작·종료 시각, UTC 오프셋 포함 |
| duration_seconds / attempt_queue_seconds | 호출 한 번의 소요 시간, 해당 시도의 대기 시간 |
| call_seconds / queue_seconds | 같은 parse 묶음의 누적 호출·대기 시간 |
| usage.input / output / total | API가 보고한 입력·출력·총 토큰 |
| usage.reasoning / cached_input / cache_write | reasoning·캐시 읽기·캐시 쓰기 토큰 |
| usage_reported | 응답에 사용량이 있는지 |
| comment_count | 실제 하위 요청에 포함된 댓글 수 |
| *_sha256 | 원문을 기록하지 않고 입력 변경을 비교할 수 있는 해시 |

실패 응답에 사용량이 있으면 유지한다. API가 사용량을 반환하지 않으면 해당 필드는 null이며 무료·0토큰이라는 의미가 아니다. 미지원 cache_write_tokens도 null이다. reasoning은 출력에 포함된 세부 값이며 캐시·reasoning을 total에 다시 더하지 않는다.

is_retry는 같은 하위 요청의 재시도를 표시한다. 출력 실패 후 더 작은 댓글 요청으로 분할하는 작업은 새 하위 요청이므로 attempt=1일 수 있다. request_group_id와 request_index, comment_count로 동일 작업의 추가 호출을 함께 추적한다.

API 키, 기사·댓글 원문, 프롬프트 본문, API 오류 본문은 사용량 파일에 기록하지 않는다. 로그 저장에 실패하면 경고를 출력하고 분석 결과를 그대로 반환한다. 기존 댓글 판정 캐시와 연구 완료 상태는 유지한다.

## 집계
두 압축본 모두 같은 읽기 전용 명령을 지원한다.

~~~powershell
python -m progcons.cli usage-report --from-date 2026-10-06 --to-date 2026-10-08
~~~

기간은 KST 날짜이고 종료일은 포함하지 않는다. 위 명령은 10월 6일과 7일을 집계하며 API 호출이나 DB 변경을 하지 않는다.

텍스트 파일로 저장:

~~~powershell
python -m progcons.cli usage-report --from-date 2026-10-06 --to-date 2026-10-08 | Out-File -Encoding utf8 usage_1006_1007.txt
~~~

Ubuntu:

~~~bash
python -m progcons.cli usage-report --from-date 2026-10-06 --to-date 2026-10-08 > usage_1006_1007.txt
~~~

기본 경로 이외의 로그는 --log-dir로 지정할 수 있다. 날짜·환경·작업·모델·스키마·분야·workflow·reasoning 설정별로 requests, failed, retries, 토큰 합계, 사용량 미보고 건수 및 필드별 미보고 건수를 보여 준다. 중복 call_id는 한 번만 집계한다. 기존 0.16.47 로그에 없던 새 필드는 소급 생성하지 않는다.

향후 원인 분석에는 두 환경의 api_usage 폴더와 usage-report 출력물을 함께 제공한다. 실제 기록은 업데이트 후 재시작한 프로세스의 호출부터 남는다. 과거 로그에서 기록되지 않은 토큰을 복원하지 않는다.

