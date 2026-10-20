# 수집 우선 Research Cohort 운영 가이드

> `.env.example`의 `RIGHTS_PROFILE=research`는 기존 비공개 수집·분석을 실행합니다. 외부 공개 전에는 [출처별 이용 조건](PORTFOLIO_RIGHTS.md)과 [임시 데이터 보관 정책](DATA_RETENTION.md)을 확인하세요. 가상 데모는 `RIGHTS_PROFILE=portfolio`입니다.


## 핵심 원칙

연구 LLM을 기사 수집과 동시에 계속 실행할 필요는 없다. 먼저 NAVER·Daum·Google News의
기사와 NAVER 댓글을 축적하고, Topic을 연구 family에 등록·중복 병합한 뒤 적격 family만
작은 batch로 판정하는 편이 비용과 운영 안정성에 유리하다.

```text
수집·댓글 축적
→ Topic 탐지·cohort 등록
→ LLM 없는 family 중복 정리
→ eligible family 확인
→ 1개 검증
→ 2~5개씩 연구 판정
→ 두 원점수가 정의된 독립 family 200개까지 반복
```

여기서 “많이 수집했다”의 기준은 기사 수나 `total_records`가 아니다.
`RESEARCH_MIN_RAW_COMMENTS`를 충족한 중복 없는 `eligible_families` 수가 핵심이다.

## 운영 모드 선택

### A. 연구 표본 축적 우선

공개 화면을 갱신할 필요가 없고 연구 코호트만 모으는 기간에는 예약 스케줄러 대신
수동 `pipeline --no-analyze`를 실행한다. 이 명령은 기사·댓글 수집, Topic 탐지,
cohort 등록과 결정론적 중복 제거까지만 수행한다.

```dotenv
AUTO_ANALYZE_TOPICS=false
AUTO_ANALYZE_RESEARCH_TOPICS=false
```

이 모드는 축적 기간의 OpenAI 호출을 최소화한다. 단, 운영자가 직접 실행하는
`analyze-research`에는 `OPENAI_API_KEY`가 필요하다.

```bash
python -m progcons.cli pipeline --no-analyze
```

`schedule`은 별도의 02:00 공개 분석 예약을 항상 등록하므로 연구 전용 수집
모드에서는 사용하지 않는다.

### B. 공개 서비스 유지 + 연구 표본 축적

공개 피드는 계속 갱신하되 연구 판정만 나중으로 미룬다.

```dotenv
AUTO_ANALYZE_TOPICS=false
AUTO_ANALYZE_RESEARCH_TOPICS=false
```

공개용 기사·프레임·주장 분석 비용은 계속 발생하지만 연구 worker 비용은 발생하지 않는다.
공개 분석에서 나온 댓글 판정과 연구용 `research-comment-judgement-v2` 판정은 연구 버전
일관성을 위해 별도로 저장한다.

## 1단계: 수집과 등록을 계속 실행

```powershell
python -m progcons.cli schedule --run-now
```

0.16.26의 기본 `schedule`은 KST 2시간 정각에 Manager와 7개 분야 Agent의 수집·Topic 탐지·
cohort 등록·공개 분석·게시를 실행한다. `--run-now`는 그 전체 주기를 즉시 실행한다.
터미널을 닫거나
프로세스를 종료하면 scheduler도 멈춘다.

하루에 한 번 몰아서 실행하는 것보다 정기 수집하는 편이 기사와 댓글의 초기 반응 구간을
놓칠 가능성이 낮다. 다만 연구 분석을 시작할 시점은 “24시간 경과”처럼 고정하지 말고 아래
상태값으로 결정한다. 초기에는 1~3일 정도 축적 후 상태를 확인하고, 이후에는 매일 확인하는
방식이 실용적이다.

연구 코호트는 실행 때마다 DB에 누적된다. Topic 탐지의 최근 기사 조회창이 지나더라도 이미
등록된 과거 family가 사라지지는 않는다.

## 2단계: LLM 호출 없이 정리하고 상태 확인

```powershell
python -m progcons.cli reconcile-research
python -m progcons.cli research-family-audit > data/research-family-audit.json
python -m progcons.cli research-status
```

