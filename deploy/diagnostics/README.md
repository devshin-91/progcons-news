# ProgCons Batch 검증

최신 v16은 기존 수정을 포함하며 무료 우선 모드에서 분석 슬롯 배정 전 전 분야의 대상 작업을
저장하고, 각 Agent를 기존 복구 시간 설정(기본 120초)으로 제한해 후속 처리를 넘긴다.
큐 대기를 거짓 예산 종료 오류로 기록하지 않으며, 슬롯 대기 중 시간 초과된 분야의
저장 후보를 동일한 게시 기준으로 등록하는 복구 도구를 updater에 통합했다.
모델 거절은 자동 재시도하지 않으며 공급자의 거절 신호·종료 코드를 보강한다.
대시보드 상단에서 서비스 상태·다음 시작·공개 시각을 확인하고,
`watch_cloud_schedule.py`로 지정 회차의 실제 실행과 게시를 계속 감시한다.
`watch_cloud_recovery.py`는 기존 작업 복구 전용이며 다음 회차를 감시하지 않는다.
`docs/ORACLE_OPERATIONS.md`의 v16 절과 `docs/RECOVERY_WATCH.md`를 따른다. 적용 실행점 하나가 사전 진단부터 재시작까지
연결하고 `report.json`에 설치 전 실패 증거를 포함한다. 관리자 비밀번호는 재설정하지 않는다.

Python 3.11 이상과 **대상 checkout의 기존 venv**를 사용한다. v7은 진단 도구와 함께
공급자 라우팅 수정도 포함한다. 기존 Oracle Batch 패치를 적용한 checkout에 설치한다.
자격 증명은 대상의 `.env.worker`(권한 600)에서 읽는다.

## 파일과 실행점

| 파일 | 역할 |
|---|---|
| `batch_check.py` | 실행 인자, 검증 순서, 종료 코드 |
| `batchcheck/common.py` | 환경 로딩, 공식 OpenAI 연결, 개인 로그, 오류 기록 |
| `batchcheck/audit.py` | 기존 상태 읽기, 원격 상태/결과/스키마 검증 |
| `batchcheck/harvest.py` | 완료된 기존 결과만 검증·회수, 운영 SQLite 백업 |
| `batchcheck/resume.py` | 토픽 하나의 분석 캐시 재개, 기사 응답 재사용과 무료 경로 검증 |
| `batchcheck/inputs.py` | 실제 선택 입력·댓글 기준·입력 지문 조회, 검증 후보 찾기 |
| `batchcheck/watch.py` | 대상 토픽의 기존 Batch 감시 → 검증·회수 → 토픽 분석 캐시 한 번 재개 |
| `batchcheck/providers.py` | 실패 모델·대조 모델의 현재 무료 호출과 한도 진단 |
| `batchcheck/provider_evidence.py` | 응답 헤더/구조화 오류에서 한도 종류·재시도 근거 추출 |
| `batchcheck/repair.py` | 새 호출 증거를 바탕으로 라우팅 상태 선택적 복구·되돌리기 |
| `batchcheck/smoke.py` | 격리된 1건 시험 Batch, 회수, 저장, 캐시 재사용 검증 |

다른 파이프라인은 각 모듈을 import하거나 실행점의 종료 코드와 `report.json`을 사용한다.
배포본은 저장소의 `deploy/diagnostics/`와 `tests/`에 새 파일을 추가하므로 Git으로 함께 관리할 수 있다.

## 1. 압축 풀기

**v7은 8절의 파일 백업을 포함한 설치 절차를 사용한다.** 아래 직접 덮어쓰기는 v1~v6 진단 파일의 경로 설명이다.

ZIP을 `/home/ubuntu/progcons-batch-check.zip`으로 복사한 뒤:

```bash
python3 -m zipfile -e /home/ubuntu/progcons-batch-check.zip /home/ubuntu/progcons-news-cloud
```

ZIP 내부에는 `deploy/diagnostics/`와 새 테스트 파일이 있다. 기본 대상 checkout은
`/home/ubuntu/progcons-news-cloud`다. 다른 checkout이면 그곳에 압축을 풀고 실행 명령 끝에
`--root /absolute/path`를 붙이고 그 checkout의 venv를 사용한다.

## 2. 기존 Batch 읽기 전용 검증

```bash
/home/ubuntu/progcons-news-cloud/venv/bin/python /home/ubuntu/progcons-news-cloud/deploy/diagnostics/batch_check.py audit
```

- OpenAI 키로 `gpt-6-luna` 모델 메타데이터를 읽을 수 있는지 확인한다.
- 운영 SQLite를 `mode=ro`, `query_only=ON`으로 읽는다. PostgreSQL에는 연결하지 않는다.
- 최근 최대 20개 그룹의 원격 상태/건수/생성시각/만료시각을 조회한다.
- 종료된 Batch의 결과를 읽고 `custom_id`, 요청 수, HTTP/응답 완료 상태,
  모델 식별자와 현재 앱 Pydantic 스키마를 검증한다.
