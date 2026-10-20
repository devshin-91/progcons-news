# Decision Ledger 운영 가이드

## 목적

수집·후보 선별·LLM 분석 뒤에 발생한 반려, 보류, 중복 판정을
`issue_decisions`에 버전별로 저장한다. 같은 사건이 NAVER·Daum·Google News 또는 다음
스케줄 실행에서 다시 나타나면 먼저 이 기록을 조회하므로, 불필요한 원문 수집과 GPT 호출을
줄일 수 있다.

Decision Ledger는 영구 블랙리스트가 아니다. 판정 사유마다 재검사 시각을 두고, 입력과 정책
버전을 함께 저장한다. 댓글이 늘어날 가능성이 있는 후보는 다시 검사하고, 운영자가
`DECISION_LEDGER_VERSION`을 올리면 과거 판정을 새 정책에서 자동 재사용하지 않는다.

## 처리 흐름

```mermaid
flowchart TD
    A["플랫폼 기사 후보"] --> B["URL · hash · 제목 중복 확인"]
    B --> C{"활성 Ledger와 일치?"}
    C -->|예| D["수집 또는 분석 생략 · hit 증가"]
    C -->|아니요| E["Article · Topic 저장"]
    E --> F{"댓글 · 게시 기준 통과?"}
    F -->|아니요| G["사유와 retry_after 저장"]
    F -->|예| H["GPT 분석"]
    H --> I{"양쪽 관점 · 지표 산출 가능?"}
    I -->|아니요| G
    I -->|예| J["게시 또는 research scored"]
```

비교 순서는 비용이 낮은 방식부터 고정되어 있다.

1. 기존 research/public `family_key`의 정확 일치
2. 정규화 제목 fingerprint의 정확 일치
3. 제목 토큰 Jaccard 유사도
4. 선택 사항: 경계 구간 후보만 로컬 문장 임베딩 cosine 유사도

생성형 LLM은 중복 판정에 사용하지 않는다. 4단계 로컬 임베딩도 기본
활성화되며 OpenAI 토큰 비용은 발생하지 않는다.

검색 API나 RSS에서 제목·URL 메타데이터를 받는 최초 요청 자체는 필요하다. Ledger는 그 직후
DB 신규 저장, 후속 댓글 수집, Topic 분석과 GPT 호출을 생략한다. `fetch_body: true`인 커스텀
수집기는 현재 adapter 내부에서 본문을 먼저 가져오므로, 본문 네트워크 비용까지 줄이려면 해당
source를 기본값인 `fetch_body: false`로 운영한다.

## 판정 사유와 기본 재검사 정책

| 사유 | 기본 동작 | 재검사 |
|---|---|---:|
| `invalid_article` | 잘못된 입력 차단 | 없음 |
| `exact_article_duplicate` | 동일 기사 수집 생략 | 7일 |
| `near_article_duplicate` | 유사 기사 수집 생략 | 7일 |
| `insufficient_comments` / `insufficient_raw_comments` | 수집·분석 보류 | 60분 |
| `insufficient_relevant_comments` | 분석 보류 | 360분 |
| `one_sided` / `missing_perspectives` | 분석 보류 | 360분 |
| `analysis_failed` | 분석 재시도 지연 | 60분 |
| `duplicate_published_family` | 게시 family 재분석 생략 | 7일 |
| `category_cap` / `run_limit` | 이번 실행만 뒤로 미룸 | 차단 안 함 |

댓글 부족은 시간이 지나 댓글이 추가될 수 있으므로 영구 반려하지 않는다. 단일 관점도 댓글
구성이 바뀔 수 있어 6시간 뒤 다시 평가한다. `--force`는 명시적인 운영자 재처리 용도이며
평상시 스케줄에서는 쓰지 않는다.

연구 `analysis_failed` family는 활성 60분 재시도 창 동안 자동 연구 큐에서도 제외된다. 만료
후 다시 후보가 되며 `--force`는 이 대기 시간을 우회한다.

## 환경 변수

```dotenv
DECISION_LEDGER_ENABLED=true
DECISION_LEDGER_VERSION=decision-ledger-v2
DECISION_TITLE_SIMILARITY_THRESHOLD=0.92
DECISION_TITLE_REVIEW_THRESHOLD=0.75
DECISION_EMBEDDING_ENABLED=true
DECISION_EMBEDDING_MODEL=sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2
DECISION_EMBEDDING_SIMILARITY_THRESHOLD=0.90
DECISION_CANDIDATE_LIMIT=1000
DECISION_INSUFFICIENT_COMMENTS_RETRY_MINUTES=60
DECISION_ONE_SIDED_RETRY_MINUTES=360
DECISION_ANALYSIS_FAILURE_RETRY_MINUTES=60
```

