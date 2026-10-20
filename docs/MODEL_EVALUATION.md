# GPT 모델 설정과 비교

현재 코드·기본 설정 기준: **0.16.38 / 2026-10-03**. 기존 `.env`의 명시적 값은 코드 기본값보다 우선하므로 실제 운영 모델은 해당 환경에서 확인한다.

## 역할별 기본 모델

| 역할 | 설정 | 기본 모델·추론 설정 |
| --- | --- | --- |
| 기사 정보 추출·이슈 종합·근거 검증 | `OPENAI_EXTRACT_MODEL`, `OPENAI_SYNTHESIS_MODEL`, `OPENAI_VERIFY_MODEL` | `gpt-6-luna`, 공통 구조화 클라이언트의 `none` |
| 기사 주장·공개 댓글 판정 | `OPENAI_STANCE_MODEL`, `OPENAI_COMMENT_MODEL` | `gpt-6-luna`, 공통 구조화 클라이언트의 `none` |
| Manager 탐색·주요 이슈 편집 | `MANAGER_MODEL`, `MANAGER_REASONING_EFFORT` | `gpt-6-sol`, `medium` |
| 분야 Agent 웹 탐색 | `AGENT_SEARCH_MODEL`, `AGENT_SEARCH_REASONING_EFFORT` | `gpt-6-luna`, `medium` |
| 연구 댓글 judge | `RESEARCH_JUDGE_MODEL` | `gpt-5-mini`. 연구 설정은 공개 분석과 별도 |
| `status --agent` 수집 복구 제안 | Manager 모델·추론 설정 사용 | `gpt-6-sol`, `medium` |

공통 클라이언트 `src/progcons/gpt_client.py`는 구조화 호출에 명시적 추론 설정이 있으면 그 값을 쓰고, 없으면서 모델명이 정확히 `gpt-6-luna`이면 `none`을 전달한다. 다른 모델에는 이 Luna 기본값을 강제하지 않는다. 웹 탐색은 별도의 `medium` 설정을 사용한다.

`status --agent`는 Manager 모델 설정을 사용하지만 별도 SDK로 진단 제안을 요청한다. 아래 공통 요청 조절은 `OpenAIResponsesGPT` 경로에 적용된다.

7개 분야 프로세스는 병렬로 수집한다. OpenAI 요청은 기본 동시 1개이며 같은 호스트·로그 경로·API 키를 공유하는 작업의 대기열과 모델별 추정 토큰 예산을 함께 적용한다. `CATEGORY_AGENT_WORKERS`와 `OPENAI_MAX_CONCURRENT_REQUESTS`는 서로 다른 제한이다. [요청 조절 설정](ENVIRONMENT.md#manageragent-공통-api-요청-조절-01636)을 참고한다.

## 비교할 결과

운영 피드에 영향을 주지 않으려면 백업을 복원한 별도 DB에서 같은 기사·댓글 입력으로 비교한다. 모델 변경 전후의 결과에는 다음을 함께 기록한다.

- 기사 근거 연결, 원문에 없는 주장 생성 여부, 중립 요약과 짧은 이슈 설명
- 한국 정치 맥락의 댓글 판정, 혼합·판단 유보 처리, 비정치적 이슈의 게시 여부
- 구조화 파싱·근거 검증 실패, 재시도 수, 호출·대기 시간
- 실제 입력·출력·추론 토큰과 계정에 적용되는 비용

기사 분석, Agent 탐색, Manager 편집을 한 모델 성능처럼 합치지 않는다. 현재 공개 댓글 판정은 `opinion-analysis-v5-korean-context`, 연구 judge·metric은 별도 버전이다. 기존 연구 지표와 새 공개 댓글 결과를 한 결과로 합산하지 않는다.

## 실험과 운영 적용

공개 분석 다섯 모델을 시험할 때만 실험 환경의 해당 값을 바꾼다. 아래는 현재 기본값이다.

```dotenv
OPENAI_EXTRACT_MODEL=gpt-6-luna
OPENAI_SYNTHESIS_MODEL=gpt-6-luna
OPENAI_VERIFY_MODEL=gpt-6-luna
OPENAI_STANCE_MODEL=gpt-6-luna
OPENAI_COMMENT_MODEL=gpt-6-luna
MANAGER_MODEL=gpt-6-sol
MANAGER_REASONING_EFFORT=medium
AGENT_SEARCH_MODEL=gpt-6-luna
AGENT_SEARCH_REASONING_EFFORT=medium
```

연구 모델 변경은 연구 실험을 할 때만 `RESEARCH_JUDGE_MODEL`에 반영한다. `<topic_id>`를 실험 DB의 실제 이슈 ID로 바꾼다.

```bash
python -m progcons.cli analyze-opinions <topic_id> --force
```

이 명령은 단일 이슈의 분석을 다시 저장하지만 피드를 게시하지 않는다. 비교가 끝나 운영 설정을 바꾸면 해당 설정을 읽는 프로세스를 재시작한다. 기존 게시 아티팩트는 모델·프롬프트 설정 변경만으로 자동 재분류되지 않는다.

수동 순차 `prepare-feed`는 이미 게시한 family를 기본적으로 건너뛴다. Agent 경로는 기사 집합이 바뀐 family의 업데이트를 분석할 수 있다. 기존 snapshot을 의도적으로 다시 분석·게시할 때는 별도 DB에서 먼저 확인한 뒤 복구 절차를 따른다.

```bash
python -m progcons.cli prepare-feed --force --progress
```

`--force`는 여러 단계의 GPT를 다시 호출한다. 대상 snapshot과 호출량을 확인하고 동일 DB의 예약·수동 공개 작업이 겹치지 않도록 한다. `--limit`은 릴리스 대상도 제한하므로 운영 피드의 단일 이슈 모델 시험에는 별도 DB의 `analyze-opinions`를 사용한다. [게시 복구](FEED_RECOVERY.md), [로그·보고서](MANAGER_AGENT_LOGS.md)에 점검 명령이 있다.