- 파일은 기본 최대 25MB씩 검사한다. 큰 파일이나 미등록 스키마는 성공으로 간주하지 않는다.
- 운영 DB에 결과를 회수하거나 분석을 재개하지 않는다. 제출·취소·유료 백업을 호출하지 않는다.
- 원격 결과가 정상인데 로컬 요청이 `submitted`라면 `needs_app_harvest` 건수로 구분한다.
  워커를 의도적으로 중지한 상태에서는 이 차이가 발생할 수 있다.

`PASS`는 선택한 기존 Batch의 결과/스키마 검증 성공이다. 댓글 ID 대조 등
도메인 검증 전체나 게시 완료를 뜻하지 않는다. 오래된 로컬 요청이 정리됐거나
원격 결과 파일이 만료된 경우에는 현재 자료만으로 검증할 수 없다는 실패가 나온다.

## 3. 완료된 기존 결과만 회수

`audit`에서 정상 완료됐지만 `needs_app_harvest`가 남은 경우:

```bash
/home/ubuntu/progcons-news-cloud/venv/bin/python /home/ubuntu/progcons-news-cloud/deploy/diagnostics/batch_check.py harvest-only
```

- 실제 앱 Batch 워커와 같은 파일 잠금을 사용한다. 워커가 실행 중이면 작업하지 않는다.
- 변경 전 상태를 해당 실행 로그 디렉터리의 `router-before.sqlite3`에 권한 600으로 백업한다.
- 원격 `completed` 그룹의 요청 ID·건수·응답·스키마를 먼저 검사한다.
- 검증된 응답만 앱의 `_harvest`로 운영 SQLite에 저장하고, 그룹 상태와 사용량 기록을 반영한다.
- 해당 앱 코드에 제공하는 클라이언트에는 파일 읽기 기능만 있다.
  `pump`/`tick`, 업로드, Batch 제출, 유료 비상 백업, 분석 재개는 호출하지 않는다.
- 이미 로컬 회수가 완료된 그룹은 건너뛰고, 진행 중인 원격 그룹은 `WAIT`로 남긴다.
- 끝난 그룹 중 원격 실패나 검증 오류가 있으면 변경하지 않고 `FAIL` 원인을 기록한다.
- 타이머나 서비스를 재시작하지 않으며 PostgreSQL 게시/분석 작업은 진행하지 않는다.

일부 결과를 회수했어도 다른 원격 그룹이 진행 중이면 전체 종료 코드는 3(`WAIT`)이다.
실제 회수 건수는 `harvested_requests`, 전후 상태는 `before_request_statuses`와
`after_request_statuses`에 기록한다. 같은 명령을 다시 실행해도 완료된 로컬 그룹은 재회수하지 않는다.

회수 도중 오류가 나면 이미 저장된 개별 결과가 남을 수 있다. 원인을 확인하고 같은 명령을
다시 실행하면 아직 제출 상태인 결과만 회수한다. 백업을 자동으로 되돌리거나 요청을 재제출하지 않는다.

## 4. 본문·댓글 검증 대상 찾기

```bash
/home/ubuntu/progcons-news-cloud/venv/bin/python /home/ubuntu/progcons-news-cloud/deploy/diagnostics/batch_check.py inputs --limit 100
```

- 최근 작업 최대 100건에서 토픽별 최신 작업을 조회한다. 조회 범위는 `scanned_jobs`에 남긴다.
- 실제 `OpinionAnalysisWorkflow._load`의 우선순위·개수 제한으로 선택한 기사와 댓글을 검사한다.
- DB가 강제하는 읽기 전용 트랜잭션으로 조회하며, 수집·추론·결과 회수·작업 변경은 수행하지 않는다.
  OpenAI 메타데이터를 포함한 공급자 API를 호출하지 않고 OpenAI 키도 요구하지 않는다.
- 전체 DB의 본문/댓글 보유 건수와 각 토픽의 선택된 본문/댓글 수, 분야별 댓글 기준 충족 여부,
  작업 입력 지문 변경 여부, 기존 완성 캐시 여부를 기록한다. 본문·댓글 원문은 로그에 남기지 않는다.
- 본문이 전부 있고 선택 댓글 원문이 전부 있으며 댓글 기준을 충족하고, 입력이 그대로인
  미완성 토픽이 있으면 `recommended_topic_id`를 반환한다. 없으면 `WAIT`와 토픽별 `blockers`를 남긴다.
- `PASS`는 입력 후보 발견이다. SQLite의 LLM 단계 건수는 컨텍스트 집계이며 **현재 프롬프트와의
  정확한 요청 키 일치는 아직 검사하지 않는다**. 후보의 `resume-one`이 이를 확인하며, 빠진 기사
  응답을 새로 추론하지 않고 `WAIT`로 중단한다. 게시 요건에 따라 댓글 분석이 생략될 수도 있다.
- 후보가 없으면 수집 경로/보관 상태를 먼저 점검한다. 이 명령은 원문 재수집이나 입력 갱신을
  자동 수행하지 않으며 기존 Batch와 지문을 보존한다.

