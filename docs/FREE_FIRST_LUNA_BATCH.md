> 0.16.65부터 Luna 불가 시 선택적인 [Claude·Gemini 유료 백업](PAID_LLM_BACKUP.md)이 추가되었다.

# 0.16.64 — 무료 LLM 순환과 Luna Batch

0.16.63 성능 통합판을 기준으로 분석 클라이언트에 연결한 기능이다.
프론트엔드·기사/댓글 수집·기존 PostgreSQL 데이터 구조는 그대로 사용한다.
이 버전부터 기본 라우팅 모드는 `free_first_batch`다. 기존 `.env`를 덮어쓰지 않는다.

## 실행 순서

1. OpenRouter의 현재 무료 텍스트 모델들을 순환한다.
2. 사용할 수 없으면 Groq Free 플랜 모델들을 순환한다.
3. 사용할 수 없으면 Gemini 무료 티어 모델들을 순환한다.
4. 모두 실패·한도 소진·혼잡·허용 시간 초과이면 `gpt-6-luna` **Batch API**에 대기 등록한다.
5. 스케줄러가 기본 60초마다 여러 대기 요청을 JSONL 한 파일로 제출하고, 결과를 회수한다.
6. 결과가 도착한 게시 분석 작업은 기존 체크포인트를 활용해 다시 진행한다.

각 공급자 내 시작 모델은 요청마다 바뀐다. 한 모델의 404/유효하지 않은 JSON 등은
다른 모델로 넘어가고, OpenRouter 공통 429와 공급자 인증 오류는 해당 공급자 전체를 쉰다.
회전 위치와 쿨다운은 프로세스와 재시작 사이에서 공유한다. 모델별 한도 외에 적용되는
계정/프로젝트 공통 한도를 늘려주지는 않는다.

단일 호출에는 기존 `OPENAI_REQUEST_WAIT_SECONDS`와 회차 마감 시간이 적용된다.
각 공급자에 시간을 배분하므로 앞 공급자의 모델 수가 많아도 뒤 공급자를 시도할 시간을 남긴다.
공급자별 최대 후보 수는 `LLM_FREE_MAX_ATTEMPTS=100`이며, 남은 시간이 짧으면
무료 한도가 남아 있어도 Batch로 넘어갈 수 있다. 대기 한도를 늘리면 무료 우선 시도를
더 오래 할 수 있지만 회차 마감보다 오래 붙잡지는 않는다.

## 기존 설치에 적용

프로젝트 코드를 교체한 뒤 가상환경에서 `pip install -e '.[api,ui,dev]'`를 실행한다.
0.16.65 유료 백업 결과 검증을 위해 `jsonschema` 의존성이 추가되었다. 가상환경에서 의존성을 설치해야 한다. DB 덤프 복원이나 기존 DB 삭제는 필요 없다.

실행 중인 스케줄러·API·UI를 종료한 뒤 ZIP을 별도 임시 디렉터리에 풀고, **기존 가상환경의
Python**으로 새 전용 업데이트 스크립트를 실행할 수 있다. 기존 버전이 0.16.63 또는 0.16.64일 때 사용한다.
아래 경로는 자신의 실제 경로로 바꾼다. 과거 `apply_read_init_update.py`는 새 ZIP에 사용하지 않는다.

```bash
python /path/to/unpacked/progcons-news-poc/scripts/apply_free_llm_update.py \
  --archive /path/to/progcons-news-poc-0.16.65-paid-backup.zip \
  --target /path/to/existing/progcons-news-poc
```

수정 대상 코드와 `.env`를 먼저 백업하며, `.env`는 라우팅 모드만 변경하고 DB 주소·키·기존
무료 계정 확인 설정을 보존한다. 반환된 backup 경로로 `--rollback`을 실행할 수 있다.
업데이트 후 수동 편집한 파일이 있으면 덮어쓰지 않고 rollback을 거절한다.

스케줄러·API·수동 CLI가 같은 `LLM_STATE_FILE`을 읽도록 하고 프로세스를 재시작한다.

기존 `.env`에 다음 설정을 추가하거나 같은 키의 기존 값을 수정한다.

```dotenv
LLM_ROUTING_MODE=free_first_batch
OPENROUTER_API_KEY=실제_OpenRouter_키
GROQ_API_KEY=실제_Groq_키
GEMINI_API_KEY=실제_Gemini_키
OPENAI_API_KEY=기존_OpenAI_키
GROQ_FREE_PLAN_CONFIRMED=true
GEMINI_UNBILLED_PROJECT_CONFIRMED=true
LLM_STATE_FILE=data/llm_router.sqlite3
```

