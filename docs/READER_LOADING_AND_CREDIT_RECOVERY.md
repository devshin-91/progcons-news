# 6시간 운영 · 페이지 조회 개선 · 크레딧 실패 복구

이 문서는 0.16.46 당시의 변경 기록이다. 0.16.47 적용에는 추가 테이블과 게시 이력 복구·토큰 로그가 포함되므로 [최신 안내](USAGE_AND_HISTORY_FIXES.md)를 우선한다.

2026-10-06, 운영본 0.16.46. 코호트 전용 압축본에는 이 변경을 적용하지 않는다.

## 첨부 결과에서 확인한 사실

CSV의 release_id 232–264는 33개 모두 building이며 크레딧 오류로 failed인 작업은 합계 169개다. created_at은 UTC다. 한국시간으로 2026-10-06 03:30:24–16:01:27에 생성됐다. 따라서 이 CSV로 10월 5일 저녁의 게시물 상세 오류를 설명할 수 없다. 스크린샷은 목록·Manager 브리핑은 표시되지만 상세 접근은 실패함을 보여준다. 실제 운영 DB·API 오류 로그에는 접근하지 못했으므로 과거 게시물의 정확한 예외 원인은 별도 진단 결과가 필요하다.

## 적용한 변경

- 기본 Manager 간격 6시간. MANAGER_CYCLE_HOURS는 2·3·6을 지원하고 .env.example과 운영 설정 스크립트의 기본값도 6이다. 기존 .env에 3이 있으면 직접 6으로 바꿔야 한다.
- 상세 화면에서 하루 전체 /home 선조회 제거. 상세 제목·자료와 관점 분석을 /topics/{topic_id}/page 한 번으로 읽는다. 로컬 DB 모드도 한 session에서 같은 분석 artifact를 사용한다. 기존 개별 API는 계속 지원한다.
- 저장된 브리핑을 날짜 피드에서 일괄 조회한다. 카테고리 누적 개수는 DB에서 집계해 전체 행의 전송을 줄인다.
- 과거 날짜의 Redis 캐시는 분 단위로 폐기하지 않고 최대 1시간 재사용한다. 게시·복구 후 generation 변경으로 무효화한다. 현재 날짜 갱신은 기본 60초를 유지한다. Redis를 사용하지 않는 환경도 DB 조회가 가능하다.
- URL 날짜와 화면 상태를 동기화하고 날짜 위젯 callback에서 URL을 갱신한다. 날짜 선택이 오늘로 되돌아가는 경로를 방지한다.
- API 모드는 HTTP 연결을 재사용한다. 조회 시 LLM 호출은 없다.
- 크레딧 부족으로 한 작업이 실패하면 해당 릴리스의 다음 작업을 계속 시작하지 않는다. 남은 queued와 기존 READY는 보존한다. 다른 Agent의 요청까지 전역으로 중단하는 기능은 아니다.
- 크레딧 실패 릴리스 조회·제한된 순차 복구와 읽기 진단 CLI를 추가한다.

DB 스키마, 보관 기간, 댓글 하한, 분석 모델, 기존 .env·데이터·로그는 변경하지 않는다. 실제 PostgreSQL/네트워크의 응답시간 개선 폭은 운영 환경에서 측정해야 한다.

## 기존 운영 폴더에 적용

1. 기존 폴더에서 background stop schedule로 스케줄러를 중지한다. 독립 manager 프로세스를 별도로 시작한 경우 그 프로세스도 정상 종료한다. API/UI는 background stop api, background stop ui로 중지한다.
2. 새 압축본의 코드·문서를 기존 프로젝트에 덮어쓴다. 기존 .env, data, backups, logs, venv와 DB 볼륨을 보존한다. 새 .env.example을 기존 .env에 복사하지 않는다. DB 초기화나 볼륨 삭제는 필요 없다.
3. 기존 .env에서 MANAGER_CYCLE_HOURS=6 한 항목만 갱신한다. OS 환경변수에 같은 이름이 있으면 그 값이 우선한다. 다른 운영 값을 일괄 바꾸는 configure 스크립트를 실행할 필요는 없다.
4. API와 UI를 사용하는 기존 방식으로 다시 시작한다. 아래는 background 방식이다.