## 5. 토픽 하나의 분석 캐시 재개

기사 단계의 모든 응답이 회수된 토픽을 선택한다. 예:

```bash
/home/ubuntu/progcons-news-cloud/venv/bin/python /home/ubuntu/progcons-news-cloud/deploy/diagnostics/batch_check.py resume-one --topic 37
```

- Batch 타이머/서비스가 중지됐는지 확인하고, Batch 워커 파일 잠금과 수집·분석 advisory lock을 잡는다.
- 기존 작업에 등록된 기사·댓글·설정 지문과 현재 입력을 비교한다. 다르면 자동 갱신하지 않고 중단한다.
- 기사 단계는 기존 DB 캐시 또는 완료된 Batch 응답만 사용한다. 현재 입력의 기사 응답이
  없거나 대기 중이면 새 기사 추론을 호출하지 않고 원인과 요청 키를 남긴다.
- 실제 `OpinionAnalysisWorkflow`를 사용해서 기사/토픽/프레이밍/댓글 분석 캐시를 저장한다.
- 후속 LLM 단계는 기존 `free_first_batch` 라우터로 무료 공급자를 사용한다. 기본 전체 추론
  시간 예산은 120초이며 `--seconds 10..300`으로 지정한다.
- 무료 경로를 사용할 수 없으면 실제 라우터가 다음 요청을 운영 SQLite의 `queued`로 남길 수 있다.
  이 명령은 그 요청을 Batch로 제출하지 않는다. 대기열 제출은 별도의 명시적 단계다.
- 유료 비상 백업은 이 프로세스의 설정 사본에서 끈다. 자격 증명 파일은 변경하지 않는다.
- `AnalysisJob`, 릴리스, 게시 항목을 변경하거나 워커/타이머를 시작하지 않는다.
  따라서 분석 캐시가 완성돼도 기존 관리자 화면의 작업은 `waiting_batch`로 남는다.
  이는 진단 단계에서 의도한 범위이며, 실제 작업 소비/게시는 다음 단계다.
- 변경 전 SQLite 백업, 분석 테이블의 전후 레코드 ID, 공급자·모델별 시도/성공/오류,
  다음 대기 요청 키를 자동 기록한다. PostgreSQL에는 이 토픽의 분석 캐시가 추가될 수 있다.

`PASS`는 이 토픽의 분석 캐시 완성, `WAIT`는 다음 단계의 결과 대기 또는 기사 응답 부족,
`FAIL`은 입력/근거 검증·API·저장 오류다. 이슈 가치/양측 주장 조건에 따라 댓글 분석이
생략되는 경우도 있으므로 `newsworthy`, `comment_analysis_count`, `warning_count`를 함께 본다.
`warnings`에 실제 경고 내용을, `article_input_coverage`에 기사별 본문/요약/제목 사용 여부와
근거 글자 수를 저장한다. 댓글 성향별 집계와 키워드 영향/관계 건수도 저장한다.
입력 원문은 포함하지 않는다.

기존 `monitor_cloud_pipeline.py`의 `LLM=completed`는 작업이 가리키는 대표 요청 한 건이다.
전체 기사 준비 상태는 단계별 건수로 확인해야 한다. 그 화면의 원격 Batch 건수는
`마지막 조회`에 저장한 값이며 실시간 API 조회가 아니다. 최신 원격 값은 `audit` 결과를 사용한다.
`resume-one` 로그의 단계별 건수는 현재 로컬 SQLite 값임을 명시한다.

## 6. 기다리는 토픽의 완료 감시와 한 번 재개

```bash
/home/ubuntu/progcons-news-cloud/venv/bin/python /home/ubuntu/progcons-news-cloud/deploy/diagnostics/batch_check.py watch-one --topic 61 --seconds 300
```

- 현재 SSH 터미널에서 실행하는 전경 프로세스다. 기본 30초 간격으로 대상 토픽의
  `submitted` 요청이 속한 기존 원격 Batch만 조회한다. 새 추론/Batch 제출은 감시 중 수행하지 않는다.
- 매번 실제 원격 상태·성공·실패 건수, 생성/만료 시각(KST), 총 경과 시간과
  **이 감시를 시작한 뒤** 상태/건수가 바뀌지 않은 시간을 출력·저장한다.
  최초 관찰 이전의 마지막 진행 시각이나 정확한 완료 예정 시각은 알 수 없다.
  `expires_at_kst`는 처리 기한이며 완료 ETA가 아니다.
- 타이머/서비스가 중지돼 있는지 반복 확인한다. 기다리는 동안에는 Batch 워커/스케줄 잠금을
  점유하지 않는다. 실제 회수와 분석 재개 단계가 각각 기존 잠금을 획득한다.
- 완료된 관련 그룹이 있으면 ID/건수/스키마 검증 후 기존 `harvest-only`로 그 그룹만 회수한다.
  같은 그룹에 다른 토픽 요청이 섞여 있으면 그룹 전체의 결과가 저장된다. 그 토픽들은 재개하지 않는다.
