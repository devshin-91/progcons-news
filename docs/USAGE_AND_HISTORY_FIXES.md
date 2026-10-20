# 사용량 증가·과거 게시물·토큰 로그 개선

2026-10-06 / 운영본 0.16.47. 운영 서버에는 아직 적용하지 않았다. 기존 0.16.46의 6시간 주기와 조회 개선을 포함한다.

## 1. 사용량 증가 원인

자료는 `openai_usage_0922_1006.txt`의 API 집계다. 조회 구간은 KST 9월 22일 00시부터 10월 6일 18:26:29까지이며 마지막 날은 일부다. 입력에 캐시 읽기·쓰기가 이미 포함되어 있으므로 캐시를 총 토큰에 다시 더하지 않았다.

| 같은 길이의 완료된 주 | 요청 수 | 입력+출력 토큰 |
|---|---:|---:|
| 9월 22–28일 | 4,982 | 약 2,615만 |
| 9월 29일–10월 5일 | 18,628 | 약 8,618만 |
| 증가 배율 | 3.74배 | 3.30배 |

전체 평균 요청당 토큰은 약 12% 감소했다. 따라서 전체 기간의 증가는 호출 수 증가가 주된 요인이다. 별도로 10월 5일 Luna는 전날보다 요청 수가 약 46%, 요청당 입력이 약 52% 증가했다. 그날에는 호출 증가와 입력 증가가 함께 발생했다.

| 모델 | 요청 수 | 입력 | 출력 | 합계 |
|---|---:|---:|---:|---:|
| gpt-5-mini | 2,655 | 5,805,033 | 10,954,091 | 16,759,124 |
| gpt-6-luna | 21,713 | 55,518,496 | 42,567,523 | 98,086,019 |
| gpt-6-sol | 219 | 2,517,182 | 188,380 | 2,705,562 |

Luna가 처음 관측된 시간은 9월 26일 12–13시 KST, Sol은 10월 2일 21–22시 KST다. 이는 계정에서 관측된 첫 사용이며 특정 운영 배포 시각을 뜻하지 않는다. 코드 기본 모델 변경 시점과 계정 첫 사용을 혼동하지 않는다.

분야 확대는 분석 후보·기사·댓글을 늘리고, Agent별 탐색과 Manager 편집은 별도 요청을 만든다. cohort도 별도 분석을 수행한다. 하지만 모든 모델의 project와 API key가 동일해 기존 집계만으로 운영/cohort 비율이나 분야별 기여율을 확정할 수 없다. 모델별 토큰을 곧바로 프로세스별 사용량으로 해석하지 않는다.

코드에서 확인한 낭비 경로는 새 사이클에서 새 Topic ID를 만들면 동일한 기사·댓글에도 Topic 단위 캐시가 끊기는 점이다. 이번 버전은 실제 입력·문맥·모델·프롬프트·스키마·reasoning 설정을 해시하여 다음 결과를 재사용한다.

- 동일 기사 입력의 중립 이슈 종합·검증, 기사 관점, 이슈 관점.
- 동일한 이슈 문맥과 동일 댓글 본문의 댓글 판정. 새 Topic에도 판정 행을 연결하여 집계와 감사 이력을 유지한다.
- 새 댓글은 새 댓글만 판정한다. 기사나 이슈 문맥이 바뀌면 해당 문맥의 댓글을 다시 판정한다. 강제 분석은 재사용을 우회한다.

댓글 요청의 문맥은 주장과 가치 판단 설명·입장 축을 유지하고 댓글 판정에서 사용하지 않는 기사·근거 연결 ID를 줄였다. 매 배치의 댓글 ID를 JSON 스키마에 박아 넣던 방식도 제거했다. 반환된 ID가 입력과 정확히 일치하는지, 중복·누락·외부 ID가 없는지는 수신 후 계속 검증한다.