`reconcile-research`와 `research-family-audit`은 OpenAI API를 호출하지 않는다. 공유 기사,
시간창, 제목·키워드·기사 제목 유사도를 이용해 NAVER·Daum·Google에서 반복 발견된 사건을
같은 family로 병합한다.

상태값은 다음처럼 해석한다.

| 값 | 의미 | 연구 시작 판단에 사용 |
|---|---|---:|
| `total_records` | snapshot마다 등록된 원본 Topic 수 | 아니요 |
| `unique_families` | 중복 병합 후 독립 이슈 수 | 보조 지표 |
| `eligible_families` | 원시 댓글 최소 기준을 충족한 family 수 | 예 |
| `pending_analysis` | 현재 judge의 판정을 기다리는 family | 예 |
| `scored_families` | 현재 v4에서 Division·Severity·복합 점수가 계산된 family | 최종 완료 수 |
| `remaining_scored_families` | 세 점수 200개 목표까지 남은 수 | 예 |
| `ratio_families` | Severity > 0으로 DER이 계산된 family | 보조 진단 |
| `mean_combined_severity_score` | 완료 family의 복합 심각도 평균(0~100) | 탐색적 결과 |
| `mean_combined_severity_ci` | 독립 family 재표집 1,000회의 평균 95% 구간; 2건 미만이면 NULL | 불확실성 |
| `one_sided` | 한쪽 방향 표본이 부족한 family | 세 점수가 있으면 완료 수에 포함, 경고 표시 |
| `insufficient_sample` | 기사 관련도 값과 신뢰도 판정이 있는 댓글이 100개 미만인 family | 완료 수에 제외 |

예를 들어 `total_records=300`이어도 중복 병합 후 `eligible_families=18`이면 지금 분석할 수
있는 연구 표본은 최대 18개다. 반대로 게시된 이슈가 적어도 연구 family는 게시 여부와
독립적으로 누적될 수 있다.

## 3단계: 한 family로 정확도와 비용 확인

```powershell
python -m progcons.cli analyze-research --limit 1
python -m progcons.cli research-status
python -m progcons.cli research-report --limit 1
```

첫 실행 후 다음을 확인한다.

- `failed`가 비어 있는지
- `api_batches`가 예상 범위인지
- family 상태가 `scored`, `one_sided`, `insufficient_sample` 중 무엇인지
- `research_job_status_counts.completed`가 증가했는지
- 댓글 방향과 위험 라벨이 실제 댓글 의미에 맞는지 표본 검토
- `metric.combined_severity_score`, `off_topic_political_share`, `off_topic_hostile_share`, `n_article_relevant`와 해당 댓글의 기사 원문을 대조

기본값은 최대 댓글 300개, batch 30개이므로 완전히 새로운 family의 이론상 최대 호출 수는
10회다. 실제 호출 수는 다음과 같이 예상할 수 있다.

```text
family 호출 수 ≈ ceil(캐시되지 않은 선택 댓글 수 / RESEARCH_COMMENT_BATCH_SIZE)
```

같은 연구 맥락과 댓글 판정은 캐시하므로 실패 후 재시도나 지표 재계산이 항상 전체 호출을
반복하는 것은 아니다.

## 4단계: 작은 batch로 확대

한 건 결과가 정상이면 2~5 family씩 처리한다.

```powershell
python -m progcons.cli analyze-research --limit 2
python -m progcons.cli research-status

python -m progcons.cli analyze-research --limit 5
python -m progcons.cli research-status
```

`--limit 5`는 시작 가능한 최대 family 수다. `RESEARCH_MAX_RUNTIME_MINUTES=40`에 도달하면
현재 family를 안전하게 저장한 뒤 다음 family를 시작하지 않으므로 실제 완료 수는 더 작을 수
있다. 중간에 프로세스가 종료돼도 완료된 comment cache와 job 상태는 보존되며 stale job은
기본 120분 뒤 회수된다.

200개가 모두 모일 때까지 분석을 전혀 하지 않고 기다릴 필요는 없다. 다음 이유로 여러 차수로
나누는 편이 낫다.