- 대상 토픽에 남은 제출 요청이 없어지면 `resume-one`을 **한 번만** 실행한다.
  현재 입력의 정확한 기사 캐시 키 일치와 입력 지문은 이 단계에서도 다시 검사한다.
- 후속 분석은 검증된 기존 무료 경로를 이용하며 유료 비상 백업을 끈다.
  새 Batch 대기열이 필요해지면 `WAIT`로 종료한다. 그 대기열을 자동 제출하지 않는다.
- 게시·릴리스/작업 상태 전환·워커 시작은 수행하지 않는다. 회수/재개 로그와 비공개 SQLite
  백업은 감시 로그 폴더 아래 `steps/`에 각각 저장하고 상위 `report.json`에서 연결한다.
- Ctrl+C는 로컬 감시/진단을 중지한다. 원격 Batch는 취소하지 않으며 같은 명령을 다시
  실행하면 저장된 상태를 읽는다. 이미 끝난 토픽은 완성 캐시를 재사용한다.
  SSH 연결이 끊기면 계속 실행된다고 보장하지 않는다.
- 기본 로컬 감시 예산은 24시간이다. `--max-wait 3600`은 1시간 후 상태를 남기고 `WAIT`로
  종료한다. 예산/만료는 작업의 예상 완료 시각을 뜻하지 않는다.
- 일시적인 조회 오류(429/5xx/연결/시간 초과)는 최대 연속 세 번까지 조회만 재시도한다.
  원격 실패·만료·취소, 결과 검증 실패, 잠금/입력 문제는 자동 재제출 없이 기록하고 중단한다.

## 7. 실패 공급자·모델의 현재 호출/한도 확인

```bash
/home/ubuntu/progcons-news-cloud/venv/bin/python /home/ubuntu/progcons-news-cloud/deploy/diagnostics/batch_check.py providers
```

- 운영 SQLite는 읽기 전용으로 열어 최근 24시간(최대 최근 10,000개 오류/성공 이벤트)의
  실패 모델·공급자별 최근 성공 모델·현재 앱 쿨다운 시각을 읽는다. `--history-hours 1..168`로 조정한다.
- `.env.worker`의 기존 무료 키를 사용한다. Groq/Gemini 무료 확인 플래그와 실제 앱 모델 허용
  목록을 유지하며 공식 무료 정책과 현재 Models API를 새로 확인한다. 목록에 없는 실패 모델은
  `NOT_IN_CURRENT_VERIFIED_FREE_APP_CATALOG_NO_INFERENCE`로 표시하고 호출하지 않는다.
- 공급자별 실패 모델과 최근 성공 모델을 대조한다. 기록이 없는 공급자는 검증된 무료 모델
  하나를 검사한다. `--provider groq`/`gemini`/`openrouter`로 범위를 줄일 수 있다.
- 모델당 최대 1회, 전체 최대 12회(`--probe-limit 1..12`)의 합성 입력을 보낸다.
  실제 앱 `_call` 어댑터와 JSON 스키마 검증으로 `8GB, Ubuntu` 추출을 확인하며 최대 출력은
  512토큰이다. 기사·댓글 원문이나 기존 대량 요청은 다시 보내지 않는다.
- 현재 앱 쿨다운은 그대로 보존한다. 이 진단은 별도 상태에서 명시적인 소량 호출로 현재 응답을
  확인하므로 **로컬 쿨다운과 실제 공급자 한도**를 구분할 수 있다.
- OpenRouter는 먼저 공식 `GET /api/v1/key`로 무료 일일 요청 한도/사용/잔여량을 조회한다.
  필드가 없으면 `not_exposed`로 기록한다. 잔여량이 0이면 추론을 생략한다. 무료 일일 초기화
  일정은 UTC 자정 기준으로 KST 변환하며, 이 시각이 다른 제한의 해소까지 보장하지는 않는다.
  v7은 소량 호출 후 메타데이터를 다시 조회한다. 복구 판단에는 호출 **후**의 잔여량을 사용한다.
- Groq는 응답의 남은 RPD/TPM, 재설정 헤더를 기록한다. `429` 응답의 메시지에서 TPM/RPD 등
  한도 종류와 Limit/Used/Requested 숫자만 추출한다. `413`은 요청 크기 문제로 따로 분류한다.
- Gemini는 구조화된 `QuotaFailure`의 quotaMetric/quotaId/quotaValue와 `RetryInfo`를 읽는다.
  일일/분당 제한과 할당량 0을 구분하며, 잔여량이 제공되지 않으면 추정하지 않는다.
- `Retry-After`/`RetryInfo` 등으로 얻은 시각은 **재시도 권고 시각**이며 일일 할당량 전체
  복구 시각이 아니다. 모델 404, 서버 503, 시간 초과, JSON/출력 토큰 문제도 별도로 분류한다.
- 401/402/403/429가 나오면 해당 공급자의 남은 추론을 중단한다. 자동 반복 재시도는 없다.
  상태·헤더·선별된 한도 정보만 보고서에 쓰며 키/원문/공급자 오류 메시지 전체는 저장하지 않는다.