Luna 입력의 캐시 쓰기는 39,914,392, 읽기는 9,900,135 토큰이다. 동적 댓글과 ID까지 매번 캐시에 쓰던 경로를 개선하여 Luna/Sol에는 고정 지시문과 스키마까지 명시적 캐시 경계를 설정했다. 캐시 적중은 서버 라우팅·최소 길이·유효기간에 따라 달라지며 보장되지 않는다. 6시간 사이클 간 재사용은 이 API 캐시 대신 DB 분석 재사용이 담당한다. [공식 캐시 문서](https://developers.openai.com/api/docs/guides/prompt-caching)

새 재사용 캐시는 원문 입력을 저장하지 않으며 검증된 분석 결과만 저장한다. 기존 `DECISION_CACHE_RETENTION_DAYS` 기간에 맞춰 원문 정리 작업에서 만료 캐시를 삭제한다. 기존 게시된 분석과 연구 보관 기간은 유지한다. 기존 완성된 Topic 분석은 그대로 읽으며 새 캐시에 없는 구버전 결과를 무조건 다른 Topic에 복사하지 않는다.

## 2. 첨부 텍스트에서 확인한 문제

10월 5일 저녁 진단에서 8477·8438·8448은 빠르게 ValueError로 실패하고 8480·8377은 정상이다. LLM 호출은 0이었다. 이 결과는 단순한 분석 대기보다 게시/분석 연결 문제를 먼저 확인해야 한다는 근거다. 다만 원래 진단은 ValueError의 상세 원인을 기록하지 않아 운영 DB의 정확한 원인은 아직 확정되지 않았다.

로컬에서 재현한 경로는 공개 목록 중복 정리가 `TopicPublication`을 삭제한 후, 저장된 Manager 브리핑이 옛 Topic 링크를 계속 가리키는 경우다. 이번 버전은 중복 정리 전에 게시 이력을 보존하여 옛 URL에서 당시 분석을 읽게 한다. 미게시 분석을 임의로 공개하지 않는다.

이미 삭제된 연결은 완료된 Manager 브리핑의 게시 증명과 당시 READY 작업의 분석 artifact가 유일하게 일치할 때만 복구한다. artifact가 없거나 모호한 경우 `skipped`로 남긴다. 새 브리핑에는 artifact ID와 분석 버전을 함께 저장한다. 복구는 목록에 중복을 재등록하거나 분석 API를 호출하지 않는다.

크레딧 실패 자료는 release 232–264의 33개 building, 크레딧 실패 작업 169개, 다른 실패 0개였다. 생성 시각은 KST 10월 6일 03:30–16:01이므로 10월 5일 저녁 상세 오류와 구분한다. 실패 복구는 기존 READY를 보존하고 실패·미착수 작업을 원래 릴리스에서 처리한다. 분석 비용은 발생한다.

추가로 한 워커에서 크레딧 오류가 발생하면 같은 로컬 로그 경로·같은 키를 쓰는 다른 워커의 새 요청도 5분간 멈춘다. 이미 전송된 호출과 다른 서버의 워커는 이 로컬 중단으로 취소되지 않는다. 충전 후 명시적 크레딧 재시도는 이 중단 상태를 해제한다.

## 3. 로그로 확인할 항목

API의 각 실제 호출 시도마다 `logs/api_usage/operations.jsonl` 또는 `cohort.jsonl`에 기록한다. 경로는 `MANAGER_AGENT_LOG_DIR`을 따른다. 성공뿐 아니라 토큰을 사용한 구조화 응답 실패·재시도도 포함한다.

기록 항목: 환경, 연구/운영 작업, Manager/Agent 역할, 분야·cycle·Topic·workflow, 모델·schema·reasoning, 댓글 수, 프롬프트/입력/schema 해시, 응답·요청 ID, 출력 상한, 시간, 오류 코드, 입력·출력·reasoning·캐시 읽기/쓰기 토큰. 원문과 API 키는 기록하지 않는다. API가 토큰을 제공하지 않은 실패는 null로 기록하며 0토큰으로 단정하지 않는다. reasoning과 캐시 토큰은 이미 출력/입력에 포함된 세부 항목이다.

`usage-report`는 KST 날짜·환경·작업·모델·schema·분야·workflow·reasoning별 요청·실패·토큰을 합산하고 같은 call ID는 한 번만 센다. 기존 로그에 없던 토큰 내역을 소급해 만들어내지 않는다. 이 JSONL은 생성 위치에서 별도로 백업한다.

확인 순서:

1. `CommentBatchAnalysisOutput`과 `ResearchCommentBatchAnalysisOutput`의 요청·출력·reasoning을 비교한다.
2. 분야별 요청 수를 비교해 문화·스포츠·IT·과학 추가 효과를 분리한다.
3. Manager 탐색·편집과 기사/댓글 분석의 사용량을 비교한다.
4. 입력/schema 해시, `analysis_reuse` 이벤트로 같은 입력의 재호출과 재사용을 확인한다.
5. 캐시 읽기 비율과 쓰기 토큰을 비교한다. 쓰기 감소가 전체 청구 감소와 같은 비율이라고 단정하지 않는다.
6. 크레딧·rate limit·출력 상한·JSON/ID 실패의 시도 수를 확인한다.

기존 API 비용 반환값은 합계 $35.443881410, 이 중 출력 비용 약 $22.98로 약 65%다. 비용은 UTC 일별 버킷이고 토큰 조회는 KST 시간별 구간이어서 정확히 같은 경계가 아니다. 이 값으로 무료 토큰 적용 여부나 운영/cohort 비용을 역산하지 않는다. 무료 적용은 플랫폼의 해당 프로젝트 데이터 공유·모델 자격·일일 한도·실제 청구 내역으로 별도 확인해야 한다. 분석 모델과 reasoning 설정은 이번 수정에서 변경하지 않았다.

## 적용 순서

기존 운영 방식으로 다음 예약 실행을 멈추고, 실행 중인 Manager/Agent가 종료된 뒤 교체한다. `.env`, DB, `data`, `logs`, `backups`, 가상환경과 기존 DB 볼륨을 보존한다. 새 `.env.example`로 기존 `.env`를 덮어쓰지 않는다. 운영과 분리된 코호트 전용 압축본도 그대로 보존한다. [데이터 보존 절차](UPGRADE_DATA_PRESERVATION.md)

코드를 교체하고 같은 DB 대상으로 새 테이블만 추가한다. `upgrade-schema`는 기존 테이블/행을 지우거나 기존 컬럼을 바꾸지 않는다.

```powershell
python -m progcons.cli upgrade-schema
python -m progcons.cli runtime-info
```

기존 `.env`의 `MANAGER_CYCLE_HOURS=6`을 확인한다. 운영 로그의 환경 값은 기본 `operations`다. `API_USAGE_ENVIRONMENT=operations`를 명시해도 된다. **현재 별도 cohort 압축본에는 감사 로그 코드가 포함되어 있지 않으므로 환경변수만 추가해도 로그가 생기지 않는다.** cohort를 완전히 구분하려면 cohort에도 호환 로그 코드를 적용하거나 별도 API 키로 앞으로의 사용량을 구분해야 한다. 이 운영 ZIP을 cohort 코드 위에 덮어쓰지 않는다.

과거 게시 이력 조회 후 복구한다. 두 명령 모두 LLM 호출은 없다. `candidates`는 증명이 확인된 대상, `skipped`는 미복구 대상이다.

```powershell
python -m progcons.cli repair-publication-history --date 2026-10-05
python -m progcons.cli repair-publication-history --date 2026-10-05 --execute
python -m progcons.cli diagnose-page --date 2026-10-05 --slot evening
python -m progcons.cli diagnose-page --date 2026-10-05 --topic-id 8477
python -m progcons.cli diagnose-page --date 2026-10-05 --topic-id 8438
python -m progcons.cli diagnose-page --date 2026-10-05 --topic-id 8448
```

진단의 `database_state`는 Topic 존재·현재 게시 연결 수·보존 게시 이력·artifact 수·READY 작업 수를 표시한다. 복구 대상이 없거나 같은 오류가 남으면 이 출력으로 실제 DB 상태를 확인한다. 전면 재분석을 먼저 실행할 필요는 없다.

충전 상태와 다른 Manager가 실행 중이지 않음을 확인하고 실패 범위를 조회한 뒤, 한 릴리스부터 재시도한다. 두 번째 명령은 LLM 비용이 발생한다.

```powershell
python -m progcons.cli retry-credit-failures --from-release 232 --to-release 264
python -m progcons.cli retry-credit-failures --from-release 232 --to-release 264 --limit-releases 1 --execute
```

기본 선택은 적격 대상 중 한 릴리스다. 해당 릴리스 결과를 확인한 뒤 같은 명령으로 다음 실패 릴리스를 진행하거나 `--limit-releases 33`으로 범위를 넓힌다. 기존 READY를 모두 재분석하는 명령이나 새 `prepare-feed`로 복구하지 않는다.

API/UI와 스케줄러는 기존 방식으로 다시 시작한다. background 방식에서는 `background start api`, `background start ui`, `background start schedule`을 사용한다. 별도의 즉시 분석을 원하지 않으면 `--run-now`를 붙이지 않는다. 코드를 교체한 후 실행 중인 기존 API/UI도 재시작해야 새 조회 코드가 적용된다.

실제 분석이 진행된 뒤 집계를 저장한다. 종료일은 미포함이다. 아래 예시는 10월 6일 하루다.

```powershell
python -m progcons.cli usage-report --from-date 2026-10-06 --to-date 2026-10-07 | Out-File -Encoding utf8 operations_usage_1006.txt
```

DB/API/UI/네트워크 응답시간과 실제 비용 절감 폭은 운영 적용 후 측정한다. 이 작업에서는 운영 DB·유료 API를 실행하지 않았다.

## 검증

관련 회귀 테스트 187개 통과. 새 Topic에서 같은 입력 재사용·새 댓글만 판정·문맥 변화 시 재판정, 중복 정리 후 옛 상세 조회·미게시 차단, 과거 게시 증명 복구·모호한 artifact 미복구, 기존 행을 보존하는 테이블 추가, 캐시 만료 시 게시 분석 보존, 실패 응답의 실제 토큰 기록·중복 로그 제거·미보고 토큰 구분, 크레딧 오류 뒤 다른 로컬 클라이언트의 새 호출 중단을 확인했다. 구문·미정의 이름 검사도 통과했다. 테스트는 임시 SQLite와 가짜 API 응답을 사용했으며 실제 PostgreSQL·유료 API의 동작은 운영 적용 후 확인해야 한다.
