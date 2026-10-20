# 독립 연구 Topic family 실행 가이드

> `.env.example`의 `RIGHTS_PROFILE=research`는 기존 비공개 수집·분석을 실행합니다. 외부 공개 전에는 [출처별 이용 조건](PORTFOLIO_RIGHTS.md)과 [임시 데이터 보관 정책](DATA_RETENTION.md)을 확인하세요. 가상 데모는 `RIGHTS_PROFILE=portfolio`입니다.


> 기사·댓글을 먼저 충분히 축적한 뒤 cohort를 단계적으로 실행하려면
> [`COLLECT_FIRST_COHORT_WORKFLOW.md`](COLLECT_FIRST_COHORT_WORKFLOW.md)의 운영 순서와
> 일일 체크리스트를 함께 사용한다.

## 연구 완료 기준

완료 목표는 코호트에 등록된 레코드 200개가 아니다. 서로 다른 실제 이슈를 나타내는 Topic
family 가운데, 동일한 연구 judge와 지표 버전으로 `Division Score`, `Severity Score`,
`combined_severity_score`가 모두 산출된 family 200개다. 기존 비율은 호환용 보조 진단값이다.
`scored`와 `one_sided`를 포함한다.

```text
완료 표본 = unique family ∩ Division·Severity·복합 점수 산출 ∩ v4 유효 판정 댓글 기준 충족
           ∩ current metric/judge version
```

