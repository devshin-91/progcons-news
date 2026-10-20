# 운영 파이프라인

> 2026-10-06 / 0.16.46: 기본 운영 주기는 6시간(KST 00·06·12·18시)입니다. 아래의 3시간 설명은 `MANAGER_CYCLE_HOURS=3`을 명시한 기존 운영에 해당합니다. 최신 적용·실패 복구·페이지 진단은 [안내](READER_LOADING_AND_CREDIT_RECOVERY.md)를 따릅니다.

> `.env.example`의 `RIGHTS_PROFILE=research`는 기존 비공개 수집·분석을 실행합니다. 외부 공개 전에는 [출처별 이용 조건](PORTFOLIO_RIGHTS.md)과 [임시 데이터 보관 정책](DATA_RETENTION.md)을 확인하세요. 가상 데모는 `RIGHTS_PROFILE=portfolio`입니다.

아래 NAVER 댓글 후보·댓글 수집 단계는 `research`에서 다시 실행됩니다. `licensed`는 직접 제공 출처와 별도 권리 확인된 댓글만 사용합니다. 원문·댓글 본문 만료 정리는 매 수집·탐지 시작에 실행되며 수동 명령과 보관 범위는 [임시 데이터 정책](DATA_RETENTION.md)에 정리했습니다.


## 한 번만 실행

프로젝트 루트에서 수집과 이슈 탐지를 실행합니다. 기본 `AUTO_ANALYZE_TOPICS=false`에서는 GPT 분석과 게시를 자동으로 시작하지 않습니다.

```powershell
python -m progcons.cli pipeline
```

실행 순서는 다음과 같습니다.

새 기본 설정에서 `pipeline --analyze` 또는 `AUTO_ANALYZE_TOPICS=true`는 Manager와 7개 분야 Agent 경로를 사용한다. [분야별 Agent 안내](CATEGORY_AGENTS_UPGRADE.md)의 수집 최대 두 분야 병렬 → Manager family 한 번 등록 → 정치·국제·사회·경제·문화·스포츠·IT·과학 분석 순차 완료 → 주요 편집 흐름을 따른다. 아래 목록은 수집 전용 및 `--force/--limit/--method/--top-k`를 지정한 단일 파이프라인의 흐름이다.

1. 기한이 지난 임시 수집 데이터 정리, 기사 수집과 중복 제거
2. NAVER 댓글 랭킹에서 후보 기사 URL과 `oid/aid` 확보
3. 기존 Article 연결 또는 최소 후보 Article 생성
4. NAVER 기사별 댓글 수 사전 확인
5. `MIN_COMMENTS_PER_ARTICLE` 이상인 기사만 댓글 본문 페이지 수집
6. `data/comment_inbox` 댓글 파일 추가 적재
7. 최신 24시간 기사 이슈 군집화와 연구 family 등록
8. `--analyze`를 지정했거나 `AUTO_ANALYZE_TOPICS=true`인 경우 댓글 기준을 통과한 이슈만 작업 큐 등록
9. GPT 기사·댓글 관점 분석
10. 근거와 이슈 가치가 확인된 결과를 원자적으로 게시. 양측 주장은 `REQUIRE_BOTH_PERSPECTIVES=true`일 때만 필수
11. 연구 family의 LLM 판정은 별도 worker에서 실행

연구 코호트 분석은 일반 `pipeline`의 완료 시간을 늘리지 않는다. 공개 분석과
게시가 끝나면 pipeline은 종료하고, 연구는 `analyze-research` 또는 별도 scheduler job이
댓글 전용 경량 judge로 처리한다. 자세한 비용·잠금·복구 정책은
[`RESEARCH_COHORT.md`](RESEARCH_COHORT.md)에 있다.
연구 분석을 보류하고 수집부터 누적하는 운영법은
[`COLLECT_FIRST_COHORT_WORKFLOW.md`](COLLECT_FIRST_COHORT_WORKFLOW.md)를 참고한다.

1·8·10단계의 반려·보류·중복 판정을 Decision Ledger에 저장한다. 다음 실행의
기사 후보와 Topic은 GPT 호출 전에 이 원장을 조회한다. 생성형 LLM 대신 family 정확 일치,
제목 fingerprint, 토큰 Jaccard를 먼저 사용한다. `0.75~0.92` 경계 후보만 로컬
임베딩으로 재검토하므로 OpenAI API 비용이 들지 않는다.
자세한 내용은 [`DECISION_LEDGER.md`](DECISION_LEDGER.md)에 있다.