- 진단 상태와 로그는 해당 보고서 폴더에 격리한다. 운영 대기열/쿨다운/설정/작업/게시 항목을
  변경하지 않으며 OpenAI·유료 백업·Batch·PostgreSQL에 연결하지 않는다.
- `PASS`는 선택된 모델의 소량 호출 전부 성공이다. `WAIT`는 모델 오류/제한/미검사/검증된
  무료 후보 부재 같은 확인 결과가 있다는 뜻이다. `FAIL`은 진단 자체를 수행하지 못한 오류다.
  작은 요청 성공만으로 실제 대량 기사·댓글 요청의 처리 가능 여부를 보장하지 않는다.
  과거 오류에 헤더/상세 한도 정보가 없으면 당시 일일 잔여량은 복원할 수 없다.

공식 근거: [Groq limits](https://console.groq.com/docs/rate-limits),
[Groq errors](https://console.groq.com/docs/errors),
[Gemini limits](https://ai.google.dev/gemini-api/docs/rate-limits),
[Gemini troubleshooting](https://ai.google.dev/gemini-api/docs/troubleshooting),
[OpenRouter limits](https://openrouter.ai/docs/api_reference/limits).

## 8. v7 라우팅 수정 설치와 선택적 복구

v7 ZIP은 checkout 바깥에 풀고, 파일 백업을 수행하는 설치 스크립트로 적용한다.

```bash
python3 -m zipfile -e /home/ubuntu/progcons-provider-fix-v7.zip /home/ubuntu/progcons-provider-fix-v7
python3 /home/ubuntu/progcons-provider-fix-v7/deploy/scripts/install_provider_patch.py
/home/ubuntu/progcons-news-cloud/venv/bin/python /home/ubuntu/progcons-news-cloud/deploy/diagnostics/batch_check.py repair-providers --apply
```

- 설치 전 모든 파일의 manifest SHA-256과 Python 구문을 검사한다. batch.timer/service가
  중지됐는지 확인하고, 기존 파일은 `logs/provider-patch/<시각>/files/`로 백업한다.
  앱 자격 증명·DB·컨테이너·서비스를 변경하지 않는다.
- 라우터는 모델 403/404를 공급자 전체 장애로 취급하지 않는다. 401 인증 오류는 기본
  5분의 공급자 공통 중단, 모델 404/410은 기본 24시간의 키별·모델별 호출 제외로 기록한다.
  402는 기본 모델 범위, OpenRouter가 platform limit_source를 명시하면 공급자 범위다.
  503·네트워크 오류는 짧은 모델 쿨다운이며 전체 일일 무료 한도 소진으로 표시하지 않는다.
- 정상 구조화 응답을 확인한 모델을 우선 사용하고 같은 우선순위 내 모델 순환은 유지한다.
  무료 가격·계정 확인·허용 목록 조건을 그대로 적용한다.
- Groq는 공식 Free Plan TPM과 실제 응답 헤더를 저장한다. 입력 UTF-8 바이트/2와 스키마·
  메시지 여유분, 최대 출력 토큰의 합을 **추정량**으로 사용한다. 정확한 토크나이저 계수는 아니다.
  예상량이 TPM/현재 잔여량보다 크면 원문이나 출력 제한을 줄여 강제 호출하지 않고 다른
  무료 경로를 확인한다. 413은 해당 요청 문제이며 정상 모델 전체를 중단하지 않는다.
- SQLite 트랜잭션으로 호스트 내 여러 프로세스의 모델별 60초 토큰 예약을 공유한다.
  성공 응답에서 실제 토큰 수를 받으면 남은 예약을 반환한다. 이 관리는 보수적인 로컬 제한이며
  외부 앱·다른 키에서 발생한 사용량까지 완전히 예측하는 분산 쿼터 보장은 아니다.
- `repair-providers`는 최대 12회의 합성 무료 호출과 메타데이터 조회를 새로 수행한다.
  오래된 첨부 보고서만으로 쿨다운을 삭제하지 않는다.
- OpenRouter는 현재 무료 호출 성공과 양수의 무료 일일 잔여량이 함께 확인돼야 현재 키의
  공급자 쿨다운을 제거한다. 성공 모델의 로컬 모델 쿨다운도 해제하며 Groq 헤더의 현재 한도를
  반영한다. 새 404/410 증거는 해당 모델의 제외 기간으로 저장한다. 503 모델은 영구 제외하지 않는다.
- `--apply`가 없으면 새 검사는 하되 변경 계획만 기록한다. `--apply`는 운영 SQLite를 먼저
  백업하고, 검사 전후 관련 값이 동일할 때만 변경한다. 달라졌으면 부분 적용 없이 중단한다.
- 요청/Batch/유료 백업/분석 결과/게시/설정/워커 상태를 바꾸지 않는다. 보고서의 `PASS`는
  선택적 상태 복구 완료이지 모든 공급자·모델의 호출 성공이나 운영 재가동을 뜻하지 않는다.

라우팅 **상태**를 되돌릴 때는 해당 복구 보고서 디렉터리를 지정한다.

```bash
/home/ubuntu/progcons-news-cloud/venv/bin/python /home/ubuntu/progcons-news-cloud/deploy/diagnostics/batch_check.py undo-provider-repair --repair-dir /absolute/path/to/repair-providers-report --apply
```

`routing-repair.json`에 기록된 키만 이전 값으로 복구한다. 이후 해당 값이 다시 변경됐으면
자동 덮어쓰기를 거부한다. SQLite 전체 복원으로 새 분석 결과를 없애지 않는다.

프로그램 **파일**을 되돌릴 때는 설치 스크립트가 출력한 파일 백업 경로를 지정한다.

```bash
python3 /home/ubuntu/progcons-provider-fix-v7/deploy/scripts/install_provider_patch.py --restore /absolute/path/to/logs/provider-patch/install-backup
```

설치 이후 수정한 파일이 있으면 복구를 거부한다. 파일 복원과 라우팅 상태 복원은 별개다.

## 9. 별도 시험 Batch 1건

이 단계는 **소액 과금되는 OpenAI Batch 요청 1건**을 제출한다. 최대 출력은 256토큰이며
도구 호출은 없다. 운영 대기열의 기사/댓글은 제출하지 않는다.

```bash
/home/ubuntu/progcons-news-cloud/venv/bin/python /home/ubuntu/progcons-news-cloud/deploy/diagnostics/batch_check.py smoke --watch
```

- 앱의 `LunaBatchWorker`로 JSONL 업로드 → `/v1/responses` Batch 제출 → 조회 → 결과 회수를 수행한다.
- 시험용 SQLite는 `data/batch-verification/smoke-v1/router.sqlite3`에 생성한다.
- 설정은 이 프로세스에서 복사하고 유료 비상 백업을 끈다. 기존 `.env.worker`는 변경하지 않는다.
- 출력 스키마와 예상 값(8GB, Ubuntu)을 검사하고 저장된 결과를 두 번 다시 읽는다.
  캐시 재사용 중 네트워크 접근을 시도하면 실패한다.
- 같은 명령을 다시 실행하면 같은 시험 상태를 재사용한다. 완료한 시험은 재제출하지 않는다.
- 제출 직후 연결이 끊겨 결과가 불명확하면 기존 metadata를 조회해 대조한다. 무조건 재제출하지 않는다.
- 30초마다 조회한다. Ctrl+C는 감시만 종료하며 원격 Batch를 취소하지 않는다.
- 새 시험을 의도적으로 제출하려면 `--run smoke-v2`처럼 다른 이름을 사용한다.
  이 옵션은 추가 과금 요청을 생성할 수 있다.

`--watch` 없이 실행하면 한 번만 진행하고 현재 결과를 저장한다. 중지한 systemd 타이머를
시작하거나 운영 분석을 재개할 필요가 없다. Batch 완료 시각은 예측하지 않는다.

## 로그와 종료 코드

매 실행의 로그는 `logs/batch-verification/<UTC timestamp>-<command>/`에 자동 저장된다.

| 파일 | 내용 |
|---|---|
| `run.log` | 터미널과 같은 실행 기록 |
| `events.jsonl` | 단계별 기계 판독 로그 |
| `report.json` | 최종/현재 상태, Batch별 결과, HTTP 오류 코드·요청 ID·스택 위치 |

원문 기사·프롬프트·분석 전문·키는 진단 보고서에 저장하지 않는다. 시험용 DB에는
합성 시험 프롬프트/응답만 저장한다. 로그/상태는 기본 개인 권한으로 만든다.
`harvest-only`의 복구용 SQLite 백업은 기존 운영 상태의 사본이므로 저장된 요청/응답을
포함할 수 있다. `report.json`과 구분해서 개인 권한으로 보관하며 일반 공유 대상으로 사용하지 않는다.

| 종료 코드 | 의미 |
|---|---|
| 0 | PASS |
| 1 | FAIL: 보고서의 원인을 확인 |
| 2 | 명령 인자 오류 |
| 3 | WAIT: 원격 처리 중, 아직 검증 완료 아님 |
| 130 | Ctrl+C로 감시 종료, 같은 명령으로 재개 가능 |

## 검증 범위와 후속 단계

이 도구는 Batch 전송/회수/저장/스키마/캐시 경계를 검증한다. 이후 기사 분석→토픽
종합→검증→프레이밍→댓글 분석의 실제 단계 재개와 게시 흐름은 별도 검증 대상이다.
기존 운영 전체를 동시에 재개하면 어느 단계의 문제인지 구분하기 어려우므로, 이 결과를
먼저 확보한다.

기존 앱 워커에는 새로운 대기 요청 제출, 유료 백업, 분석 재개도 연결돼 있다.
따라서 첫 진단에 운영 `llm-batch-tick`을 사용하지 않는다.

공식 규격 확인: [Batch API](https://developers.openai.com/api/docs/guides/batch),
[GPT-6 Luna](https://developers.openai.com/api/docs/models/gpt-6-luna).
메타데이터 조회만으로 실제 추론 권한/잔액을 검증했다고 판단하지 않는다.

개발 검사는 mock 원격 응답과 실제 앱 워커/SDK를 조합하며 실제 키·유료 호출 없이 실행한다.
Oracle에서 위 명령을 실행하기 전에는 실제 서버 검증이 완료된 것이 아니다.
# v10: 관리자 인증과 통합 스케줄

[Oracle 운영 절차](../../docs/ORACLE_OPERATIONS.md)에 관리자 비밀번호 설정, SSH 터널,
Batch 상태 공유, 통합 스케줄 서비스 설치·재개 절차를 추가했습니다. v10은 이전 패치를
포함합니다. 기본 설치는 운영 DB·모델 설정·워커를 변경하지 않습니다.
`configure_cloud_admin.py --apply`가 비밀번호를 숨김 입력으로 받고 API만 재시작합니다.
전체 스케줄 시작은 별도 `start_cloud_schedule.py` 명령입니다.

---

# v9: 토픽 한 건 완료·게시와 배포 API 검증

v8 실제 우분투 미리보기 결과는 토픽 61 / 작업 2 / 분석 기록 2에 대해 PASS였습니다.
댓글 분석 182개, 경고 0개, 게시 제외 사유 없음이 확인됐습니다. 다음 명령은 이
한 건만 운영 DB에서 완료·게시하고 배포 API와 프론트 HTML 제공 상태를 검사합니다.

WinSCP로 `progcons-provider-fix-v9.zip`을 `/home/ubuntu/`에 올리고:

```bash
python3 -m zipfile -e /home/ubuntu/progcons-provider-fix-v9.zip /home/ubuntu/progcons-provider-fix-v9
python3 /home/ubuntu/progcons-provider-fix-v9/deploy/scripts/install_provider_patch.py
cd /home/ubuntu/progcons-news-cloud
venv/bin/python deploy/diagnostics/batch_check.py publish-one --topic 61 --job 2 --record 2 --url https://161.33.221.57 --apply
```

설치기는 이전 소스를 백업하고 체크섬을 검증합니다. v7·v8을 포함한 누적본이며,
새 명령의 기본값은 읽기 전용 미리보기입니다. 위 명령의 `--apply`가 한 건의
운영 게시를 수행합니다. 공급자 복구 적용 명령은 다시 실행할 필요가 없습니다.

실행 동작:

1. Batch 타이머·서비스 중지 상태를 확인하고, Batch 작업 파일 락과 스케줄러
   공통 락을 획득합니다. `.env.worker`의 워커 DB 연결을 사용합니다.
2. 명시한 작업이 토픽의 최신 작업인지, 입력 해시가 같은지, 분석 기록이 현재
   모델·프롬프트·입력의 정확한 캐시인지, 게시 기준을 만족하는지 다시 확인합니다.
   기사 프레이밍 캐시가 사라진 경우에도 게시 전에 멈춥니다.
3. 변경 전 작업·릴리스·기존 게시 행을 비공개 `job-before.json`에 저장합니다.
   원문이나 최종 분석 전체를 파일에 복제하지 않습니다.
4. 지정 작업만 queued로 옮기고, `claim_next_job(..., job_id=...)`, `_finish_job`,
   `finalize_release`를 실행합니다. 바깥 트랜잭션 아래의 저장점을 사용하므로
   중간 오류는 획득·스냅샷·게시·릴리스 변경을 함께 롤백합니다.
   PostgreSQL 행 락 대기는 최대 5초, 개별 SQL은 최대 30초로 제한합니다.
5. 커밋 후 피드 캐시를 갱신하고, 인증 헤더 없이 지정 주소에 GET만 보냅니다.
   `/api/ready`, 상세 페이지 API, 홈 피드의 토픽 포함 여부, React 모드,
   해당 토픽 URL의 HTML 제공을 확인합니다. TLS 검증을 유지하며 환경 프록시와
   자동 리다이렉트를 사용하지 않습니다.

결과는 `logs/batch-verification/<시각>-publish-one/`에 자동 저장합니다.

| 필드 | 의미 |
|---|---|
| `production_committed` | true: DB 커밋 확인. false: 커밋 전 중단. null: 커밋 응답 불명 |
| `publication.already_applied` | 같은 작업·분석 기록의 기존 게시를 확인했는지 |
| `publication.after` | 운영 DB의 작업·릴리스·게시 결과 |
| `verification.analysis_version` | API 응답이 방금 게시한 입력 해시와 일치하는지 확인한 값 |
| `verification.home_feed_contains_topic` | 현재 홈 피드에 토픽이 포함되는지 |
| `verification.browser_url` | 사람이 열어서 실제 화면을 확인할 주소 |
| `verification.browser_render_verified` | false: HTML 제공 검사이며 실제 브라우저 렌더링 검사는 아님 |

`PASS`는 커밋과 위 HTTP 검증이 완료된 상태입니다. `WAIT`일 때는
`production_committed`, `reason`, `verification_error`를 함께 확인하세요.
상세 페이지는 열리지만 현재 홈 피드 시간대에 포함되지 않거나 캐시 갱신이
실패했을 때도 게시를 유지하고 WAIT로 보고합니다. 커밋 후 API 확인 실패로
자동 게시 취소나 재분석을 수행하지 않습니다.

같은 명령을 다시 실행하면 같은 작업·분석 기록에 연결된 기존 게시를 인식해
시도 횟수나 게시 행을 늘리지 않고 검증합니다. 커밋 응답이 불명확한 경우에도
새 작업을 만들지 말고 같은 ID로 다시 실행해 결과를 확인합니다. 이후 입력이나
작업이 바뀌었으면 자동 덮어쓰기 대신 중단합니다.

새 LLM 호출, 새 Batch 제출·회수, 다른 토픽 분석, 통합 브리핑 생성, 워커 시작,
방화벽·관리자 공개 설정 변경은 수행하지 않습니다. 전체 스케줄과 관리자 화면은
이 한 건의 검증 후 별도로 확인해야 합니다.

소스 되돌리기(게시 DB 결과는 유지):

```bash
python3 /home/ubuntu/progcons-provider-fix-v9/deploy/scripts/install_provider_patch.py --restore /절대경로/logs/provider-patch/설치시각
```

---

# v8: 완료 작업 게시 전 미리보기

v7 공급자 복구가 적용된 다음, 이미 완성된 분석 캐시가 실제 작업 완료 경로를
통과하는지 확인합니다. 운영 DB는 DB에서 강제하는 읽기 전용 트랜잭션으로 읽고,
해당 릴리스와 필요한 의존 행을 메모리 SQLite에 복사합니다. 기사·댓글 원문이나
분석 결과 전체를 별도 DB 파일 또는 보고서에 복사하지 않습니다.

WinSCP로 `progcons-provider-fix-v8.zip`을 `/home/ubuntu/`에 업로드한 뒤:

```bash
python3 -m zipfile -e /home/ubuntu/progcons-provider-fix-v8.zip /home/ubuntu/progcons-provider-fix-v8
python3 /home/ubuntu/progcons-provider-fix-v8/deploy/scripts/install_provider_patch.py
cd /home/ubuntu/progcons-news-cloud
venv/bin/python deploy/diagnostics/batch_check.py preview-job --topic 61
```

v8은 v7 공급자 수정과 기존 진단을 포함합니다. 설치기는 체크섬 검증과 소스 백업을
수행하며 `.env.worker`, 운영 DB, 라우터 상태, 워커와 타이머를 변경하지 않습니다.
v7의 복구 적용 명령을 다시 실행할 필요는 없습니다.

`preview-job`은 현재 입력 해시와 모델·프롬프트 버전에 맞는 최종 분석 캐시를
요구합니다. `waiting_batch` 작업은 기존 대표 요청이 `completed`, `failed` 또는
`free_retry`여야 합니다. 이 조건은 운영 `resume_waiting_releases`와 같습니다.
재분석 강제 작업, 입력 변경, 캐시 누락, 미완료 요청은 `WAIT` 사유로 남깁니다.

복사본에서 대상 작업만 `waiting_batch → queued`로 옮기고, 운영 코드의
`claim_next_job`, `_finish_job`, `finalize_release`를 실행합니다. 대상보다 먼저
선택될 queued 작업이 있으면 다른 작업을 대신 분석하지 않고 `WAIT`로 멈춥니다.
게시 기준을 만족하면 복사본에서만 `ready`와 게시 행을 만들고, 불충족이면
`excluded`와 실제 제외 사유를 기록합니다. 완료 작업을 다시 획득하지 않는지도
실제 획득 함수로 검사합니다. 메모리 복사본은 종료 시 폐기됩니다.

결과는 `logs/batch-verification/<시각>-preview-job/report.json`, `events.jsonl`,
`run.log`에 남습니다. 주요 필드:

| 필드 | 의미 |
|---|---|
| `status` | `PASS`: 대상 완료 경로 실행 성공. `WAIT`: 선행 조건 미충족. `FAIL`: 실행 오류 |
| `dependency_status` | 기다리던 기존 요청의 로컬 저장 상태. 원격 API 조회 없음 |
| `exclusion_reason` | 실제 게시 제외 판정 사유. 정상 게시는 null |
| `rehearsal.before/after` | 메모리 복사본의 작업·릴리스·게시 행 변화 |
| `provider_api_calls`, `production_writes` | 이 명령은 모두 0 |
| `full_schedule_verified` | false. 전체 스케줄러 검증을 뜻하지 않음 |

PASS는 해당 작업의 캐시·완료·게시 판정 경로 검증입니다. PostgreSQL 동시성·락,
전체 수집 주기, 다른 토픽 재개, 피드 캐시 갱신, 관리자 화면은 실행하지 않습니다.
`excluded` 또한 정상 판정 실행이므로 PASS일 수 있습니다. 워커 재시작 및 실제
게시에는 별도 운영 명령이 필요합니다.

---