```bash
python -m progcons.cli background start api
python -m progcons.cli background start ui
```

Docker 방식이면 기존 compose.yaml과 기존 볼륨으로 API/UI 이미지를 다시 빌드·시작한다. 이 명령 안내 때문에 운영 방식을 바꿀 필요는 없다.

5. 진단·선택한 실패 복구를 마친 뒤 스케줄러를 시작한다.

```bash
python -m progcons.cli background start schedule
```

--run-now는 별도의 즉시 분석을 실행할 수 있으므로, 실패 복구만 원하는 상황에서는 붙이지 않는다.

## 10월 5일 저녁 상세 조회 진단

```bash
python -m progcons.cli diagnose-page --date 2026-10-05 --slot evening
```

home과 최대 5개의 주요 게시물 상세 조회 결과, duration_ms, 오류 유형을 출력한다. DB 비밀번호·SQL 문장·기사/댓글 원문은 출력하지 않는다. LLM 호출·재분석·DB 초기화는 없다. home이 실패하면 해당 화면 URL의 topic ID를 지정해 상세도 따로 검사할 수 있다.

```bash
python -m progcons.cli diagnose-page --date 2026-10-05 --topic-id 1234
```

1234는 예시다. ValidationError의 field/type은 저장된 분석 형식 문제, ValueError는 게시된 Topic·스냅샷의 존재 여부, SQLAlchemy 오류의 sqlstate는 DB 조회 문제를 좁히는 자료다. 로컬 조회 성공·실제 UI 실패인 경우 UI 연결 모드와 API/UI 로그를 함께 확인한다. 이 CLI는 웹 브라우저·API 네트워크·그림 렌더링 시간까지 측정하지 않는다.

## 크레딧 실패 복구

기본은 조회만 한다. 실행은 --execute를 명시해야 한다.

```bash
python -m progcons.cli retry-credit-failures --from-release 232 --to-release 264
```

전체 대상과 credit_failed_jobs, 다른 실패 수, 작업 상태를 출력한다. selected_release_ids는 --limit-releases(기본 1) 범위다. 이 기본 명령은 LLM을 호출하지 않는다.

한 릴리스부터 실행:

```bash
python -m progcons.cli retry-credit-failures --from-release 232 --to-release 264 --limit-releases 1 --execute
```

33개 범위 전체의 복구가 필요한 경우:

```bash
python -m progcons.cli retry-credit-failures --from-release 232 --to-release 264 --limit-releases 33 --execute
```

순서대로 실행하고 오류 발생 시 다음 릴리스로 넘어가지 않는다. 실패 재시도 외에도 해당 릴리스의 기존 queued 작업을 처리한다. LLM 호출·토큰 비용이 발생한다. 기존 READY 결과는 재사용한다. running이나 크레딧 외 실패가 함께 있는 릴리스는 자동 선택에서 제외해 따로 검사한다. PostgreSQL에서는 실행 중인 Manager와 같은 잠금을 사용해 동시 실행을 막는다.

입력·모델·프롬프트가 바뀐 실패 작업은 자동으로 갱신하지 않는다. 변경 오류가 나오면:

```bash
python -m progcons.cli inspect-feed 232 --brief --check-inputs
```

현재 입력으로 새로 분석할 의도일 때만 기존 retry-feed 232 --refresh-inputs를 사용한다. 현재 운영본은 building뿐 아니라 실패가 남은 ready 릴리스도 복구할 수 있다. 이전 대화에서 building만 가능하다고 한 설명은 구버전 코드 기준이었으며 이 운영본에는 적용되지 않는다.

