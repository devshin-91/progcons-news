# 0.16.65 — Luna 장애 시 Claude·Gemini 유료 백업

기존 순서에 마지막 비상 경로를 추가했다.

**OpenRouter 무료 → Groq 무료 → Gemini 무료 → Luna Batch → Claude Haiku 유료 → Gemini Flash-Lite 유료**

Luna가 정상 처리 중인 경우에는 백업을 호출하지 않는다. OpenAI 일반 실시간 API로
우회하지 않으며, Claude·Gemini 백업은 장애 복구용 **일반 유료 API**다.
이 두 백업까지 Batch로 묶는 기능은 이번 변경에 포함하지 않았다.

## 기본 모델

| 공급자 | 기본 API 모델 ID | 선택 이유 |
|---|---|---|
| Anthropic | `claude-haiku-5-5` | 현재 Haiku 저가 라인 |
| Google | `gemini-2.5-flash-lite` | 현재 제공되는 저비용 Flash-Lite 텍스트 모델 |

2026-10-18 공식 문서 기준이다. Haiku 5.5는 10만 입력 토큰 이하에서 100만 토큰당
입력 $0.10·출력 $0.50, 그보다 긴 입력은 입력 $0.50·출력 $2.50이다.
Gemini 2.5 Flash-Lite Standard는 텍스트 입력 $0.10·출력 $0.40이다.
실제 청구는 제공업체 요금과 계정 조건에 따른다. 위 가격은 코드의 예산 계산에 사용하지 않는다.
향후 모델이 폐기되면 Models API 확인이 실패하고 다음 백업으로 넘어간다.
자동으로 Sonnet/Opus/Pro 같은 상위 모델로 승격하지 않는다.

## 기존 설치 설정

0.16.63 또는 0.16.64 프로젝트에 새 전용 업데이트 스크립트를 사용한다.
스케줄러·API·UI를 먼저 종료하고 기존 가상환경의 Python으로 실행한다.
프로젝트·ZIP 경로는 자신의 환경에 맞춰 바꾼다.

```bash
python /path/to/unpacked/progcons-news-poc/scripts/apply_free_llm_update.py \
  --archive /path/to/progcons-news-poc-0.16.65-paid-backup.zip \
  --target /path/to/existing/progcons-news-poc

cd /path/to/existing/progcons-news-poc
python -m pip install -e '.[api,ui]'
```

`jsonschema` 의존성을 새로 사용하므로 설치를 생략하지 않는다.
기존 `.env`·DB·키·데이터는 보존하고, 변경 코드와 `.env`를 백업한다.
`--rollback <반환된 backup 경로>`로 되돌릴 수 있다. 진행 중인 Batch나 외부 결제 자체를
취소하는 기능은 아니므로 작업 상태 파일은 삭제하지 않는다.

`.env`에 다음 설정을 추가한다. 기존 값이 있으면 해당 줄을 수정한다.

```dotenv
LLM_ROUTING_MODE=free_first_batch
LLM_PAID_BACKUP_ENABLED=true
ANTHROPIC_API_KEY=실제_Anthropic_유료_API_키
GEMINI_PAID_API_KEY=실제_Google_유료_프로젝트_API_키
LLM_ANTHROPIC_BACKUP_MODEL=claude-haiku-5-5
LLM_GEMINI_PAID_BACKUP_MODEL=gemini-2.5-flash-lite
LLM_PAID_BACKUP_DAILY_REQUEST_LIMIT=100
LLM_PAID_BACKUP_MAX_OUTPUT_TOKENS=8000
```

무료 Gemini용 `GEMINI_API_KEY`는 결제가 연결되지 않은 프로젝트로 유지한다.
`GEMINI_PAID_API_KEY`는 별도의 결제가 연결된 프로젝트 키를 지정한다.
코드가 무료 키를 유료 키로 자동 재사용하지 않는다. 같은 프로젝트에 키만 두 개 만든 것은
별도 결제 경로가 아니다. 두 프로젝트를 분리해야 무료 경로의 의도치 않은 유료 사용을 피할 수 있다.

Anthropic 키만 넣으면 Claude 백업만, Gemini 유료 키만 넣으면 Gemini 백업만 준비된다.
둘 다 없거나 `LLM_PAID_BACKUP_ENABLED=false`이면 기존 Luna Batch까지만 동작한다.
일반 `LLM_ROUTING_MODE=openai` 모드는 기존 직접 OpenAI 호출이므로 이 비상 경로가 적용되지 않는다.

## 전환 조건

| 상황 | 동작 |
|---|---|
| 무료 공급자 사용 가능 | 기존 무료 순환 유지 |
| Luna 정상 `validating/in_progress/finalizing` | Batch 결과 대기 |
| Luna Files 업로드 서버 장애·네트워크 실패 | 추론 미시작이므로 유료 백업 가능 |
| Batch 생성의 명확한 인증·쿼터·모델 접근 오류 | 실패 요청을 유료 백업에 등록 |
| Batch 항목의 서버 오류·서비스 불가·쿼터 오류 | 해당 실패 항목만 백업 |
| 만료·취소 Batch | 완료 항목을 먼저 회수하고 미완료 항목만 백업 |
| 모델 입력·JSON 스키마 등 설정 오류 | 오류를 남기며 무조건 다른 유료 모델로 넘기지 않음 |
| 정책·안전 거절 | 다른 모델로 우회하지 않고 중단 |
| Batch 제출 후 응답 유실 | `submission_unknown`; 원격 제출 확인 전에는 백업 보류 |
| Claude의 명확한 HTTP 오류·유효하지 않은 결과 | Gemini 유료 백업 시도 |
| Claude·Gemini 유료 추론 후 읽기/쓰기 타임아웃 | `backup_unknown`; 중복 과금 방지를 위해 자동 재호출·다음 유료 모델 호출 보류 |
| 추론 전 연결 실패 | 다음 유료 공급자로 전환 가능 |