`GROQ_FREE_PLAN_CONFIRMED=true`는 Groq 계정이 **Free 플랜**임을 확인한 뒤 설정한다.
Developer 등 유료 플랜으로 전환할 때는 먼저 false로 바꾸거나 이 경로의 키를 제거한다.
`GEMINI_UNBILLED_PROJECT_CONFIRMED=true`는 해당 키의 프로젝트에 **결제가 연결되지
않았음**을 확인한 뒤 설정한다. 유료 프로젝트의 무료 잔여량만 믿고 활성화하지 않는다.
기본 예제 값은 false이고, 확인하지 않은 두 공급자는 건너뛴다.
공급자 키가 없는 경우도 건너뛰므로 OpenAI 키만 있으면 모든 분석이 Batch 대기로 간다.
이 플래그는 계정 상태를 자동 조회하는 기능이 아닌 운영자의 확인 기록이다.

## 무료 해제·가격 변경 처리

| 공급자 | 실제 호출 전 사용하는 검증 |
|---|---|
| OpenRouter | Models API의 `:free` 항목 중 모든 가격 차원이 0인 텍스트 모델만 선택. 요청에도 입출력 최대 가격 0을 지정 |
| Groq | 공식 Free Plan Limits 표에 있는 모델과 실제 Models API의 활성 목록 교집합. 음성·가드 모델 제외. 무료 계정 확인 필수 |
| Gemini | 공식 Standard 가격표에서 입력·출력 모두 Free of charge인 모델과 generateContent 활성 모델의 교집합. 음성·영상 등 전용 모델 제외. 결제 미연결 프로젝트 필수 |

가격·목록은 기본 최대 5분 캐시한다. 만료 후 조회 실패, 파싱 불가, 가격 누락,
무료 해제 또는 모델 삭제는 제외한다. 만료된 목록으로 호출하지 않는다.
변경 탐지 지연을 줄이려면 `LLM_CATALOG_TTL_SECONDS=0`으로 매번 조회할 수 있다.
공식 문서 구조가 바뀌면 해당 공급자가 전부 제외될 수 있으며, 이때는 파서를 수정해야 한다.

**API 목록만으로 계정 무료 여부를 증명할 수 있는 것은 아니다.** Groq와 Gemini에는
무료 플랜 여부를 조회·강제하는 공통 Models API가 없어서 위 계정 설정 조건이 필요하다.
가격표 확인과 실제 호출 사이에 발생하는 정책 변경을 원자적으로 보장하지도 않는다.
OpenRouter의 입출력 가격 제한은 추가 보호이며, 유료 플러그인·도구는 요청하지 않는다.

선택적으로 검증된 모델만 쓰려면 `.env`에 JSON 배열을 지정한다. 이 목록을 지정해도
실시간 무료 검증을 통과해야 한다. ID를 적었다고 유료 모델이 허용되지는 않는다.

```dotenv
LLM_OPENROUTER_MODELS=[]
LLM_GROQ_MODELS=["openai/gpt-oss-120b","qwen/qwen3.8-27b","openai/gpt-oss-20b"]
LLM_GEMINI_MODELS=["gemini-3.8-flash","gemini-3.6-flash","gemini-2.5-flash"]
```

위 예시는 2026-10-18 공식 문서 확인 기준이다. 무료 목록이 바뀌면 자동 제외된다.
모델별 한국어 품질 동등성은 아직 실데이터로 검증하지 않았다.

## Batch 동작과 복구

- 일반 Responses API로 유료 우회하지 않는다. Manager 등 다른 논리 모델이 지정돼도
  OpenAI 유료 경로는 Luna Batch와 `reasoning.effort=none`으로 고정한다. Luna 불가 시 별도 키가 설정된 Claude·Gemini 유료 백업을 사용할 수 있다.
- 유료 내장 웹 검색은 비활성화하고 기존 수집 설정의 검색어를 사용한다.
- 유료 요청은 `/v1/responses` JSONL을 Files API에 올리고 `/v1/batches`로 제출한다.
  `service_tier`를 Batch로 적어 일반 요청을 보내는 방식이 아니다.
- OpenAI Batch의 완료 창은 24시간이다. 기존 2~6시간 뉴스 게시 일정을 보장하지 못한다.
  기사 분석 → 종합 → 검증처럼 선행 결과가 필요한 단계는 여러 Batch 완료를 기다릴 수 있다.
  독립적인 댓글 조각은 가능한 범위에서 함께 대기 등록한다.
- 게시 작업은 `waiting_batch`로 저장하며 실패나 게시 완료로 처리하지 않는다.
  완료 결과와 기존 캐시를 확인해 재개한다. 이미 게시한 READY 작업은 다시 처리하지 않는다.
- 연구 작업은 queued 상태에 Batch 키를 남긴다. 스케줄러가 완료를 확인해 재개하고,
  일반 연구 주기에서도 미완료 결과는 계속 대기한다.
