# ProgCons 효용 평가 v2 실행 런북

상태: 개발 단계 실행 준비. 새 미관측 확증 표본에 적용하기 전, 아래 잠금 항목을 충족하고 파일 hash를 기록해야 한다. 이전 20/47건, C28, C34, C44 자료를 새 확증으로 재분류하지 않는다.

## 1. 평가 질문과 주 estimand

주 질문: 이슈 하나에 대해 실제 독자가 **기사 한 편+그 댓글(A1)**을 읽을 때보다, 같은 이슈의 여러 기사·주장·댓글을 종합한 **ProgCons(P)**를 사용할 때 사전 고정된 이슈 판단 과제를 더 정확히 수행하는가?

- `A1_j`: 무작위/사전 고정된 한 기사 `j`와 그 기사에서 사용할 수 있는 댓글·실제 페이지 경계. 기사별 결과를 각각 보고한다.
- `A1_i`: 이슈 `i`의 적격 기사별 A1 성과를 사전 고정한 표집 가중치로 평균한 이슈 조건. 독자 이용분포를 모르면 적격 기사 동일가중은 “기사 평균” estimand이지 실제 사용자 분포 추정치가 아니다.
- `A2_jk`: 두 기사와 각각의 댓글. A1과 합치지 않는 보조 estimand다.
- `P_i`: 해당 이슈의 실제 ProgCons 화면 하나. 반복된 기사별 짝은 하나의 P 출력에 묶고 독립 출력 수를 늘리지 않는다.
- 전체 자료를 펼쳐 주는 일반 목록은 `DISCOVERY_DIAGNOSTIC`으로만 둔다. 주 A1 조건으로 쓰지 않는다.

사용자 성과는 각 참가자가 한 조건에 무작위 배정되는 between-subject 설계를 기본으로 한다. 동일 이슈 재노출을 막거나, 꼭 반복해야 하면 조건/이슈/순서와 기억 carry-over 처리 방식을 사전 고정한다. 같은 참가자·이슈·ProgCons 출력의 행을 독립 표본으로 세지 않는다.

## 2. 점수 정의와 70% 판정

사전 등록된 6개 영역(이슈 범위, 근거 구분, 관점·주장, 댓글 이유/대표성, 키워드 문맥, 그래프 관계)을 각각 동결된 과제 문항의 정확·근거 적합 점수 평균으로 계산한다. 열린 답변은 조건을 모르는 2인이 독립 채점하고, 원판정·불일치·adjudication을 보존한다. 영역 점수는 0–1로 정규화하고, `U_condition = 6개 영역의 동일가중 평균`을 사용자 성과의 1차 점수로 둔다. 무응답·미완료 규칙은 자료 전에 고정한다. 시간은 별도 결과로 낸다.

주 상대 개선 추정은 `R = (U_P - U_A1_i) / U_A1_i × 100%`이며 `U_A1_i=0`이면 `R=null`, 절대 차이만 보고한다. A2는 별도 계산한다.

사용자가 원하는 “최소 70% 개선”을 강한 확증 주장으로 판정할 때는 `R`의 사전 지정 신뢰구간 **하한도 70% 이상**이어야 한다. 점 추정치가 70% 이상이나 구간 하한이 70% 미만이면 “관측 점 추정치는 70% 이상, 최소 70% 확증은 미달/불확실”로 구분한다. 참가자 성과 없이 화면 원자 recall만 70% 올라가면 이 판정을 만족하지 않는다.

70% 점수 기준과 무관하게 다음 공동 가드레일을 모두 확인한다.

1. 중요 사실·조건·귀속의 반전/날조와 source 없는 주장: 사전 고정한 중대 오류 기준 위반 시 실패.
2. To-Be에서 As-Is의 핵심 정상 사실·주장·근거·조건을 잘못 삭제/반전하지 않을 것. 중요도 `critical` 원자의 누락/반전 허용치를 결과 전에 잠근다.
3. 유효한 댓글 이유·조건·소수 관점 접근률을 공격 접기와 별도 보고하고, 낮아지면 공격 노출 감소로 상쇄하지 않는다.
4. 분석 coverage와 화면 표시 가능 분모를 분리한다. `미수집`, `수집 0`, `미시도`, `거절`, `처리 중`, `완료—적격 이유 없음`, `권리/TTL 보류`, `저장됨—UI 미표시`, `기본 표시`, `한 번 동작으로 표시`를 합치지 않는다.
5. 댓글 표본을 전체 여론으로 일반화하거나 동시출현을 인과/영향으로 제시하지 않을 것.

## 3. 원문 정답지도와 조건별 화면 원장