`DECISION_TITLE_SIMILARITY_THRESHOLD` 이상은 결정론적으로 동일 후보로 본다. 그보다 낮고
`DECISION_TITLE_REVIEW_THRESHOLD` 이상인 후보만 선택적으로 로컬 임베딩이 검토한다. review
임계값은 자동 일치 임계값보다 클 수 없다.

기본 설치에는 로컬 임베딩 extra를 포함한다.

```bash
python -m pip install -e ".[ui,dev,embedding]"
```

로컬 임베딩 의존성은 `python -m pip install -e ".[embedding]"` 명령으로 따로 설치할 수 있다. 선택 의존성이
설치되지 않았더라도 파이프라인은 실패하지 않고 결정론적 비교까지만 수행한다. 첫 경계 후보가
나타날 때 모델을 지연 로드하며, 로컬 캐시에 없으면 최초 한 번 다운로드한다. 이후 같은
프로세스에서는 모델을 재사용한다. CUDA를 사용할 수 있는 PyTorch 환경에서는 GPU를 사용할 수
있고, 그렇지 않으면 CPU에서 실행한다. 모델 다운로드나 로딩이 실패해도 해당 후보에서는
결정론적 비교 결과로 안전하게 되돌아가며 전체 파이프라인을 중단하지 않는다.

기본 임베딩 기준을 `0.90`으로 둔 이유는 같은 정책을 다루는 서로 다른 후속 사건을 합칠 위험을
줄이기 위해서다. 중복 누락이 많다고 바로 낮추지 말고 먼저 감사 결과를 확인한다.

## 상태 확인과 감사

```bash
python -m progcons.cli decision-status
python -m progcons.cli decision-audit --limit 100
```

`decision-status`의 주요 값:

- `total_decisions`: 현재 정책 버전의 고유 판정 수
- `active_blocking_decisions`: 아직 만료되지 않은 수집·분석 차단 수
- `reason_counts`: 반려·보류 원인별 수
- `reused_hits`: 같은 입력 판정이 재사용된 횟수
- `embedding_runtime_status`: `ready`, `disabled`, `missing_dependency` 중 하나. `ready`는
  의존성 설치 확인이며 실제 모델은 첫 경계 후보에서 지연 로드된다.
- `embedding_dependency_available`: 로컬 모델 패키지 설치 여부
- `embedding_similarity_threshold`: 현재 의미 중복 확정 기준

`decision-audit`는 제목, stage, 사유, 유사도 방식·점수, 재검사 시각, hit 수를 보여준다. 원문
기사, Topic, 댓글, 분석 artifact를 삭제하지 않으므로 연구 감사와 오탐 점검이 가능하다.

## 기존 DB의 중복 게시 정리

별도로 가져온 DB에 중복 게시가 있을 때만 아래 명령으로 상태를 확인한다.

```bash
python -m pip install -e ".[dev,embedding]"
python -m progcons.cli decision-status
python -m progcons.cli reconcile-research
python -m progcons.cli dedupe-published
```

실제 기존 게시 중복 정리는 미리보기 확인 후에만 적용한다.

```bash
python -m progcons.cli dedupe-published --apply
```

## 오탐 관리

- 서로 다른 사건이 반복적으로 합쳐지면 자동 일치 임계값을 높인다.
- 같은 사건이 계속 별도 처리되면 먼저 `decision-audit`와 `research-family-audit`를 확인한다.
- 임계값을 낮추기 전에 경계 후보만 로컬 임베딩으로 검토하는 편이 안전하다.
- 초기 1~2일은 `similarity_method=local_embedding`인 판정을 집중적으로 확인한다.
- 같은 정책의 발표·표결·판결·후속 수사처럼 시간적으로 별개인 사건이 합쳐지면 임베딩 기준을
  `0.92` 쪽으로 높인다.
- 정책 의미를 크게 바꿀 때는 기존 행을 지우기보다 `DECISION_LEDGER_VERSION`을 올린다.
- 연구 완료 수는 Ledger 행 수가 아니라 현재 v4의 Division·Severity·복합 심각도가
  모두 산출된 독립 family 수다 (`scored`와 적격 `one_sided` 포함).