- 수동 `analyze-topic` 등의 단발 명령에서 BatchPending이 나면 tick 이후 같은 명령을
  다시 실행하면 저장된 결과를 사용한다.
- 상단 통합 브리핑·Manager 편집 등의 부가 작업은 기존 설명/점수 기반 표시를 유지한다.
  해당 편집의 Batch 결과가 완료되면 `rewrite-briefings` 또는 동일 편집 작업을 다시 실행해
  반영한다. 게시 작업 자동 재개가 Manager의 과거 회차 스냅샷까지 재편집하지는 않는다.
- 입력 기사·댓글이 바뀌면 기존 게시 작업의 입력 해시 검사를 유지한다. 과거 Batch 결과로
  다른 입력의 게시물을 만들지 않는다. 이 경우 기존 `inspect-feed`/`retry-feed --refresh-inputs`
  절차를 사용한다.
- 제출 직후 네트워크가 끊기면 원격 Batch metadata의 제출 그룹 ID로 조회해 복구한다.
  수락 여부를 알 수 없으면 `submission_unknown`으로 멈추며 자동 재제출하지 않는다.
  원격 목록에도 없으면 OpenAI 대시보드와 그룹 ID를 확인해 수동 복구해야 한다.
- 명확히 거절된 Batch 생성, 항목 오류, 만료·취소는 별도 실패로 남긴다.
  만료·취소 Batch라도 이미 완료된 항목은 회수하며, 나머지를 일반 API로 보내지 않는다.

```bash
# 상태만 조회; LLM 추론 과금 없음
progcons llm-status

# 현재 검증 가능한 무료 모델 조회; LLM 추론 과금 없음
progcons llm-status --refresh-catalogs

# 제출·회수·완료 게시/연구 작업 재개를 한 번 실행
progcons llm-batch-tick

# 기존 스케줄러에 Batch 제출·회수·재개 주기가 자동 추가됨
progcons schedule --run-now
```

한 번의 tick은 완료까지 기다리지 않는다. 이후 tick 또는 실행 중인 스케줄러가 회수한다.
추론 없이 큐 상태만 보려면 `llm-status`를 사용한다. `llm-batch-tick`은 대기 중인
Luna 요청을 제출하므로 유료 Batch 추론이 발생할 수 있다.

## 상태·로그·보관

`data/llm_router.sqlite3`에는 요청 해시, 무료 응답 캐시, Batch 입력·결과와 제출 ID가 들어간다.
동일 호스트의 모든 프로세스가 이 경로를 공유해야 중복 제출을 막을 수 있다.
여러 호스트에서 같은 경로 이름만 쓰면 서로 다른 큐가 되므로 한 호스트에서 운영한다.
진행 중 이 파일이나 worker lock 파일을 삭제·교체하지 않는다. 백업에 함께 포함한다.
현재 구현은 로컬 디스크용이며 SQLite 파일을 NFS 등으로 공유하지 않는다.

제출 전 원문 입력은 기본 최대 72시간으로 제한한다. 만료되면 전송하지 않고 입력을 지운다.
완료/실패 결과는 기본 7일 보관하며, 제출 대기·불명확 제출 메타데이터는 복구를 위해 보존한다.
Batch API에 업로드한 원격 파일은 이 로컬 정리와 별개다. 필요하면 OpenAI 측 Files 보관
정책에 따라 관리한다.

일반 API 사용 로그에 `provider`, `billing_mode`(`free`/`batch`), 실제 모델 ID,
Batch ID와 보고된 토큰을 기록한다. 키·원문·제공업체 오류 본문은 런타임 로그에 남기지 않는다.
무료 모델 검증은 Pydantic 스키마, 완료 상태, 댓글 ID 누락·중복 검사를 통과해야 한다.
정책/안전 거절은 다른 모델로 우회하지 않는다.

## 검증 범위

합성 응답으로 공급자 순서, 무료 해제, 가격 누락, 만료 목록 조회 실패, 인증 오류,
공통 429, 모델 404, JSON 오류, 재시작 캐시, Batch 제출·회수·부분 완료·만료,
불명확 제출 복구, 게시 작업 대기·자동 재개를 검증했다.
실제 공식 문서 HTML에서 무료 목록 추출도 확인했다.
계정 키가 제공되지 않아 실계정 추론·계정 한도·실제 과금·한국어 분석 품질은 검증하지 않았다.

공식 참고:
- https://openrouter.ai/docs/api-reference/limits
- https://openrouter.ai/docs/guides/routing/provider-selection
- https://console.groq.com/docs/rate-limits
- https://console.groq.com/docs/billing-faqs
- https://ai.google.dev/gemini-api/docs/pricing
- https://ai.google.dev/gemini-api/docs/rate-limits
- https://developers.openai.com/api/docs/guides/batch