빈 CSV 양식(각 파일은 헤더만 있고 데이터 row는 없다): [원자 원장](templates/progcons_utility_v2_atom_registry.csv), [조건별 화면 매핑](templates/progcons_utility_v2_screen_mapping.csv), [참가자 과제](templates/progcons_utility_v2_participant_tasks.csv). canonical atom registry를 만들기 **전에** 두 검토자가 독립 후보 목록을 작성하고 [atom discovery](../work_products/progcons_utility_rules_20261111/templates/progcons_utility_v2_atom_discovery.csv) 및 [crosswalk](../work_products/progcons_utility_rules_20261111/templates/progcons_utility_v2_atom_crosswalk.csv)를 채운다. [`validate_utility_v2_atom_discovery.py`](../work_products/progcons_utility_rules_20261111/scripts/validate_utility_v2_atom_discovery.py)는 issue별 reviewer pair, 고정 codebook, 후보의 crosswalk 연결, source hash/rights/original TTL/span 경계, 합의 또는 adjudication을 점검한다. 계산 전 discovery gate를 먼저 통과하고 그 결과로 canonical registry를 동결한다. 이 gate는 두 검토자가 함께 놓친 이슈 단위까지 보증하지 않는다. 각 후보의 raw source atom 독립 검토와 condition별 화면 독립 검토는 [atom reviews](../work_products/progcons_utility_rules_20261111/templates/progcons_utility_v2_atom_reviews.csv), [screen reviews](../work_products/progcons_utility_rules_20261111/templates/progcons_utility_v2_screen_reviews.csv)에 기록한다. `source_span_id`는 원문 보관 위치를 가리키고 CSV에 댓글 원문을 복제하지 않는다. 조건별 화면 파일의 `visibility_status`는 아래 일곱 상태만 사용한다. 참가자 응답 파일의 hash는 응답 원문을 평가용 CSV와 분리 보관할 때 연결 키로 쓴다.

CSV가 채워진 뒤의 화면 대리 지표 계산기는 [`scripts/score_utility_v2_screen.py`](../scripts/score_utility_v2_screen.py)다. `A1:<article_id>`와 단 하나의 `P`를 이슈별로 비교한다. 비교 양쪽에 존재하고 `unknown`이 아닌 atom만 짝지어 coverage 분모에 포함하며, 짝지을 수 없는 중요도 합은 별도 `unknown_pair_atom_weight`로 출력한다. 누락 행과 unknown을 “기사에 없었다”로 바꾸지 않는다. 계산 결과는 `participant_outcome=null`, `utility_70_percent_verdict=null`을 유지한다. 사용자 성과 분석이나 CI/70% 판정 도구가 아니다.

계산 전 [independent review preflight](../work_products/progcons_utility_rules_20261111/scripts/validate_utility_v2_review_gate.py)을 실행한다. `--atoms`, `--mapping`, `--atom-reviews`, `--screen-reviews` 입력을 받아 각 source atom 및 atom×condition에 서로 다른 두 reviewer의 원판정이 있고, final row가 합의 또는 제3 adjudicator로 확정됐으며, 화면 snapshot hash와 frozen codebook이 일치하는지 확인한다. raw exact agreement는 오류 위치를 찾는 descriptive 값이다. gate 통과는 의미 정답이나 평가자 독립성/전문성을 인증하지 않으며, 참가자 효용도 뜻하지 않는다. 개발 모델 주석은 confirmatory human review로 계산하지 않는다.

overall atom 결과에 더해 `unit_type`, `source_type`, `evidence_type` strata를 낸다. 새 자료는 [`C50 분리 보존 지침`](../work_products/progcons_utility_rules_20261111/C50_STRATIFIED_REASON_AND_FACT_RETENTION_KO.md)의 동결 labels를 사용해 `valid_reason`/`minority_reason`/`normal_fact` 등 이유와 정상 정보 손실을 별도로 보고한다. 비슷해 보이는 atom도 다른 단위이면 사전 코드북으로 나눈다. 기존 자료의 사후 label 변경은 새 확증으로 세지 않는다.

댓글 위험 노출은 이 atom 매핑과 섞지 않는다. [C49 전용 입력 원장/계산기](../work_products/progcons_utility_rules_20261111/C49_RISK_EXPOSURE_SCORING_RULES_KO.md)는 condition별 원문 댓글 pool 완전성, source hash·권리·원래 TTL, 원문 의미 주석 2인과 화면 상태 판정 2인을 보존한다. 위험 표현 노출량과 맥락 없는 노출량을 따로 계산하며 사람의 오인율/효용 점수를 만들지 않는다. 댓글 inventory가 pool 수와 어긋나거나 적격 source가 불완전하면 그 condition 점수와 A1↔P 위험 비교는 null이다. 이 평가는 정보 제공 화면의 개발 대리지표일 뿐 70% 사람 성과 판정에 합산되지 않는다.