복구한 Agent 게시물이 주요 이슈에 즉시 자동 편집되는 것은 아니다. 분야 피드 게시와 Manager 주요 이슈 스냅샷은 별도다. 새 분석은 실제 복구 완료 시각에 게시되며 실패한 과거 슬롯으로 임의 소급하지 않는다.

## 6시간 주기의 의미

기본 시작 시각은 KST 00·06·12·18시다. 3시간 주기의 8회에서 4회로 줄어든다. 실제 비용은 신규 family 수·댓글 수·모델·재사용 결과에 따라 달라지므로 정확히 50% 감소한다고 보장하지 않는다. 카테고리별 상한 8, 원문 72시간, 시간 예산 165분 등 기존 운영 정책은 그대로다. 원문 수집 범위는 주기 길이를 반영한다.

분야별 READY는 완료 즉시 게시한다. 기존 Manager 경계 공개 정책을 유지하므로 00–06시 회차의 주요 이슈는 06시 경계 이후, 06–12시는 12시 이후, 12–18시는 18시 이후, 18–00시는 다음 날 00시 이후 공개한다. 경계보다 늦으면 실제 완료 이후 공개한다. 더 오래 분석할 필요가 있다는 뜻으로 시간 예산을 자동 확장하지 않는다.

## OpenAI 공유 트래픽 무료 토큰 확인

공식 안내 확인: 2026-10-06.

설정: https://platform.openai.com/settings/organization/data-controls/sharing
공식 안내: https://help.openai.com/en/articles/10306912-sharing-feedback-evaluation-and-fine-tuning-data-and-api-inputs-and-outputs-with-openai

Share inputs and outputs with OpenAI 항목에서 eligible/enrolled 안내가 있는지 확인한다. 대상 계정이면서 실제 API 키 프로젝트의 입력·출력 공유가 활성화돼야 해당 모델의 트래픽에 자동 적용된다. 피드백 공유만 켜는 것과는 다르다. 계정 설정에는 접근하지 않았으므로 이 계정의 실제 적용 여부는 확인하지 못했다.

현재 공식 페이지의 모델 목록에서 gpt-6-luna와 gpt-6-sol은 일 1M 그룹(usage tier 1–2는 250K)에 있다. gpt-5-mini-2025-08-07은 일 10M 그룹(usage tier 1–2는 2.5M)에 있다. 한도는 모델 그룹별 합산이며 입력·출력 토큰을 모두 포함한다. 계정에 표시되는 대상 모델·한도를 최종 확인한다.

Usage 대시보드를 service tier로 묶어 data sharing incentive tier의 input/output tokens가 나타나는지 확인한다. 한도는 UTC 00시, KST 09시에 갱신된다. 한도를 넘게 만드는 요청은 그 요청 전체가 유료이며 도구 사용 등은 이 혜택에 포함되지 않는다. 무료 토큰을 사용해도 양수 잔액이 필요하므로 자동 충전 장애를 대체하는 기능은 아니다. 공유하는 기사·댓글을 학습용으로 제공할 권한 및 개인정보 처리 조건도 확인해야 한다. 프로그램 설정은 이번 업데이트에서 바꾸지 않았다.

## 검증과 한계

날짜 선택·전체 홈 조회와 독립적인 상세·브리핑 일괄 조회·캐시 무효화·크레딧 중단·복구 미리보기·6시간 설정과 API 시작·진단 출력 보호 회귀 테스트를 통과했다. 추가 Manager/Agent·지속 이슈 회귀 테스트 37개와 코드 F/E9 정적 검사도 통과했다. 실제 사용자의 PostgreSQL·API·UI·과거 게시물 내용에는 연결하지 않았다. 정확한 과거 상세 오류 원인과 운영 응답시간은 diagnose-page 출력 및 실제 API/UI 로그로 이어서 확인해야 한다. 이 업데이트만으로 손상된 DB 분석 레코드를 자동 복구하거나 재분석하지 않는다.