`one_sided`는 한쪽 방향 표본이 적다는 해석상의 경고이며, 세 점수가 있으면 완료 수에 포함한다.
코호트의 등록·판정·지표 원본은 PostgreSQL에 저장된다. `data/research-report.json`은
조회 시점에 생성한 파일이며 버전 교체 때 별도로 보존한다.
[누적 데이터 보존 안내](UPGRADE_DATA_PRESERVATION.md)와
[연구 DB 조회 SQL](DATA_INSPECTION.md#연구-코호트family지표)을 참고한다.
Severity가 0이면 표현위험이 판정 표본에서 관측되지 않았다는 **유효한 결과**지만 나눗셈
비율은 정의되지 않는다. 두 원점수와 복합 점수는 보존하고 200개 목표와 세 점수 평균에 포함한다.
`insufficient_sample`, `insufficient_raw_comments`, `analysis_failed`는 완료 수에 포함하지
않는다. 공개 게시 여부와 연구 포함 여부도 독립적이다.

## 연구 실행 구조

공개 이슈 분석은 독자가 볼 기사 요약, 기사별 프레임, Topic 주장, citation 검증과 댓글 분석을
수행한다. 연구 코호트가 필요한 것은 기사별 층화 댓글의 기사 관련도·방향·신뢰도·위험 라벨과 그로부터
계산하는 Division/Severity이므로, 공개용 다단계 workflow를 재사용하면 비용과 시간이 과하다.

연구 workflow는 다음 단계만 수행한다.

1. 연구 family 중복 병합과 대표 Topic 선정
2. 원시 댓글 최소 수 확인
3. 기사별 round-robin 및 인기/일반 혼합 댓글 표본 생성
4. 댓글 전용 `research-comment-judgement-v2` LLM 판정
5. 결정론적 Division/Severity/복합 심각도 v4 계산과 bootstrap 신뢰구간 저장

기사 추출, 중립 종합, 기사 프레임, Topic 주장, citation 검증, 공개 게시 작업은 연구 worker에서
호출하지 않는다. 최대 댓글 300개, batch 30개라면 새 입력의 이론상 상한은 family당 10회
댓글 판정 호출이다. 이미 같은 모델·prompt·입력 hash로 판정한 댓글은 다시 호출하지 않는다.

```mermaid
flowchart TD
    A["수집 · Topic 탐지"] --> B["공개 pipeline"]
    A --> C["Research family 등록"]
    B --> D["기사·프레임·주장·근거 분석"]
    D --> E["READY 게시"]
    C --> F["별도 bounded worker"]
    F --> G["댓글 전용 judge"]
    G --> H["Division · Severity · 복합 점수 v4"]
```

일반 `pipeline`은 연구 family 등록까지만 수행하고 연구 LLM 완료를 기다리지 않는다.
`AUTO_ANALYZE_RESEARCH_TOPICS=true`일 때만 스케줄러가 연구를 별도 job으로 실행한다.

## 스케줄 중첩과 장애 복구

기본 스케줄은 다음과 같다. 시간대는 `FEED_TIMEZONE`을 따른다.

| 시각 | 작업 | 기본 상한 |
|---|---|---|
| KST 00·02·04·06·08·10·12·14·16·18·20·22시 | Manager와 분야별 수집·탐지·공개 분석/게시 | Manager 1개, 분야 프로세스 최대 7개 |
| 6시간마다 20분 | 연구 worker | 2 family, 40분 시작 예산 |

연구 중복 실행은 세 단계로 막는다.

- APScheduler `max_instances=1`, `coalesce=true`: 같은 scheduler 안의 중복 실행 방지
- PostgreSQL advisory lock `progcons-research-worker`: 여러 프로세스의 동시 worker 방지
- `research_analysis_jobs`: family, 입력 hash, 모델, prompt 조합의 영속 선점과 완료 캐시

40분은 강제 종료 시간이 아니라 **새 family 시작 예산**이다. 한 family 분석 도중 40분이
지나면 해당 family와 DB 저장을 끝내고 다음 family를 시작하지 않는다. 기본 배치는 최대 10회
호출이므로 보통 다음 공개 분석 시각 전 종료되며, API 지연으로 프로세스가 죽어도 `running`
job은 기본 120분 뒤 stale 상태로 회수할 수 있다. 이미 다른 worker가 lock을 보유하면 새 실행은
즉시 `skipped`로 끝난다.

```dotenv
RESEARCH_TOPICS_PER_RUN=2
RESEARCH_MAX_RUNTIME_MINUTES=40
RESEARCH_JOB_TIMEOUT_MINUTES=120
RESEARCH_REFRESH_HOURS=6
RESEARCH_SCHEDULE_MINUTE=20
AUTO_ANALYZE_RESEARCH_TOPICS=false
```

운영 초기에는 자동 실행을 끄고 한 family씩 확인한다. 결과와 실제 소요시간을 확인한 뒤에만
`AUTO_ANALYZE_RESEARCH_TOPICS=true`로 전환한다.

## 연구 시작 및 상태 확인

먼저 환경변수를 [환경변수 설명](ENVIRONMENT.md)에 맞춰 설정하고 코호트 상태를 확인한다. `reconcile-research`는 LLM을 호출하지 않는다. `analyze-research`는 호출 비용이 발생하므로 우선 한 family만 실행한다.

```bash
python -m pip install -e ".[dev,embedding]"
python -m progcons.cli reconcile-research
python -m progcons.cli research-family-audit > "data/research-family-audit-$(date -u +%Y%m%dT%H%M%SZ).json"
python -m progcons.cli research-status
python -m progcons.cli analyze-research --limit 1
python -m progcons.cli research-status
python -m progcons.cli research-report > "data/research-report-$(date -u +%Y%m%dT%H%M%SZ).json"
```

Ubuntu에서 긴 연구 분석을 SSH 종료 뒤에도 실행하려면 다음 명령을 사용한다.
`research`는 `analyze-research`를 실행하며, `--limit`·`--force`·`--no-progress`
같은 옵션을 그대로 전달한다. 상세 내용은 [백그라운드 작업 가이드](BACKGROUND_JOBS.md)를 참고한다.

```bash
python -m progcons.cli background start research --limit 5 --progress
python -m progcons.cli background status research
python -m progcons.cli background logs research
python -m progcons.cli background stop research
```

필수 연구 설정은 다음과 같다.

```dotenv
RESEARCH_METRIC_VERSION=division-severity-v4
RESEARCH_SAMPLING_VERSION=comment-rich-articles-v1
RESEARCH_JUDGE_MODEL=gpt-5-mini
RESEARCH_JUDGE_PROMPT_VERSION=research-comment-judgement-v2
RESEARCH_COMMENT_BATCH_SIZE=30
RESEARCH_MIN_RAW_COMMENTS=150
RESEARCH_MIN_RELEVANT_COMMENTS=100
RESEARCH_MIN_ORIENTATION_COMMENTS=20
RESEARCH_CONFIDENCE_THRESHOLD=0.60
RESEARCH_BOOTSTRAP_SAMPLES=1000
RESEARCH_COHORT_TARGET=200
```

기존 `.env`에 v3 지표 또는 v1 judge가 남아 있다면 v4 연구 계산은 실행을 거부한다.
연구를 시작하기 전에 실제로 읽히는 두 버전만 확인한다(비밀키는 출력하지 않음).

```bash
python -c "from progcons.config import Settings; s=Settings(); print(s.research_metric_version, s.research_judge_prompt_version)"
```

`division-severity-v4 research-comment-judgement-v2`가 아니라면 `.env` 또는 우선 적용되는
OS 환경변수를 수정한다. 테스트는 자체적으로 v4/v2를 지정하므로 서버의 연구 설정이
구버전이어도 지표 단위 테스트는 동일하게 동작한다.

서로 다른 metric·sampling version을 한 연구 표본에 섞으면 점수 비교 가능성이 깨진다.
현재 `division-severity-v4`의 `scored`와 `one_sided` 중 세 점수가 있는 대표 Topic을
200건 목표와 세 점수 평균에 포함한다. Severity 0도 유효하다. 과거 정책에서
`one_sided`의 Division이 NULL인 경우 아래 명령으로
저장된 판정을 재계산한다.

## 비용 발생 전 중복 제거

`reconcile-research`는 LLM을 호출하지 않는다. 코호트 전체를 다음 순서로 재검토한다.

1. 공유 기사 ID가 있으면 카테고리가 달라도 같은 family로 병합한다.
2. 공유 기사가 없으면 설정된 시간창 안에서 Topic label, keywords, 기사 제목의 문자 TF-IDF
   유사도를 비교한다.
3. 교차 카테고리 후보에는 더 엄격한 기준을 적용한다.
4. 임계값 바로 아래 쌍은 `borderline_pairs`로 출력한다.

```dotenv
RESEARCH_FAMILY_DEDUP_VERSION=research-family-v3
RESEARCH_FAMILY_SIMILARITY_THRESHOLD=0.82
RESEARCH_FAMILY_REVIEW_THRESHOLD=0.72
RESEARCH_FAMILY_CROSS_CATEGORY_SIMILARITY_THRESHOLD=0.90
RESEARCH_FAMILY_WINDOW_HOURS=168
```

임계값을 낮추면 다른 사건의 오병합이 늘고, 높이면 같은 사건의 후속 보도가 별도 family로
남는다. `research-family-audit` 결과를 본 분석 전에 검토하는 것이 좋다.

한 family의 대표 Topic은 다음 순서로 선택한다.

1. 현재 지표 버전에서 세 점수가 모두 있는지 (`scored` 또는 `one_sided`)
2. 원시 댓글 최소 기준을 충족하는지
3. 언론사 수
4. 기사 수
5. 원시 댓글 수
6. 이슈 점수

분석 후보는 카테고리별 round-robin으로 선택하므로 한 분야가 순서를 독점하지 않는다. 같은
family의 모든 snapshot을 반복 분석하지 않는다. Decision Ledger는 댓글 부족·단일 관점·분석
실패도 사유별 TTL로 보존해 같은 입력을 너무 자주 재검사하지 않는다. 연구의 `one_sided`는
완료된 측정값이므로 재시도 보류로 기록하지 않는다.

## 연구 댓글 표본과 판정

적격성 검사와 실제 GPT 분석은 모두 댓글 수가 많은 기사 최대 6개를 먼저 선택한다. 따라서
Topic 전체 댓글은 충분하지만 최신 기사에 댓글이 없어 분석 입력이 0개가 되는 불일치가 없다.
선택한 기사에서는 기사별 round-robin으로 수를 배분하고, 각 기사 안에서 인기 댓글과 안정적인
hash 기반 일반 댓글을 혼합한다.

```dotenv
MAX_COMMENTS_SENT_TO_GPT_PER_TOPIC=300
RESEARCH_COMMENT_BATCH_SIZE=30
RESEARCH_MIN_RAW_COMMENTS=150
RESEARCH_MIN_RELEVANT_COMMENTS=100
RESEARCH_COMMENT_ENGAGEMENT_FRACTION=0.50
```

선택된 최대 6개 기사에서 GPT 입력 상한을 적용한 원시 댓글이 150개 미만이면 LLM을 호출하지
않는다. 판정 후 기사 관련도 값과 신뢰도 조건을 갖춘 댓글이 100개 이상이어야 지표를 계산한다. 기사 논점 밖 댓글도 포함한다. `0.50`은
인기 댓글 50%, 결정론적 일반 댓글 50%를 뜻한다. 원시 댓글 기준은 유효 댓글 기준보다 작게
설정할 수 없다. 빈 표본은 research job의 `completed`로 기록하지 않는다.

연구 judge는 댓글과 해당 기사 본문 앞 6,000자 또는 요약을 받는다. 본문·요약이 없는 기사는 제외한다. 기사 관련도와 이슈 관련도, 진보/보수/
중립 방향, confidence, 대상·입장·theme, 모욕·집단공격·위협 수준을 구조화해 반환한다.

## 상태와 진행률

| family 상태 | 세 점수 200개에 포함 | 의미 |
|---|---:|---|
| `pending_analysis` | 아니요 | 대표 Topic 판정 대기 |
| `insufficient_raw_comments` | 아니요 | LLM 호출 전 원시 댓글 미달 |
| `scored` | 세 점수가 있으면 예 | 두 원점수와 복합 점수가 산출됨 |
| `one_sided` | 세 점수가 있으면 예 | 한쪽 방향 표본이 최소치 미달. 방향별 수와 함께 해석 |
| `insufficient_sample` | 아니요 | 기사 관련도 판정·신뢰도 필터 후 유효 댓글 미달 |
| `analysis_failed` | 아니요 | API·파싱·검증 오류, TTL 뒤 재시도 |

| job 상태 | 의미 |
|---|---|
| `queued` | 선점 전 작업 |
| `running` | worker가 입력 hash를 선점함 |
| `completed` | 댓글 판정과 지표 계산 완료 |
| `failed` | 오류와 시도를 보존함 |

```bash
python -m progcons.cli research-status
```

핵심 값은 `target_scored_families`, `scored_families`, `remaining_scored_families`,
`mean_division_score`, `median_division_score`, `mean_severity_score`, `mean_combined_severity_score`, `mean_combined_severity_ci`,
`median_severity_score`, `scored_status_counts`,
`research_job_status_counts`, `research_judge_model`, `research_judge_prompt_version`다.
`ratio_families`, `mean_division_severity_ratio`, `zero_severity_families`는 보조 진단값이다.
`total_records`와 `unique_families`는 수집·중복 제거 진단용이며 완료 수가 아니다.
`research-report`는 각 family의 대표 Topic, 이슈명, 상태, 방향별 유효 댓글 수, 두 원점수,
신뢰구간, 복합 심각도 점수·신뢰구간·기사 논점 이탈 성분, 보조 `division_severity_ratio`, 해석 구간 및 평균 포함 여부를 출력한다. `--limit`는 표시 행만
줄이고 평균의 분모는 바꾸지 않는다.

### 특정 Topic의 저장된 연구 결과 조회 (Windows PowerShell)

다음은 대표 Topic ID `1003`의 family 결과를 조회한다. `research-report`는 현재 CLI에서
ASCII JSON을 출력하므로 Windows `cp949` 콘솔에서도 특수문자 인코딩 오류 없이 파이프할 수
있다. `ConvertFrom-Json`이 제목의 한글과 특수문자를 다시 복원한다.

```powershell
python -m progcons.cli research-report |
  ConvertFrom-Json |
  Select-Object -ExpandProperty families |
  Where-Object { $_.representative_topic_id -eq 1003 } |
  ConvertTo-Json -Depth 10
```

`--limit`를 붙이면 원하는 ID의 family가 출력 범위 밖일 수 있으므로 생략한다. Topic이
다른 Topic과 동일 family로 병합되어 대표가 아니라면 `research-family-audit`에서 해당 ID의
family와 `representative_topic_id`를 먼저 찾는다. 이 조회는 LLM 호출과 지표 재계산을 하지
않는다. `compute-research-metric <topic_id>`는 기존 판정으로 지표를 **재계산·저장**하는
별도 명령이다.

### 현재 judge v2 판정의 NULL 점수 보정

현재 `analyze-research`는 새 family를 시작하기 전에 현재 버전에서 저장된 대표 Topic의
`one_sided`/Division NULL을 검사한다. 현재 연구 표본의 **모든 댓글 v2 판정**과 맥락 hash가
일치할 때만 Division과 신뢰구간을 다시 계산한다. 이 단계는 LLM을 호출하지 않고 새 분석의
`--limit`에도 포함되지 않는다. 실행 JSON의 `metric_repair.repaired_topic_ids`와
`skipped_topic_ids`에서 결과를 확인한다. 새 분석의 **각 family**에서도 댓글 판정 직후
세 점수를 검사한다. 유효 표본인데 NULL이면 같은 댓글 판정과 맥락으로 즉시 한 번 재계산하고
`metric_recomputed_topic_ids`에 ID를 남긴다. 재계산해도 NULL이면 해당 job을 실패로 처리하며
나머지 family는 계속 처리한다. `insufficient_sample`의 NULL은 표본 부족이므로 재계산하지 않는다.
보정 뒤 세 점수 목표 200건의 남은 수를 다시 계산한다. **v1 judge 기록에는
`article_relevance`가 없으므로 이 명령으로 v4를 복구할 수 없다.** 먼저 새 판정을 실행한다.

새 분석 없이 누락된 지표만 한꺼번에 보정하려면 다음 명령을 사용한다.

```powershell
python -m progcons.cli repair-research-metrics
python -m progcons.cli research-status
```

표본 또는 맥락이 달라 누락된 판정이 있다면 `skipped_topic_ids`에 이유를 남기고 부분
점수를 저장하지 않는다. 필요한 댓글 판정을 완료한 뒤 다시 실행한다. 특정 Topic 하나만
재계산할 때는 `python -m progcons.cli compute-research-metric 1003`을 사용한다.

### NULL과 0의 구분

Division·Severity·복합 점수 중 하나가 `NULL`이면 현재 완료 표본과 평균에서 제외한다.
현재 v2 판정이 모두 있는 `one_sided`의 `division_score=NULL`은 아래 명령으로 재계산한 뒤 포함한다. 반면 계산된
`division_score=0`이고 Severity > 0이면 비율 0이며 평균 분모 1건으로 포함한다. 0을 제외하면 분열도가 낮은
이슈를 체계적으로 제거해 평균이 높아질 수 있다. `one_sided`가 반드시 0점인 것은 아니다.
한쪽에 소수 댓글이 있으면 균형·주제 분리 성분에 따라 양수도 가능하다. 방향별 표본 수를 함께 보고
해석하고, 필요하면 200건 전체 평균과 별도로 `scored`만의 보조 평균을 보고한다.

### 연구 목적과 복합 심각도 점수(v4)

이 연구는 서로 다른 이슈 family 200개에서 **기사 댓글이 기사 논점 밖의 정치적 논점으로 이동하는 양상, 진영 간 쟁점 분리, 공격적 표현**을 측정한다. 제품 사용 전후의 갈등 완화 실험과 구별한다. 수식, 표본 규칙, 가중치, 해석 한계는 [지표 정의](DIVISION_SEVERITY_SCORE.md)를 따른다.

`P = Q(0.60B+0.40S)`는 기존의 진영·주제 분리 성분, `O`는 기사 밖 정치적 논점으로 이동한 가중 비율이다. `Division=100[P+(1-P)O]`, `Severity=100[0.70×평균위험+0.30×90분위위험]`, **복합 심각도 `C=Division×Severity/100`**으로 계산한다. 기사 이탈 전체 비율 및 같은 댓글의 이탈·공격성 겹침도 별도 성분으로 보고한다. `C`는 외부에서 검증된 위험 확률이 아니라 버전 고정 탐색 점수다.

기존 `Division/Severity`(DER)는 분모가 0이면 정의되지 않고 분모가 작으면 커진다. CLI의 호환용 진단 출력으로 남기지만 심각도 점수, 200개 연구의 주요 평균, 갈등 경계로 사용하지 않는다. Severity 0은 유효 결과이며 `C=0`이다. `one_sided`도 두 점수와 `C`가 있으면 포함하고 경고를 함께 표시한다.

v1 judge 판정은 기사 관련도가 없으므로 v4 점수로 단순 재계산할 수 없다. `.env`에서 새 judge/metric 버전을 설정한 뒤 `analyze-research`를 재실행한다. 기존 v3 결과와 평균을 섞지 않으며, 현재 버전의 완료 수가 다시 0부터 시작할 수 있다.
이번 변경은 PostgreSQL 테이블을 바꾸지 않는다. 새 판정 필드는 `comment_analyses.result_json`,
복합 점수는 `topic_polarization_metrics.components_json`에 들어간다. 따라서 기존 연구
테이블이 있다면 DDL 적용 없이 새 버전 결과를 저장한다. 현재 DB의 테이블 존재와 컬럼은
[데이터 조회 가이드](DATA_INSPECTION.md#기존-postgresql과-코드의-테이블-확인)에서 확인한다.
연구를 한 번도 실행하지 않았더라도 구버전 DB에 연구 테이블이 없을 수 있으므로
`python -m progcons.cli db-info`와 위 가이드의 조회 SQL로 먼저 확인한다. 테이블이
없으면 새 코드의 `python -m progcons.cli init-db`로 누락 테이블을 만든다.
`create_all`은 기존 테이블의 컬럼을 바꾸는 마이그레이션은 수행하지 않으므로, 구버전
테이블의 컬럼 자체가 다르면 백업 후 스키마 차이를 별도로 검토해야 한다.

## 점수 기준과 재계산

- 유효 판정 댓글: `article_relevance` 존재, `confidence >= 0.60`; 기사 관련도 0.65 미만도 포함
- 세 점수 최소: 유효 댓글 100개. 진보·보수 각각 20개 미만이면 `one_sided` 경고
- Severity 최소: 유효 댓글 100개
- 가중치: 신뢰도 × 1~2 범위의 제한된 참여도
- 신뢰구간: 기사별 층을 유지한 bootstrap 1,000회

v2 judge의 기사 관련도 판정이 이미 저장된 경우에만 지표 재계산에 LLM을 호출하지 않는다. v1 기록은 재판정이 필요하다.

```bash
python -m progcons.cli compute-research-metric 56
python -m progcons.cli research-status
python -m progcons.cli research-report --limit 10
```

`--force`는 같은 입력 hash의 완료 캐시와 목표 완료 gate를 의도적으로 우회하므로 일상
스케줄에서는 사용하지 않는다.

현재 judge v2 실행에서 `one_sided`로 저장되고 Division이 NULL인 대표 Topic은
`repair-research-metrics`로 일괄 보정하거나 `compute-research-metric <topic_id>`로
재계산한다. **v2** 댓글별 LLM 판정 결과를 재사용하며 API를 호출하지 않는다. 특정 Topic ID는
이전 실행 결과의 `completed`에서 확인할 수 있다.
