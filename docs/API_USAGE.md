# Prog/Cons API 사용 가이드

> `.env.example`의 `RIGHTS_PROFILE=research`는 기존 비공개 수집·분석을 실행합니다. 외부 공개 전에는 [출처별 이용 조건](PORTFOLIO_RIGHTS.md)과 [임시 데이터 보관 정책](DATA_RETENTION.md)을 확인하세요. 가상 데모는 `RIGHTS_PROFILE=portfolio`입니다.


이 API는 `오늘의 Top 이슈 → 카테고리 → 이슈 상세 → 기사 관점 → 댓글 관점·키워드`
화면에 필요한 데이터를 제공합니다. 개발 PC에서는 `127.0.0.1`로만 실행하는 것을
권장합니다.

실제 Streamlit 화면 실행은 [`UI_USAGE.md`](UI_USAGE.md)를 참고합니다.
로컬 PC·EC2 IP만으로 UI와 API 문서를 열려면
[README의 한 서버 실행](../README_OPERATIONS.md#한-서버에서-시작하기)을 사용합니다.

## 1. 준비와 실행

```powershell
python -m pip install -e ".[api]"
python -m progcons.cli pipeline --method tfidf --top-k 10
python -m uvicorn progcons.api:app --reload --host 127.0.0.1 --port 8000
```

확인 주소:

- Swagger: `http://127.0.0.1:8000/docs`
- ReDoc: `http://127.0.0.1:8000/redoc`
- OpenAPI: `http://127.0.0.1:8000/openapi.json`

### API 상태 확인

| 접속 위치 | 실행 확인 | DB 연결 확인 | API 문서 |
| --- | --- | --- | --- |
| 로컬 PC, API 포트 직접 접속 | `http://127.0.0.1:8000/health` | `http://127.0.0.1:8000/ready` | `http://127.0.0.1:8000/docs` |
| 한 서버의 Nginx 경유 | `http://127.0.0.1/api/health` | `http://127.0.0.1/api/ready` | `http://127.0.0.1/api/docs` |
| EC2 공개 주소의 Nginx 경유 | `http://EC2_PUBLIC_IP/api/health` | `http://EC2_PUBLIC_IP/api/ready` | `http://EC2_PUBLIC_IP/api/docs` |

`/health`의 `{"status":"ok"}`는 API 프로세스 동작만 확인한다.
`/ready`의 `{"status":"ready","database":"ok"}`는 PostgreSQL 연결까지 확인한다.
버전 필드도 함께 반환된다. DB에 연결할 수 없으면 `/ready`는 HTTP 503이다.
Nginx 경유 `/api`와 `/api/`는 `/api/docs`로 이동한다. 직접 API 포트의 `/`는
별도 홈 화면이 아니므로 404가 정상이다.
사용자 화면은 Nginx 경유 주소의 `/` 또는 로컬 Streamlit의 `:8501`에서 연다.
Nginx 경유 시에는 `--root-path /api`로 API를 띄운 뒤 `/api/docs`에 접속한다.
같은 API를 `127.0.0.1:8000/docs`에서 직접 열어도 문서는 현재 주소를 기준으로
`openapi.json`을 읽는다. OpenAPI의 서버 주소도 문서 경로에 상대적으로 설정되어
두 접속 방식의 Swagger 요청 경로가 맞는다.

```bash
curl -fsS http://127.0.0.1:8000/health
curl -fsS http://127.0.0.1:8000/ready
curl -fsS http://127.0.0.1/api/ready  # Nginx를 띄운 서버에서
```

Windows PowerShell에서는 `Invoke-RestMethod http://127.0.0.1:8000/ready`로 확인한다.
직접 API는 되는데 Nginx 경유 주소만 실패하면 Nginx 상태와 경로 설정을 확인한다.
서버 내부 주소는 되는데 외부 공개 주소만 실패하면 EC2 보안 그룹의 HTTP 포트와 Nginx를 확인한다.

Postman에서는 `baseUrl=http://127.0.0.1:8000` 환경변수를 만들어 사용하는 것이
편리합니다. `/topics/56/...`처럼 호스트가 없는 URL만 입력하면 안 됩니다.

### EC2에서 Nginx로 접속

같은 EC2의 API와 UI를 Nginx 뒤에 두면 API는 로컬 주소 `127.0.0.1:8000`에서
실행하고 Nginx의 80번 포트만 외부에 연다. Nginx는 외부 `/api/` 접두사를
제거해 API에 전달한다. 문서 화면에서 OpenAPI와 요청 경로를 맞추려면 다음처럼 실행한다.

```bash
python -m progcons.cli background start api --root-path /api
python -m progcons.cli background start ui
docker compose up -d nginx
curl -fsS http://127.0.0.1/api/health
```

외부 주소는 `http://EC2_PUBLIC_IP/api/docs`, Postman의 `baseUrl`은
`http://EC2_PUBLIC_IP/api`이다. `PROGCONS_API_URL=http://127.0.0.1:8000`은
같은 서버의 Streamlit이 API를 호출할 때 그대로 사용한다. Nginx 없이 직접 실행한다면
`--root-path /api`를 생략해도 되며, 업데이트된 API는 이 옵션을 지정한 상태의
`http://127.0.0.1:8000/docs`에서도 상대 OpenAPI URL을 사용한다. 이전 코드에서
직접 접속한 Swagger가 `/api/openapi.json` 404를 표시했다면 API 파일을 교체하고
프로세스를 재시작해야 수정 내용이 적용된다.
EC2 보안 그룹과 분리 서버 구성은 [배포 가이드](UBUNTU_AWS_DEPLOYMENT.md)를 참고한다.

## 2. 전체 실행 순서

현재 기본 운영은 `schedule` 또는 `manager-run`이 Manager·7개 분야 Agent를 실행하여 탐색·수집·탐지·사전 분석을 마친 뒤 READY 결과와 주요 편집 결과를 저장하는 방식입니다. 독자는 `GET /home`과 상세 GET 경로로 저장된 결과를 읽습니다. 화면 요청에서 분석 POST를 실행하지 않습니다.

수동 순차 경로의 `collect`·`discover`·`prepare-feed`와 복구 명령도 유지됩니다. 상세 작업 순서와 경로 선택은 [파이프라인](PIPELINE.md), 예약·공개는 [시간표](LIVE_BRIEFING_UPDATE.md)를 따릅니다.

`/home`의 주요 이슈는 Manager가 확정한 편집 스냅샷입니다. 분야 글은 각 Agent가 READY를 확정하면 즉시 공개하고 주요 목록은 Manager 확정 전까지 바꾸지 않습니다. `briefings`의 키는 `dawn`, `morning`, `afternoon`, `evening`이며 UI는 ✦ 새벽 → ☀ 아침 → ◷ 오후 → ☾ 저녁 순서로 표시합니다.

| 응답 필드 | 범위와 사용 |
| --- | --- |
| `feed_date`, `timezone` | 조회할 날짜·시간대 기준 |
| `menu_order` | `politics`, `international`, `society`, `economy`, `culture`, `sports`, `tech_science` 순서 고정. 빈 분야도 포함 |
| `category_counts` | 전체 기간 READY 게시 family 수. 통계용이며 메뉴 정렬에는 사용하지 않음 |
| `briefings[slot].top_issues` | 해당 시간대의 Manager 순위 목록, 최대 5개 |
| `briefings[slot].categories[category]` | 이전 API 호환용 시간대 목록. 현재 분야 UI에서는 사용하지 않음 |
| `briefings[slot].summary`, `category_summaries` | 주요 시간대 브리핑·이전 분야 API 호환용 개요 |
| `opens_at`, `closes_at`, `available`, `status` | 각 시간대 시작·종료·게시 유무·scheduled/ready/empty 상태 |
| 루트 `top_issues` | 최신 공개 주요 결과를 `top_limit`까지 반환 |
| 루트 `all_categories`, `categories` | 선택 날짜 전체 READY 분야 데이터, 최신순 누적. 현재 분야 UI는 `all_categories[category]` 사용. `categories`에는 `category_limit` 적용 |
| 루트 `category_briefings[category]` | Manager가 갱신한 최신 8개 기준 실시간 분야 개요. `summary`, `updated_at`, `source_topic_ids`, `mode=live`, `editor` |
| `category_has_more` | 루트 날짜 전체 목록에 제한을 넘는 추가 글이 있는지 |
| 각 글의 `published_at` | 실제 READY 게시 시각. 분야 날짜 범위·최신순 기준 |

주요 화면의 시간대 선택은 `briefings[slot].top_issues`·`summary`를 읽습니다. 분야 화면에는 시간대 아이콘이 없고 루트의 `all_categories`·`category_briefings`를 사용합니다. Agent가 게시한 글을 Manager 확정 전 주요 목록으로 자동 승격하지 않습니다. 날짜 선택은 자료 범위만 바꾸고 공개 판단은 실제 현재 시각을 사용합니다. 주요 결과는 연속성을 위해 최근 6시간의 이전 날짜 게시물을 포함할 수 있습니다.

`GET /home?briefing_date=2026-10-02&top_limit=5&category_limit=100`으로 UI와 같은 날짜별 자료를 읽습니다. 루트 `top_limit`의 API 기본값은 3이지만 UI는 5를 명시합니다. `briefings`의 주요 시간대 결과는 Manager가 확정한 최대 5개입니다. 각 행의 `brief`는 저장된 짧은 설명이며 원문 본문·댓글 본문을 응답에 포함하지 않습니다.

운영 후보는 `MIN_COMMENTS_BY_CATEGORY` 또는 기본 `MIN_COMMENTS_PER_ARTICLE`을 적용합니다. 문화·스포츠·IT·과학의 기본값은 0, 나머지 분야는 50입니다. 근거와 이슈 가치가 있으면 한쪽·중립·비정치적 이슈도 READY로 게시하며 `REQUIRE_BOTH_PERSPECTIVES=true`일 때만 양측 주장을 필수로 요구합니다.

현행 댓글 하한은 연결 기사 하나의 DB 적재 댓글 수입니다. 기사별 합계나 검색 API의 표시 수가 아닙니다. 이슈 게시와 댓글 표본 조건을 분리하는 방향은 [미적용 공통 정책 검토안](COMMENT_PUBLICATION_POLICY.md)에 있습니다.

## 3. API 목록

| Method | Path | GPT | 역할 |
|---|---|---:|---|
| GET | `/home` | 없음 | `briefings`의 시간대별 주요 목록과 루트의 날짜 전체 분야 목록·실시간 브리핑. `briefing_date=YYYY-MM-DD` 선택 가능 |
| GET | `/topics` | 없음 | 선택 날짜의 분야별 READY 목록. `ready_only=false`는 최신 탐지 후보 |
| GET | `/admin`, `/admin/status` | 없음 | `.env` 비밀번호로 보호한 Manager·Agent 상태와 보고서, 전체 조회 60초 |
| GET | `/admin/heartbeat` | 없음 | 같은 인증의 상태·단계만 경량 조회. 실행 중 5초, 보고서 본문 없음, Cache-Control: no-store |
| GET | `/topics/{topic_id}` | 없음 | 이슈와 연결 기사 목록 |
| POST | `/topics/{topic_id}/analysis` | 있음 | 중립적 기사·이슈 분석 |
| GET | `/topics/{topic_id}/analysis` | 없음 | 저장된 중립 분석 조회 |
| GET | `/articles/{article_id}/analysis` | 없음 | 기사별 중립 분석과 evidence |
| POST | `/articles/{article_id}/comments/import` | 없음 | 댓글 JSON 적재 |
| GET | `/articles/{article_id}/comments` | 없음 | 적재 댓글 조회 |
| POST | `/topics/{topic_id}/opinion-analysis` | 있음 | 기사·댓글 관점 통합 분석 |
| GET | `/topics/{topic_id}/opinion-analysis` | 없음 | 통합 결과·citation·graph 조회 |
| GET | `/topics/{topic_id}/article-framings` | 없음 | 내부 검증용 기사별 P/C/N 판정 조회 |

## 4. 홈 화면

```http
GET {{baseUrl}}/home?briefing_date=2026-10-02&top_limit=5&category_limit=100
```

응답 필드 일부를 발췌한 예시:

```json
{
  "top_issues": [
    {
      "topic_id": 56,
      "category": "international",
      "label": "이란의 협상 조건 전달",
      "article_count": 7,
      "publisher_count": 5,
      "comment_count": 312,
      "base_issue_score": 0.8,
      "polarization_score": 0.62,
      "display_score": 0.77
    }
  ],
  "categories": {
    "international": []
  }
}
```

주요 시간대는 `briefings.dawn`, `briefings.morning`, `briefings.afternoon`, `briefings.evening`에서 읽습니다. 분야 화면은 루트의 `all_categories`와 `category_briefings`를 표시합니다. 주요 순위와 모든 메뉴 개요는 Manager가 확정합니다.

`display_score`는 기존 기사량·증가율·언론사 다양성 점수 75%, 댓글 반응 15%, 양쪽
의견이 실제로 맞서는 정도 10%를 결합합니다.

카테고리 하나만 조회할 때:

```http
GET {{baseUrl}}/topics?category=international&limit=20
```

## 5. 이슈와 연결 기사 확인

```http
GET {{baseUrl}}/topics/56
```

응답의 `articles[].article_id`는 댓글 import와 기사 분석 API에서 사용하는 원본
`Article.id`입니다. `has_body=false`가 많다면 관점 분석 전에 허용된 원문 source에서
본문을 확보하는 것이 좋습니다.

## 6. 댓글 수집·적재

정치·국제·사회·경제 Agent는 회차마다 기존 기사 댓글을 최신순으로 다시 가져오고 새 댓글과 기존 본문·공감·답글의 변화를 저장합니다. `comments.updated`는 기존 행 갱신 수입니다. 분석 표본에는 인기·최신 댓글을 함께 넣습니다. 게시 댓글 하한은 유지합니다. [지속 이슈 처리](CONTINUING_ISSUES_AND_REFRESH.md)를 참고하세요.

`pipeline`은 먼저 NAVER 댓글 랭킹에서 후보 기사 ID를 확보한 뒤 댓글 수를 확인하고,
`MIN_COMMENTS_PER_ARTICLE` 이상인 기사만 댓글을 자동 적재합니다. 댓글 단계만 실행할 수도
있습니다.

```powershell
python -m progcons.cli collect-comment-candidates
python -m progcons.cli collect-naver-comments
```

이 기능은 공식 공개 댓글 API가 아니라 NAVER 뉴스 화면의 비공개 웹 응답을 사용하는
실험 adapter입니다. 운영 전 이용정책을 확인하고, 허용된 공식·제휴 데이터가 있다면 아래
import API를 사용합니다.

공식 API, 라이선스 피드, 합법적인 내보내기 파일에서 받은 댓글은 다음 형식으로 전달합니다.

```http
POST {{baseUrl}}/articles/822/comments/import
Content-Type: application/json

{
  "comments": [
    {
      "platform": "licensed-export",
      "external_id": "comment-1001",
      "body": "대화를 통한 해결이 우선이다.",
      "posted_at": "2026-09-20T01:00:00+09:00",
      "like_count": 21,
      "reply_count": 3,
      "url": "https://example.com/comments/1001"
    }
  ]
}
```

`platform + external_id`가 같으면 중복으로 저장하지 않습니다. `external_id`가 없으면
기사·플랫폼·시간·본문으로 안정적인 ID를 생성합니다.

CLI에서도 JSON 배열, `{ "comments": [...] }`, JSONL을 불러올 수 있습니다.

```powershell
python -m progcons.cli import-comments 822 examples/comments.sample.json
```

## 7. 중립 분석

```http
POST {{baseUrl}}/topics/56/analysis?force=false&verify=true
```

기존 단계로서 공통 사실, 다른 보도 내용, 미확인 질문과 근거 감사를 생성합니다.
`force=false`이면 동일한 기사 hash·모델·prompt 결과는 재사용합니다.

저장 결과 조회:

```http
GET {{baseUrl}}/topics/56/analysis
```

## 8. 기사·댓글 통합 관점 분석

```http
POST {{baseUrl}}/topics/56/opinion-analysis?force=false
```

내부 처리:

```text
중립 기사·Topic 분석
→ 기사별 progressive/conservative/neutral/mixed/unclear 판정
→ 이슈별 진보·보수 판단 축 생성
→ 양쪽 주장과 A<article_id>:P### evidence 연결
→ 댓글을 이슈 관련도·대상·입장·orientation으로 배치 분류
→ 코드가 keyword impact와 graph edge 계산
→ TopicOpinionRecord 저장
→ prepare-feed가 불변 TopicAnalysisArtifact 생성
→ Agent 작업 종료 시 성공 게시가 있으면 FeedRelease READY 전환, 실패는 별도 복구
```

이 POST endpoint는 개발·관리용 직접 분석입니다. 운영 scheduler에서는 durable job을
선점하는 `prepare-feed` 경로를 사용해야 중복 GPT 호출과 분석 버전 혼합을 방지할 수 있습니다.
POST 응답만 생성한 상태에서는 공개 피드가 교체되지 않습니다.

`prepare-feed` 게시 게이트:

1. `MIN_COMMENTS_BY_CATEGORY`의 분야별 값 또는 기본 `MIN_COMMENTS_PER_ARTICLE`을 적용. 연결 기사 하나의 실제 적재 댓글 수가 하한에 미달하면 GPT 분석 후보에서 제외. 기본 50개, 문화·스포츠·IT·과학은 0 예외
2. 분석 후 실제 이슈 가치 또는 확인 가능한 사실·주장 근거가 없으면 게시 제외. `REQUIRE_BOTH_PERSPECTIVES=true`일 때만 진보·보수 양측 주장을 필수로 요구
3. 분석 단계에서 제외된 작업은 `excluded` 상태로 종료되며 다른 적격 이슈의 릴리스는 정상 완료. 후보 단계의 댓글 부족은 `insufficient_comments`로 기록

주요 응답 필드:

| 필드 | 의미 |
|---|---|
| `framing.issue_axes` | 댓글 분류에 사용하는 내부 판단 축 |
| `framing.progressive_claims` | 진보적 입장·분류 이유·기사 근거 ID |
| `framing.conservative_claims` | 보수적 입장·분류 이유·기사 근거 ID |
| `framing.neutral_claims` | 관점과 분리한 핵심 확인 사실 |
| `orientation_counts` | 내부 검증용 기사 판정 분포 |
| `comment_orientation_counts` | 댓글 판정 분포 |
| `keyword_impacts` | 워드클라우드·bubble 크기 데이터 |
| `keyword_relations` | Knowledge Graph의 co-occurrence edge |
| `citations` | evidence ID에 대응하는 기사 URL과 실제 문장 |
| `warnings` | 본문·댓글 부족 등 분석 한계 |

저장된 결과만 다시 조회할 때는 GPT를 호출하지 않습니다.

```http
GET {{baseUrl}}/topics/56/opinion-analysis
GET {{baseUrl}}/topics/56/article-framings
```

## 9. 키워드 시각화 계약

`keyword_impacts[].impact_score`를 노드 또는 글자 크기로 사용합니다.

```json
{
  "keyword": "안보 검증",
  "orientation": "conservative",
  "impact_score": 0.86,
  "frequency": 42,
  "engagement_score": 0.74,
  "relevance_score": 0.91,
  "distinctiveness_score": 0.83,
  "confidence_score": 0.88,
  "comment_ids": [101, 117, 130]
}
```

프론트엔드는 orientation을 색상으로, `impact_score`를 크기로, `keyword_relations.weight`를
선 굵기로 사용할 수 있습니다. 사용자가 키워드를 누르면 `comment_ids`에 해당하는 대표
댓글을 조회할 수 있습니다.

## 10. 오류 해결

| 증상 | 원인 | 해결 |
|---|---|---|
| `getaddrinfo ENOTFOUND topics` | Postman에 상대경로만 입력 | `http://127.0.0.1:8000` 포함 |
| `ECONNREFUSED` | Uvicorn이 실행되지 않음 | 서버 실행 창 확인 |
| Topic 404 | 다른 DB 또는 잘못된 ID | 수집·discover와 같은 루트에서 서버 실행 |
| 분석 결과 404 | POST 분석 전 GET 실행 | 해당 POST endpoint 먼저 실행 |
| `OPENAI_API_KEY` 503 | 서버가 키를 읽지 못함 | `.env` 수정 후 Uvicorn 재시작 |
| `warnings`에 본문 부족 | 제목·요약만 수집됨 | 허용된 source에 `fetch_body: true` 적용 |
| 댓글 결과가 비어 있음 | 댓글 미적재 또는 관련도 기준 미달 | import 결과와 relevance threshold 확인 |
| 응답이 오래 걸림 | 여러 기사·댓글 GPT 분석 | 첫 요청 timeout 확대, 이후 캐시 활용 |

## 11. 현재 범위

구현됨:

- 날짜별 브리핑(최대 5건)과 분야별 지난 이슈 API
- 실제 URL 기반 언론사명 보정
- 선택적 언론사 성향 prior
- 기사별 프레임과 이슈별 양쪽 주장
- 주장 근거·기사 링크
- 댓글 공통 import, GPT 배치 분류
- 워드클라우드와 Knowledge Graph용 점수·관계

별도 구현이 필요한 부분:

- 플랫폼별 공식 댓글 API adapter와 인증
- 비동기 작업 큐 및 진행률 API
- 사용자 인증
- 운영용 React/Vue 화면. 현재 검증용 Streamlit UI는 구현되어 있습니다.