8단계 전에 저장된 research/public issue family와 대조한다. 동일 family가 이미
READY 상태로 게시됐다면 기본 실행에서는 분석과 게시를 생략한다. 최신 snapshot 내부에 같은
family 후보가 여러 개면 언론사 수, 기사 수, 원시 댓글 수, 이슈 점수가 가장 강한 Topic 하나만
남긴다.

분야 Agent의 경로는 기사 집합이 바뀐 기존 family도 새로 분석한다. 게시 중복 정리는 같은 날짜·같은 시간대·같은 family의 최신 READY 결과를 유지하고 다른 날짜·시간대의 기록은 남긴다. 문화·스포츠·IT·과학의 공개 댓글 최소값은 기본 0이며, 연구 전용 댓글 기준과 이전 양측 필수 판정의 파생 차단은 공개 경로에서 제외한다.

기존 게시 중복은 다음 명령으로 미리 확인한 뒤 정리할 수 있다.

```bash
python -m progcons.cli dedupe-published
python -m progcons.cli dedupe-published --apply
```

실제 정리는 게시 연결만 제거하고 Topic·기사·댓글·LLM 결과는 보존한다.

`publishing.status=skipped`는 게시 후보가 0건인 정상 실행입니다. 최신 이슈가 없거나,
연결 기사 한 편의 DB 저장 댓글이 최소 개수에 못 미치거나, 댓글 조건을 통과한
family가 모두 기존 READY 게시·활성 Decision Ledger 판정으로 제외될 때 발생합니다.
`prepare-feed`와 스케줄러는 사유를 기록하며, 후보 선별 단계가 진행된 경우 최신 이슈·
댓글 통과·family 통합·기존 게시·원장 제외·최종 후보 수를 함께 출력합니다. 이 경우
GPT를 호출하지 않고 기존 READY 피드를 유지합니다. `publishing.status=blocked`는
OpenAI 키가 없는 등 분석을 시작할 수 없는 조건을 뜻합니다. DB 작업 중 예상하지 못한
예외는 `실패`로 구분합니다.

## 진행 상황과 예상 시간

아래는 `pipeline --analyze --top-k 10`의 순차 경로 예시이며 수치는 예시입니다. 기본 Manager 경로는 분야 단계·완료·오류만 표시하고, 소스·댓글·분석 세부 진행은 해당 Agent 자체 로그에서 확인합니다. [로그와 보고서 조회](MANAGER_AGENT_LOGS.md)를 참고하세요.

```text
[1/4] 기사 수집 시작...
[1/4] 기사 수집 completed (4초, 신규 37개)
[2/4] 댓글 수집·적재 시작...
  NAVER 댓글 후보 기사 검색 중...
  NAVER 댓글 후보 처리 완료: 조회=361, 기존기사 연결=83, 후보기사 생성=278, 참조 생성=361
  NAVER 댓글 수 사전 확인 대상 187개
  [댓글 25/187] article_id=941 댓글 18개 · 기준 미달 · 신규 0개
  [댓글 73/187] article_id=989 댓글 426개 · 수집 대상 · 신규 426개
  NAVER 댓글 처리 완료: 확인=187, 기준충족=1, 신규=426, 오류=0
  댓글 inbox 파일 확인·적재 중...
  댓글 inbox completed: 파일=0, 신규=0
[2/4] 댓글 수집·적재 completed (1분 12초, 신규 426개)
[3/4] 이슈 탐지 시작...
[3/4] 이슈 탐지 completed (2초, 이슈 58개)
[4/4] GPT 분석·게시 시작...
  GPT 후보 선별: 최신 이슈 58개 → 댓글 50개 조건 12개 → 분야별 상한 8 적용 8개 → 최종 8개
    └ politics: 탐지 10 / 댓글 통과 7 / 선택 5
    └ society: 탐지 10 / 댓글 통과 3 / 선택 3
    └ 분야별 상한으로 4개 제외됨. 더 분석하려면 .env의 PUBLISHED_TOPICS_PER_CATEGORY를 늘리세요.
  분석 작업 4개를 처리합니다. 첫 이슈 완료 후 예상 남은 시간을 표시합니다.
  [분석 1/4] topic_id=101 시작...
    └ 중립 기사 분석 1/6: article_id=822
    └ 진보·보수 프레임 판정 1/6: article_id=822
  [분석 1/4] topic_id=101 ready (1분 18초) · 예상 남은 시간 3분 54초
```