- 초기에 prompt 품질과 방향 라벨 오류를 발견할 수 있다.
- `one_sided`와 `insufficient_sample` 탈락률을 측정할 수 있다.
- 실제 family당 토큰과 시간을 바탕으로 남은 예산을 예측할 수 있다.
- 오류가 있어도 이미 완료된 작은 batch만 점검하면 된다.

## 5단계: 검증 후 자동 연구 실행

수동 batch의 품질과 비용이 안정적이면 자동 worker를 켠다.

```dotenv
RESEARCH_TOPICS_PER_RUN=2
RESEARCH_MAX_RUNTIME_MINUTES=40
RESEARCH_JOB_TIMEOUT_MINUTES=120
RESEARCH_REFRESH_HOURS=6
RESEARCH_SCHEDULE_MINUTE=20
AUTO_ANALYZE_RESEARCH_TOPICS=true
```

기본 설정은 6시간마다 최대 2 family이므로 이론상 하루 최대 8 family를 시작한다. 모든
family에서 세 점수가 산출된다는 가정에서도 200개에는 약 25일이 필요하다. 실제로는
유효 댓글 부족, API 실패가 있으므로 더 오래 걸린다. 연구 기한이 짧다면 수동 batch를 함께
사용하되, 동시 실행은 worker lock과 job 선점이 막는다.

## 표본 수 계획 팁

`eligible_families=200`이 곧 `scored_families=200`을 뜻하지 않는다. LLM 판정 후 유효 댓글
부족 등으로 세 점수를 계산할 수 없으므로 200개보다 많은 적격 family가 필요할 수 있다.
Severity 0은 유효한 관측으로 포함한다. 한쪽 방향 부족은 `one_sided`로 표시하며 두 점수가 있으면 포함한다.
필요 후보 수는 고정 비율로 가정하지 말고 초기 batch의 실측 완료율로 계산한다.

```text
실측 점수 전환율 = 새 scored family / 판정 완료 family
예상 추가 판정 수 = remaining_scored_families / 실측 점수 전환율
```

예를 들어 20개를 판정해 15개에서 세 점수가 정의되면 전환율은 0.75다. 목표까지 150개가 남았다면
약 200개의 추가 적격 family 판정이 필요하다고 계획할 수 있다. 초기 표본이 작을 때는 이
추정치의 변동이 크므로 20~30개 이상 처리한 뒤 예산 계획에 사용하는 것이 안전하다.

## 피해야 할 운영 방식

- `total_records`가 200이라는 이유로 바로 본 분석을 시작하지 않는다.
- 목표를 빨리 채우려고 `RESEARCH_MIN_RAW_COMMENTS`를 근거 없이 낮추지 않는다.
- 첫 실행부터 `--limit 50`이나 `--force`를 사용하지 않는다.
- `division-severity-v1`, v2, v3 결과를 v4 완료 수와 합치지 않는다. 기존 v1 judge 판정은 기사 관련도가 없어 v4로 단순 재계산할 수 없다.
- `research-family-audit`의 경계 중복 후보를 무시한 채 200개 독립 표본이라고 단정하지 않는다.
- scheduler 프로세스를 여러 터미널에서 불필요하게 중복 실행하지 않는다.

## 매일 확인할 체크리스트

```powershell
python -m progcons.cli research-status
python -m progcons.cli decision-status
```

- `unique_families`가 증가하는가
- `eligible_families`가 지나치게 낮지 않은가
- `merged_duplicate_records`가 비정상적으로 급증하지 않는가
- `research_job_status_counts.running`이 120분 이상 그대로 남지 않는가
- `failed` 또는 `analysis_failed`가 반복되는 family가 있는가
- 현재 judge와 metric version이 각각
  `research-comment-judgement-v2`, `division-severity-v4`인가

운영 설정을 변경하기 전에는 DB를 백업하고, 변경 이유와 날짜를 연구 기록에 남긴다. 특히
prompt, judge model, relevance/confidence 기준, 최소 댓글 수, family 중복 임계값을 바꾸면
200개 표본의 비교 가능성에 영향을 줄 수 있다.