기사·댓글·키워드·그래프를 먼저 한 이슈 원자 목록으로 정리한다. 원자는 검증 가능한 최소 사실/주장/이유/조건/관계 하나다. 동일 내용을 여러 번 말해도 `atom_id` 하나로 dedupe한다. `critical/high/medium/low` 중요도와 정수 점수는 도메인 검토자 두 명이 화면·조건 결과를 보기 전에 독립 등록하고 합의한다. 점수 눈금, core/critical 지정 방식, 불일치 해결은 별도 [`CODEBOOK_LOCK 양식`](../work_products/progcons_utility_rules_20261111/templates/UTILITY_EVALUATION_V2_CODEBOOK_LOCK_TEMPLATE_KO.md)에 적는다. 양식은 빈 상태이며 결과 열람 전 완성·검토·hash 동결하지 않았다면 점수 계산에 착수하지 않는다. 미합의/미확인은 `uncertain`/null이며 중립·부재로 치환하지 않는다.

두 명 이상의 독립 검토자는 원문·공개 근거를 사용해 atom의 원문 위치, 화자·대상·입장·부정·조건·확실성·관점, 이슈 관련성, 이유 유효성/분리 가능성을 기록한다. 댓글의 방향성을 작성자/매체 정치 성향에서 추정하지 않는다. 주석자는 기사 집합과 댓글 수집 경계가 무엇인지 기록하되 독자 전체 대표성은 부여하지 않는다.

각 화면은 동일 atom에 다음 중 하나를 부여한다: `default`, `one_action`, `source_only`, `withheld_or_expired`, `not_displayed`, `unknown`, `misrepresented`. `default`와 `one_action`을 합친 reachable률 및 두 상태 각각을 보고한다. 원문 접근은 읽기 비용이 다르므로 기본 표시와 합산하지 않는다.

### 조건별 정보 제공 계산

- **핵심 이슈 coverage**: condition에서 정확하게 도달 가능한 unique atom의 중요도 합 / 전체 사전등록 atom 중요도 합. 기본 표시·한 번 동작·출처만 확인은 각각 별도 열이며 하나의 수치로만 합치지 않는다.
- **주장/출처 precision**: 화면에 주장한 atom 중 원문 범위·화자·출처·불확실성 표기가 맞는 수 / 해당 화면이 주장한 atom 수. 화면 밖으로 뺀 정보는 precision 분모에 넣지 않는다.

구현 진단: [C67 화면 주장 감사](../work_products/progcons_utility_rules_20261111/C67_DISPLAY_CLAIM_AUDIT_SCOPE_KO.md)는 기존 scorer에서 source_only가 precision에 포함되거나 A1 unknown 때문에 P 주장 감사까지 건너뛰는 범위 불일치를 합성 입력으로 확인했다. 기존 scorer의 precision을 위 정의에 맞는 확정 결과로 사용하기 전에 [별도 audit](../work_products/progcons_utility_rules_20261111/candidate65/evaluation/audit_displayed_claims.py)로 상태별 분모와 P 자체의 주장 수를 확인한다. 이 audit도 제공된 mapping 밖의 주장은 감사하지 않으므로 전체 output inventory/독립 검토를 대체하지 않는다. paired coverage와 기존 개발 점수는 별도로 보존한다.

- **A1 정상 정보 보존**: `A1_j`에서 정확히 제공된 atom 중 `P_i`에서 유지되거나 더 정확한 귀속/근거/한계와 함께 제공된 수 / A1_j의 정확 atom 수. 중요도 가중 버전과 개수를 함께 낸다.
- **P 증분 추가**: `P_i`에서 정확히 제공되며 `A1_j`에서는 제공되지 않은 unique atom 중, 이슈 정답지도에 사전 등록된 수. 분모는 해당 A1_j가 제공하지 않은 사전 등록 atom pool. A1 기사별 결과를 전부 낸다.
- **오류·손실**: `misrepresented`, critical 누락/반전, 공격-이유 오인, 유효 이유 누락을 서로 별도 건수·비율로 낸다.
- **A1 기사별 집계**: 기사 유리/불리 여부와 무관하게 적격 기사 전부의 `A1_j → P_i` 차이를 만든다. 이슈 평균은 동결한 기사 가중으로, 전체 평균은 이슈를 단위로 집계한다. 댓글/기사/atom을 독립 제품 표본으로 세지 않는다.

화면 원자 점수는 참가자 성과 점수와 별도 표/결과물이다. 항목 단위 점수를 실제 이해도나 기억으로 번역하지 않는다.

## 4. 신규 표본 확보 및 동결 순서

