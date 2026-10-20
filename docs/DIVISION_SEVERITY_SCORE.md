# 연구 cohort: 댓글 논점 이탈·분열·공격성 지표

## 연구 질문과 단위

서로 다른 **이슈 family 200개**를 관측한다. 각 family에서 수집한 기사와 그 기사에 달린 댓글을 짝지어, (1) 기사 논점에서 다른 정치적 논점으로 이동한 정도, (2) 진영 간 참여·논점 분리, (3) 공격적 표현을 측정한다. 토픽별 Division, Severity, 두 현상이 함께 큰 정도를 나타내는 복합 점수와 불확실성을 보고한다. 이 수치는 수집·표본 추출된 댓글의 기술 통계이며 전체 여론이나 제품의 갈등 완화 효과를 입증하지 않는다.

## 입력과 표본

- 독립 family마다 대표 Topic의 최대 6기사에서 최대 300댓글을 기사별 round-robin, 인기/일반 혼합 방식으로 추출한다. 기사의 본문 또는 요약이 있는 기사만 연구 대상으로 삼는다. 제목만으로 댓글의 기사 논점 이탈을 판정하지 않는다.
- 댓글 judge v2는 각 댓글의 `article_id`에 연결된 기사 본문 앞 6,000자(또는 요약), 이슈 제목·키워드를 받는다. 긴 본문의 뒷부분은 판정에 반영되지 않을 수 있으므로 원문 범위가 중요하다.
- 댓글마다 `article_relevance`(0~1), 별도의 `issue_relevance`, 정치적 `orientation`, 판단 `confidence`, 쟁점 `theme`, 적대·개인 모욕·집단공격·위협(각 0~3)을 판정한다. 기사와 관련이 낮더라도 정치 방향과 공격성은 판정한다.
- `confidence >= RESEARCH_CONFIDENCE_THRESHOLD`이고 `article_relevance`가 있는 댓글을 계산한다. 기본 최소 100개다. 기존 DB/API 필드명 `n_relevant`와 설정 `RESEARCH_MIN_RELEVANT_COMMENTS`는 호환성을 위해 유지하지만 **v4에서는 기사 관련 댓글 수가 아니라 유효 판정 댓글 수**다. `n_article_relevant`는 기사 관련도 0.65 이상인 댓글 수를 별도로 표시한다. 한쪽 정치 방향이 기본 20개 미만이면 `one_sided` 경고를 붙인다.
- 판단 가능한 댓글이 100개 미만이면 점수는 NULL이다. 기사와 무관한 댓글을 유효 표본에서 제거하면 연구 현상을 누락하므로 `article_relevance`로 사전 필터링하지 않는다.

## 토픽 점수(v4)

댓글 `i`의 가중치 `w_i = confidence_i × (1 + normalized_log_engagement_i)`, 뒤의 괄호는 1~2다. `a_i = article_relevance_i`, `r_i`는 댓글 공격성 위험(0~1), `p_i`는 진보 또는 보수 방향이면 1이다. 불명확/중립 댓글도 분모와 Severity에 포함한다.

```text
Q = (W_progressive + W_conservative) / W_all
B = 4 W_progressive W_conservative / (W_progressive + W_conservative)^2
S = JSD(progressive_theme, conservative_theme) / log(2)
P = Q × (0.60 B + 0.40 S)
O = Σ_i w_i p_i (1 - a_i) / Σ_i w_i
Division D = 100 × [P + (1 - P) O]

r_i = min(1, max(0.25 hostility_i/3 + 0.20 insult_i/3
                  + 0.25 group_attack_i/3 + 0.30 threat_i/3,
                  0.90 threat_i/3))
Severity S_v = 100 × [0.70 weighted_mean(r_i) + 0.30 weighted_p90(r_i)]
Combined C = D × S_v / 100
```

`P`는 양 진영의 참여와 그들이 말하는 쟁점의 분리, `O`는 기사 밖 정치적 논점으로의 이동이다. `D`의 결합은 0~100에서 각 성분이 커질 때 감소하지 않고 둘 다 1이어도 100을 넘지 않는다. `Severity`는 기사 관련성이나 정치 방향으로 걸러내지 않은 유효 판정 댓글 전체에서 계산한다. `C`는 0~100이며 한쪽이 0이면 0이다. 예를 들어 `(D,S_v)=(80,80)`이면 `C=64`, `(80,2)`이면 `C=1.6`이다. 기존 `D/S_v`는 작은 Severity에서 발산하므로 심각도 점수가 아니며, 호환용 보조 출력으로만 남긴다.

`O_all = Σw_i(1-a_i)/Σw_i`와 `O_hostile = Σw_i(1-a_i)r_i/Σw_i`를 함께 보고한다. 앞의 값은 정치 방향을 알 수 없는 기사 이탈도 포함하며, 뒤의 값은 **같은 댓글에서** 논점 이탈과 공격성이 겹치는지를 보여준다. 토픽 수준의 `C`만으로 동일 댓글의 두 현상이 겹친다고 주장하지 않는다.

## 통계 보고와 해석

- 각 토픽의 세 점수와 `P`, `O`, `O_all`, `O_hostile`, 표본 수, 기사/요약 입력 범위, 상태를 함께 본다. 기사별 층을 유지한 bootstrap(기본 1,000회)으로 세 점수의 토픽 내부 95% 구간을 구한다.
- `research-report`는 family당 대표 토픽 한 건만 싣는다. `research-status`의 평균 복합 점수와 95% 구간은 **독립 family를 재표집**한 1,000회 bootstrap이다(2 family 이상일 때만 구간 산출). 200개 완료 시 중앙값, 사분위와 분야별 분포도 보고하고 사람 판정 표본으로 기사 관련성·정치 방향·공격성 라벨을 검증해야 한다.
- 가중치와 곱셈식은 사전에 고정한 **탐색적 지표 정의**다. 0~100은 측정 척도이며 외부에서 검증된 위험 확률이나 임상적 경계가 아니다. `C`가 크다는 사실은 수집 표본에서 두 구성 점수가 함께 높다는 뜻이고, 정치적 극단주의나 실제 사회 갈등의 원인·규모를 증명하지 않는다.
- v3 데이터는 v4와 정의가 달라 평균에 섞지 않는다. `RESEARCH_JUDGE_PROMPT_VERSION=research-comment-judgement-v2`와 `RESEARCH_METRIC_VERSION=division-severity-v4`로 새 판정을 실행해야 한다. v1 댓글 판정에는 `article_relevance`가 없어서 **점수 재계산만으로 v4를 만들 수 없다**. `analyze-research`를 다시 실행하며, 기존 v3 기록은 감사용으로 보존한다.

실행 및 상태/보고 명령은 [RESEARCH_COHORT.md](RESEARCH_COHORT.md)에 있다.