Luna 장애가 확인되면 기본 300초 동안 새 대기 요청은 Luna 재시도 없이 유료 백업으로 간다.
이미 제출된 Batch는 계속 회수한다. 이 쿨다운이 끝나면 새 요청은 Luna부터 다시 시도한다.
상태 조회 API 장애만으로 실행 중인 Batch를 다른 모델에 중복 제출하지 않는다.

유료 백업 요청과 시도 이력은 기존 `LLM_STATE_FILE`에 저장된다.
같은 요청의 각 유료 공급자는 자동으로 한 번만 호출하며, 재시작 후에도 시도 이력을 유지한다.
응답 저장 직전 프로세스가 죽은 경우에는 성공을 추정하거나 재결제하지 않고 보류한다.
결과를 저장한 경우에는 기존 게시/연구 대기 작업이 이를 읽고 이어서 진행한다.

## 비용·처리량 설정

| 설정 | 기본값 | 의미 |
|---|---:|---|
| `LLM_PAID_BACKUP_DAILY_REQUEST_LIMIT` | 100 | Claude와 Gemini 유료 **추론 시도 합계**의 일일 상한 |
| `LLM_PAID_BACKUP_MAX_OUTPUT_TOKENS` | 8000 | 한 번의 유료 백업 출력 상한; 원 요청 상한이 더 작으면 그 값을 사용 |
| `LLM_PAID_BACKUP_TIMEOUT_SECONDS` | 35 | 한 HTTP 요청의 대기 상한 |
| `LLM_PAID_BACKUP_TICK_SECONDS` | 90 | 한 tick의 유료 백업 처리 시간 예산 |
| `LLM_PAID_BACKUP_JOBS_PER_TICK` | 5 | 한 tick에서 다룰 최대 대기 작업 수 |
| `LLM_LUNA_OUTAGE_COOLDOWN_SECONDS` | 300 | 확인된 Luna 장애 뒤 새 요청의 Luna 재시도 간격 |

일일 상한은 UTC 00:00, 한국시간 오전 9시에 초기화된다. 요청당 달러 금액 상한은 아니다.
실패·결과 불명확 시도도 횟수에 포함하고, 모델 목록 조회는 추론 횟수에 포함하지 않는다.
한도가 소진되면 `backup_queued`로 남겨 다음 날 재개한다. 0으로 설정하면 백업 추론을 보류한다.
입력의 기존 72시간 보관 상한이 지나면 새 백업 호출을 하지 않는다.

`llm_paid_attempts`의 시도 이력을 임의 삭제하면 중복 과금 방지가 깨지므로 삭제하지 않는다.
다중 호스트로 같은 요청을 각각 실행하면 로컬 상태 파일이 분리되므로 한 호스트에서 운영한다.

## 확인

```bash
progcons llm-status
progcons llm-batch-tick
progcons schedule --run-now
```

`llm-batch-tick`은 비동기 Luna 회수와 유료 비상 추론을 모두 실행할 수 있다.
상태만 보려면 `llm-status`를 사용한다. `backup_unknown`은 성공·실패가 확정되지 않은
유료 시도이므로 제공업체 로그 확인 없이 자동 재개하지 않는다.

이전 0.16.64에서 이미 실패 처리되어 입력이 지워진 요청은 원문을 복원할 수 없어 자동 백업하지 않는다.
원 입력을 다시 확인한 뒤 새 분석 작업으로 등록해야 한다. 새 버전에서 발생한 확정 실패는
유료 백업 전까지 필요한 입력을 보존한다.

사용 로그에는 실제 모델, `provider=anthropic/gemini_paid`, `billing_mode=paid_backup`,
보고된 토큰과 실패 이유를 기록한다. Claude에서 단순 JSON 문법용으로 제거한 스키마 제약은
원래 JSON Schema로 로컬에서 재검증하고, 댓글 ID 누락·중복도 검사한다.
게시/연구 작업이 결과를 읽을 때는 기존 Pydantic 검증도 다시 통과해야 한다.

## 검증과 출처

모의 API로 Claude 우선 순서, Gemini 유료 키 분리, 장애 전환, 결과 검증,
진행 중 Batch 대기, 만료 Batch 부분 회수, 재시작 중복 방지, 불명확 응답 보류,
일일 상한·초기화, 정책 거절 중단과 업데이트/되돌리기를 검증한다.
실제 키로 모델 추론·품질·과금·계정 권한을 검증한 것은 아니다.

- https://platform.claude.com/docs/en/models/haiku-5-5/overview
- https://platform.claude.com/docs/en/about-claude/pricing
- https://platform.claude.com/docs/en/build-with-claude/structured-outputs
- https://platform.claude.com/docs/en/api/errors
- https://ai.google.dev/gemini-api/docs/pricing
- https://ai.google.dev/gemini-api/docs/models/gemini-2.5-flash-lite