1. 개발/확증 이슈 ID와 적격 기간·언어·분야·기사 포함 규칙을 먼저 정한다. 표집 프레임과 제외 이유를 남기며 결과를 본 뒤 유리한 이슈를 선택하지 않는다.
2. 각 이슈의 적격 기사, 원문 URL·hash·수집 시각·권리·TTL, 연결 댓글의 전체 상태/실행 원장을 고정한다. 기존 수집 row를 다시 받지 않고, 거절/미시도/0건을 성공으로 바꾸지 않는다.
3. 화면/API/서비스 모델·프롬프트·생성 설정·버전을 pin한다. 모델 조건 효과와 소스 코드 변경 효과를 섞지 않는다. 실제 세션/서비스 설정 확인이 필요하면 별도 기록한다.
4. A1 실제 기사 페이지와 댓글 상태, A2 두 페이지, P의 실제 UI를 동일한 viewport·시간/조작 예산과 함께 캡처한다. 캡처 hash와 상태를 보존하고 기사 읽기 시간은 추정하지 않는다. 사용자가 참가 실험용 읽기 예산을 지정/관측하기 전에는 사용자 실험을 confirmatory로 열지 않는다.
5. 2인 독립 atom 원장·rubric·문항·정답·채점·weights·critical guardrail을 화면 점수와 참가자 결과 공개 전에 동결한다.
6. 참가자 실험을 할 때 조건 무작위 배정, 제외·결측·시간초과 규칙, 모집/탈락, 이슈/기사/참가자 반복 구조, 혼합효과/paired 모형, 신뢰구간, 최소 의미 효과를 동결한다. Pilot은 표본 수와 시간 예산 설정에만 쓰고 확증에 합치지 않는다.
7. 동결 bundle JSON + 코드 + 캡처 + 원장 manifest의 aggregate hash/시각을 기록한 다음에만 확증 집행한다. 동결 뒤 변경은 새 version의 신규 확증으로 분기하며 이전 결과를 덮지 않는다.

### 확증 시작 전 빠진 항목

| 항목 | 현재 상태 |
|---|---|
| 신규 미관측 이슈/기사 pool과 표집 frame | 미확정 |
| 원문 근거 기반 독립 검토자 2인 및 adjudicator 계획 | 미확정 |
| importance 눈금과 critical atoms 합의 규칙 | 미확정 |
| 참가자·환경·모집·제외·보상 | 미확정 |
| 실제 독자 읽기/화면 제한 예산 | 관측/고정 안 됨 |
| 6영역 과제문항·blinded scoring key | 초안 수준, 동결 안 됨 |
| pilot 분산·최소 의미 효과·검정력·표본 수 | 계산 불가 |
| 70% CI 판정 및 정상 정보 손실 margin | 본 런북의 제안, protocol lock 전 확정 필요 |
| pinned P version/model/prompt/runtime/source range | 신규 평가 대상 기준으로 미확정 |

이 표의 미확정 상태는 다음을 설계·준비할 수 없다는 뜻이 아니라 확증 수치가 아직 없다는 뜻이다. 참가자·외부 원문이 없는 동안에는 코드/동결 자료의 screen-level development audit만 계속하고, 새 효용이나 사람 성과를 주장하지 않는다.

## 5. 결과 보고서 필수 표

보고서는 사용자 성과(A1, A2, P), 화면 제공 원장, 고위험 오류/정보 손실, 시간·조작 부담, 입력 coverage를 분리한다. A1_j 기사별 결과를 먼저 제시하고 이슈별 P 출력과 매핑한다. 각 비율 numerator/denominator, absolute difference, relative change와 CI를 쓴다. baseline 0의 relative change는 null이다. 기사 수·댓글 수·키워드 수·복구 수는 효용 결과로 세지 않는다.

To-Be의 제품 가치를 독자가 이해하기 쉽게 드러내기 위해, 사전 등록 원자 기준의 **gross 유효 추가 제공**과 **As-Is 정상 정보 손실**도 각각 절대 점수 및 A1 대비 비율로 병기한다. `gross_add/A1`은 “A1 성과 대비 추가로 제공한 기여량”의 분해치이며 중복 원자·기사 반복은 이슈/P 단위로 dedupe한다. 이는 손실을 무시한 별도 기여 지표이므로 **net 상대개선이나 70% 성공 판정이 아니다.** 순변화는 계속 `(추가 − 손실)/A1`로 보고하고, 70% 목표는 사전 고정한 주 순성과와 공동 가드레일로 판정한다. 화면 단계에서는 같은 분해를 “정보 제공 proxy”로만 부른다.

기존 수치와 함께 사용하지 않으며 새 확증 전에 `docs/UTILITY_EVALUATION_V2_PROTOCOL_DRAFT.md`를 명시적으로 확정 버전으로 승격하고 이 런북과 함께 hash로 잠근다. 본 파일은 빈 입력 표를 채우기 위한 사전 절차 문서다.