예상 시간은 이번 실행에서 완료된 이슈들의 평균 소요시간으로 계산하므로 첫 이슈가 끝난
뒤부터 표시됩니다. 최종 JSON만 필요하면 다음처럼 진행 로그를 끕니다.

Google News와 Daum은 기사 후보를 수집하며 `[수집 ...]` 시작·완료 로그를 출력합니다.
자동 댓글 수집은 NAVER에만 적용됩니다. NAVER 댓글 수집 다음에는 설정에 따라
댓글 inbox 파일을 추가 적재하고, 이후 이슈 탐지를 시작합니다. `AUTO_IMPORT_COMMENT_FILES=false`
이면 inbox 건너뜀 사유를 표시합니다.

```powershell
python -m progcons.cli pipeline --no-progress
```

## NAVER 댓글과 댓글 inbox

NAVER Search API가 원문 언론사 URL만 반환하면 `article_platform_refs`가 0개일 수 있습니다.
그래서 댓글 단계는 [NAVER 댓글 많은 뉴스](https://news.naver.com/main/ranking/popularMemo.naver)를
별도로 읽고 기사 제목으로 기존 Article과 연결합니다. 일치하지 않는 랭킹 기사는 본문 없는
후보 Article로 저장합니다. 이후 댓글 수집기는 최근 기사 중 아직 확인하지 않았거나 TTL이
지난 기사만 조회하며, 댓글 수가
`MIN_COMMENTS_PER_ARTICLE` 이상인 경우에만 최대 `NAVER_COMMENT_MAX_PER_ARTICLE`개를
가져옵니다. 같은 댓글은 `(platform, external_id)`로 중복 저장하지 않습니다.

```powershell
python -m progcons.cli collect-comment-candidates
python -m progcons.cli collect-naver-comments
python -m progcons.cli collect-naver-comments --force
```

`--force`는 댓글 수 확인 TTL만 무시하며 GPT 캐시에는 영향을 주지 않습니다. NAVER 댓글
adapter는 비공개 웹 응답에 의존하는 실험 기능이므로 운영 전 이용정책을 확인하고,
필요하면 `.env`에서 `AUTO_COLLECT_NAVER_COMMENTS=false`로 끕니다.

공식·제휴 API 또는 내보내기 파일은 inbox로 함께 적재할 수 있습니다.

허용된 API나 내보내기에서 받은 댓글 파일명을 기사 ID에 맞춥니다.

```text
data/comment_inbox/article-822.json
data/comment_inbox/article-913.jsonl
```

JSON은 댓글 배열 또는 `{"comments": [...]}` 형식을 지원합니다. 같은 파일을 다음 실행에서
다시 읽더라도 `(platform, external_id)` 기준으로 중복 저장하지 않습니다. inbox와 자동
수집기는 같은 `comments` 테이블과 중복 제거 계층을 사용합니다.

## 계속 운영

시작과 동시에 현재 회차의 Manager 전체 작업을 실행하고 3시간 정기 scheduler를 유지합니다.

```powershell
python -m progcons.cli schedule --run-now
```

단일 순차 파이프라인과 릴리스 worker는 PostgreSQL의 advisory lock과 `FOR UPDATE SKIP LOCKED`를 사용하므로 여러 프로세스가
동시에 같은 파이프라인이나 분석 작업을 처리하지 않습니다. 동일 입력의 완성된 아티팩트는
재사용하며, 마지막 이슈 snapshot 이후 새 기사가 없으면 군집화도 건너뜁니다. 새 댓글만
들어온 경우에는 기존 이슈를 유지한 채 댓글 입력 hash가 달라진 이슈만 새 분석 대상으로
처리합니다. 강제 재분석은 명시적으로 요청할 때만 수행합니다.

## 브리핑과 3시간 예약 일정

KST 3시간 정각에 Manager가 최대 두 분야 병렬 수집·탐지를 진행한다. 모든 수집 종료 후 family를 한 번 등록하고 일곱 분야 분석은 순차 실행한다. 각 READY 글은 즉시 게시하고 분야 종료 뒤 Manager가 실시간 브리핑을 갱신한다. 전체 보고 후 주요 이슈를 편집한다. 예약 시작 지연 허용은 300초이며 이전 주기가 남아 있으면 겹쳐 실행하지 않는다. 회차 전체 165분 예산은 실제 시작부터 적용하며 [시간초과 진단](CYCLE12_TIMEOUT_ANALYSIS.md)에 제한과 종료 사유를 정리했다.

새벽 00–06·아침 06–12·오후 12–18·저녁 18–00시다. 03–06·09–12·15–18·21–00시의 주요 결과는 다음 구간의 06·12·18·00시에 공개하고 다른 구간은 완료 즉시 공개한다. 분야에는 시간대 버튼 없이 실시간 브리핑과 선택 날짜 전체의 최신순 누적 목록을 표시한다. 모든 메뉴 브리핑 편집은 Manager가 담당한다.

`AUTO_ANALYZE_TOPICS`는 수동 `pipeline`의 기본값이며 `schedule`의 분석은 명시적으로 실행한다. `--run-now`는 정규 예약 시각을 바꾸지 않는다. `manager-run`, `manager-status`와 인증된 `/admin`을 제공한다. 같은 3시간 구간 재실행은 건너뛴다. 상세 적용과 운영 예산은 [분야별 Agent 안내](CATEGORY_AGENTS_UPGRADE.md)를 따른다.

## 주요 옵션

```powershell
# 이번 실행에서 GPT 분석 없이 수집과 이슈 탐지만
python -m progcons.cli pipeline --no-analyze

# .env의 AUTO_ANALYZE_TOPICS=false를 기본으로 따르며,
# 이번 실행에서 공개 GPT 분석을 명시적으로 켜려면
python -m progcons.cli pipeline --analyze

# SBERT + HDBSCAN 군집화
python -m progcons.cli pipeline --method embedding

# 분야별 최대 10개 이슈 후보 생성
python -m progcons.cli pipeline --top-k 10

# 분야별 최대 15개 후보 생성
python -m progcons.cli pipeline --top-k 15

# 비용을 제한하기 위해 상위 3개 적격 이슈만 분석
python -m progcons.cli pipeline --limit 3

# 모델·프롬프트 입력이 같아도 강제로 다시 분석
python -m progcons.cli pipeline --force
```

평상시에는 `--force`를 사용하지 않습니다.

`--top-k`는 전체 이슈 수가 아니라 분야별 최대 이슈 후보 수입니다. 기본값은 `.env`의
`TOPICS_PER_CATEGORY=10`입니다. 예를 들어 활성 분야가 7개일 때 `--top-k 10`이면 전체
후보는 최대 70개입니다. 기사 수집량은 `config/sources.yaml`의 source별 `queries`와
`max_items`가 결정합니다.

NAVER `max_items`는 검색어 하나당 수집 목표입니다. 한 요청 최대 100개 제한은 자동
pagination하므로 `max_items: 300`, 검색어 3개라면 중복 제거 전 분야별 최대 900개를
조회합니다. 그러나 댓글 후보 수는 검색량이 아니라 댓글 랭킹 페이지와
`NAVER_COMMENT_CANDIDATE_MAX_ARTICLES`가 결정합니다. 댓글 확인 요청 수는
`NAVER_COMMENT_MAX_ARTICLES_PER_RUN`으로 별도 제한합니다.

댓글 기준을 통과한 후보는 `PUBLISHED_TOPICS_PER_CATEGORY=8`에 따라 분야별 최대 8개만
분석·게시합니다. `--limit 3`은 분야별 제한 이후 전체 적격 후보 중 최대 3개만 처리합니다.
`MIN_COMMENTS_PER_ARTICLE`을 낮춰도 이 분야별 상한은 별도로 유지됩니다. 더 많은 적격 이슈를
분석하려면 기존 `.env`의 `PUBLISHED_TOPICS_PER_CATEGORY`도 함께 늘려야 합니다.
