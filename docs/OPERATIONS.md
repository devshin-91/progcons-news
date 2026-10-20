# 상세 설치와 운영

> 2026-10-15 설치 문서 개정: 처음 설치는 [README](../README_OPERATIONS.md#한-서버에서-시작하기), Ubuntu·WSL은 [OS 준비부터 전체 실행 순서](UBUNTU_SETUP.md)를 따른다. 이 문서의 패키지 설치 예시는 선택 의존성·문제 해결용이며 첫 설치 전체 순서를 대신하지 않는다. 현재 예약·공개 시각은 [고정 브리핑 시간표](FIXED_BRIEFING_SCHEDULE.md)를 따른다.

> `.env.example`의 `RIGHTS_PROFILE=research`는 기존 비공개 수집·분석을 실행합니다. 외부 공개 전에는 [출처별 이용 조건](PORTFOLIO_RIGHTS.md)과 [임시 데이터 보관 정책](DATA_RETENTION.md)을 확인하세요. 가상 데모는 `RIGHTS_PROFILE=portfolio`입니다.


첫 설치는 [README](../README.md), 환경변수는 [환경변수 설명](ENVIRONMENT.md)을 먼저 참고하세요.

## 1. 설치

Python 3.11 이상이 필요합니다. Windows에서 Python 3.11.2도 이 조건을 만족합니다.
먼저 활성화한 가상환경에 연결된 실행 파일을 확인합니다. `pip` 단독 명령 대신
`python -m pip`를 사용하면 현재 `python`과 같은 가상환경에 설치됩니다.

```bash
python -m venv venv

# Windows PowerShell
. .\venv\Scripts\Activate.ps1

# macOS / Linux
source venv/bin/activate

python --version
python -m pip --version
python -m pip install --upgrade pip
python -m pip install -e ".[ui,dev,embedding]"
python -m pip check
python -c "from lxml.html.clean import Cleaner; print('lxml cleaner OK')"
```

이미 프롬프트에 `(venv)`가 표시되면 활성화 단계를 건너뜁니다. 기존 가상환경
폴더가 `.venv`라면 `Test-Path .\.venv\Scripts\Activate.ps1`로 확인하고 해당
경로를 사용합니다. PowerShell에서는 프로젝트 루트의 `venv`라면
`. .\venv\Scripts\Activate.ps1`을 실행합니다.

pip 업데이트 알림만 나타났다면 오류가 아닙니다. 이미 설치된 환경에서
`lxml.html.clean` 오류만 해결하려면 프로젝트 전체를 다시 설치할 필요 없이
`python -m pip install "lxml-html-clean>=0.4.5"`를 실행한 뒤 위 import 명령으로 확인합니다.
pip 업데이트가 네트워크 등의 이유로 실패하더라도 그 알림 자체가 복원 실패 원인은 아닙니다.

Ubuntu에서 pip 설치 중 `/tmp` 용량이 부족하다면 **같은 터미널에서**, 가상환경을
활성화하고 다음 순서로 설치합니다. `$HOME`에 충분한 빈 공간이 있는지 먼저 확인합니다.

```bash
df -h "$HOME" /tmp
mkdir -p "$HOME/tmp_pip"
export TMPDIR="$HOME/tmp_pip"
python -m pip install --no-cache-dir -e ".[ui,dev,embedding]"
```

`TMPDIR`은 설치 임시 파일의 위치, `--no-cache-dir`은 pip 다운로드 캐시를 제어합니다.
`export`는 현재 터미널에서만 유지되므로 새 터미널에서 다시 설치할 때는 다시 설정합니다.
설치 후 앱을 실행할 때는 `TMPDIR`이 필요하지 않습니다.

JavaScript 렌더링 페이지가 필요할 때만 다음을 추가합니다.

```bash
python -m pip install -e ".[browser]"
playwright install chromium
```

기존 설치에서 로컬 임베딩 의존성만 추가할 때는 다음을 실행합니다.

```bash
python -m pip install -e ".[embedding]"
```


## 3. Source 설정

`config/sources.yaml`에서 source별로 다음 값을 설정합니다.

```yaml
- id: publisher-politics
  kind: html
  enabled: true
  category: politics
  url: https://news.example.com/politics
  publisher: Example News
  fetch_body: true
  selectors:
    article: article.news-item
    title: h2
    link: a
    published_at: time
    summary: p.summary
```

지원 `kind`는 `naver`, `daum`, `google_news`, `rss`, `html`, `browser`입니다.
NAVER·Google News·Daum source는 기본 활성화되어 있고 Daum은 Kakao REST API 키가
필요합니다. RSS/HTML/Browser 예시는 안전을 위해 꺼져 있습니다. 실제 URL을 넣기 전에
해당 사이트 이용약관, robots.txt, 수집 빈도 제한을 확인하세요. 로그인이 필요하거나 접근
제한을 우회하는 코드는 포함하지 않았습니다.

NAVER source의 `max_items`는 **검색어 하나당 최대 기사 수**입니다. 검색 API는 한 요청에
100개까지만 반환하므로 수집기가 `start=1, 101, 201, ...`로 자동 pagination합니다.
예를 들어 검색어가 3개이고 `max_items: 300`이면 source 하나에서 중복 제거 전 최대
900개를 조회합니다. API가 더 일찍 끝나면 빈 페이지에서 즉시 멈춥니다.

검색량을 늘려도 검색 응답의 `link`가 원문 언론사 URL뿐이면 댓글용 NAVER 기사 ID는 생기지
않습니다. 댓글 단계는 [NAVER 댓글 많은 뉴스](https://news.naver.com/main/ranking/popularMemo.naver)를
별도로 읽으므로 댓글 후보 확보를 위해 `max_items`를 과도하게 높일 필요는 없습니다.

Article Analysis에 원문이 필요하면 허용된 source에만 `fetch_body: true`를 설정합니다. `false`이면 제목과 요약만으로도 실행되지만 분석 범위가 제한됩니다.

## 4. 실행

먼저 외부 API 없이 전체 분석 흐름을 점검합니다.

```bash
python scripts_run_demo.py
```

실제 수집:

```bash
python -m progcons.cli collect
```

기본 TF-IDF 이슈 탐지:

```bash
python -m progcons.cli discover --method tfidf --top-k 5
```

SBERT + HDBSCAN 이슈 탐지:

```bash
python -m progcons.cli discover --method embedding --top-k 5
```

상태 확인과 규칙 기반 복구 제안:

```bash
python -m progcons.cli status
```

반려·중복 판정 캐시와 최근 근거 확인:

```bash
python -m progcons.cli decision-status
python -m progcons.cli decision-audit --limit 100
```

선택적 LLM 진단:

```bash
python -m progcons.cli status --agent
```

계속 실행되는 스케줄러:

```bash
python -m progcons.cli schedule
```

Ubuntu에서는 `python -m progcons.cli background start schedule --run-now`처럼
실행합니다. `background status all`, `background logs schedule`, `background stop schedule`로
조회·로그 확인·종료할 수 있습니다. `pipeline`·`prepare-feed`에도 같은 명령을 쓰며
`start <작업>` 뒤에는 작업별 옵션을 그대로 붙입니다. 자세한 내용은
[백그라운드 작업 가이드](BACKGROUND_JOBS.md)를 참고하세요.

### 수집된 Topic을 GPT로 분석

먼저 `discover` 출력에서 `topic_id`를 확인합니다.

```bash
python -m progcons.cli analyze-topic 12
```

이 명령은 새 데이터를 받지 않습니다. 기존 DB의 다음 관계를 그대로 조회합니다.

```text
Topic(id=12)
  → TopicArticle
  → Article(title, summary, body, publisher, published_at)
  → GPT 기사별 구조화 분석
  → GPT Topic 종합
  → GPT 근거 감사
  → ArticleAnalysisRecord / TopicAnalysisRecord 저장
```

저장된 최신 결과만 다시 확인할 때:

```bash
python -m progcons.cli show-analysis 12
```

기존 NAVER 수집 데이터의 placeholder 언론사명을 URL 기준으로 보정한 뒤 Topic을 다시
만들 수 있습니다. 새로 수집되는 데이터에는 자동 적용됩니다.

```bash
python -m progcons.cli repair-publishers
python -m progcons.cli discover --method tfidf --top-k 5
python -m progcons.cli prepare-feed
```

### 댓글 적재와 통합 관점 분석

파이프라인은 먼저 NAVER 댓글 랭킹에서 실제 NAVER 기사 ID를 확보합니다. 같은 제목의 기존
검색 기사가 있으면 연결하고, 없으면 최소 후보 Article을 생성합니다. 그 다음 모든 댓글을
먼저 내려받지 않고 기사별 댓글 수만 1건짜리 요청으로 확인한 뒤,
`MIN_COMMENTS_PER_ARTICLE` 이상인 기사만 페이지 단위로 수집합니다. 작성자 닉네임이나
프로필은 저장하지 않고 댓글 본문·작성 시각·공감 수·답글 수만 저장합니다.

```bash
# 후보 URL/oid/aid 연결만 점검
python -m progcons.cli collect-comment-candidates

# 후보 확보 → 댓글 수 확인 → 기준 충족 댓글 적재
python -m progcons.cli collect-naver-comments

# TTL을 무시하고 최근 기사 댓글 수를 다시 확인
python -m progcons.cli collect-naver-comments --force
```

후보 수집과 댓글 adapter는 NAVER Developers의 공식 API가 아니라 공개 랭킹 HTML과 NAVER
뉴스 화면이 사용하는 비공개 댓글 웹 응답에 의존하는 **실험용 PoC 기능**입니다. 형식이
예고 없이 바뀔 수 있으며,
배포·상용 운영 전에는 최신 이용약관과 수집 허용 범위를 반드시 확인해야 합니다.
`AUTO_COLLECT_NAVER_COMMENTS=false`로 끌 수 있고, 공식·제휴 API나 내보내기 파일은 기존
JSON/JSONL import 경로로 계속 적재할 수 있습니다.

```bash
python -m progcons.cli import-comments 822 examples/comments.sample.json
python -m progcons.cli prepare-feed
python -m progcons.cli show-home
```

`analyze-opinions 56`과 `show-opinions 56`은 단일 Topic 개발·진단용입니다. 운영 피드에는
`prepare-feed`를 통해 완성된 릴리스만 게시합니다.

운영 피드에는 다음 조건을 모두 만족한 이슈만 게시합니다.

- 연결 기사 중 최소 한 편의 실제 적재 댓글이 분야 최소값 이상이어야 합니다. `MIN_COMMENTS_BY_CATEGORY`가 우선하고 없는 분야는 `MIN_COMMENTS_PER_ARTICLE`을 사용합니다.
- 기본 최소값은 정치·국제·경제·사회 50개, 문화·스포츠·IT·과학 0개입니다.
- 기사 근거와 이슈 가치가 확인되어야 합니다. 기본 `REQUIRE_BOTH_PERSPECTIVES=false`에서는 한쪽·중립·비정치적 이슈도 게시하며 없는 반대 주장을 만들지 않습니다. `true`로 설정할 때만 근거 있는 양측 주장을 요구합니다.

분야별 댓글 기준은 `Article.engagement`가 아니라 `comments` 테이블의 실제 댓글 행 수입니다.
조건을 충족한 기사부터 분석 범위에 포함하며, 그중 반응도가 높은 댓글을
`MAX_COMMENTS_SENT_TO_GPT_PER_TOPIC` 개까지 GPT에 전달합니다. 이 값은 저장할 댓글
개수가 아니라 한 이슈에 연결된 여러 기사 댓글 중 GPT 입력에 사용할 최대 개수입니다.

### Streamlit 화면 확인

자세한 실행 방법은 [`docs/UI_USAGE.md`](UI_USAGE.md)를 참고하세요. API 데이터가
아직 없어도 샘플 화면 모드로 전체 구성을 먼저 확인할 수 있습니다.

```powershell
python -m streamlit run streamlit_app.py
```

화면 검토용으로 `.env`에 `PROGCONS_UI_DEMO_MODE=true`를 설정하고 Streamlit을 실행한 뒤
`http://localhost:8501`을 엽니다. 실제 데이터를 표시할 때에는 값을 `false`로 되돌리고
UI를 재시작합니다.

실제 데이터도 FastAPI 없이 Streamlit에서 DB를 직접 읽습니다. 프로젝트 루트 `.env`의
`DATABASE_URL`을 사용하며, 운영 기본값은 PostgreSQL입니다. SQLite를 명시적으로 사용하는
경우에만 프로젝트 내부 `data/progcons.db`를 사용합니다.

```powershell
python -m streamlit run streamlit_app.py
```

`PROGCONS_UI_FORCE_API=false`라면 API 주소 유무와 무관하게 DB 직접 연결이
기본값이며 FastAPI를 로드하지 않습니다. UI에는 연결 선택 화면을 표시하지 않습니다.
API를 통해 조회하려면 `.env`에 `PROGCONS_API_URL`과 `PROGCONS_UI_FORCE_API=true`를
설정하고 UI를 재시작합니다. API 상태 확인 주소는 [API 사용 가이드](API_USAGE.md#api-상태-확인)를 참고합니다.

기사 검색, 댓글 후보 확보, NAVER 댓글 수 확인·수집, 댓글 inbox 적재, 이슈 탐지, 적격 이슈
분석과 게시까지 한 번에 실행할 때:

```bash
python -m progcons.cli pipeline
```

기본값은 `.env`의 `TOPICS_PER_CATEGORY`이며, 실행할 때만 바꾸려면 `--top-k`를 사용합니다.
`--top-k`는 전체 이슈 수나 수집 기사 수가 아니라 **분야별 최대 이슈 후보 수**입니다.

```bash
# 분야별 최대 10개: 7개 분야라면 전체 최대 70개 후보
python -m progcons.cli pipeline --top-k 10

# 분야별 최대 15개 후보 중 전체 상위 적격 이슈 5개까지만 분석
python -m progcons.cli pipeline --top-k 15 --limit 5
```

`PUBLISHED_TOPICS_PER_CATEGORY`는 댓글 기준을 통과한 후보 중 분야별로 분석·게시할 최대
이슈 수입니다. `--limit`은 그 이후 전체 적격 이슈에 적용되는 일회성 상한입니다. CLI의
`--top-k` 값은 `.env`의 `TOPICS_PER_CATEGORY`보다 우선합니다.

예를 들어 분야별 최대 10개까지 GPT 분석·게시하려면 기존 `.env`를 다음처럼 바꿉니다.

```dotenv
MIN_COMMENTS_PER_ARTICLE=50
PUBLISHED_TOPICS_PER_CATEGORY=10
```

파이프라인은 기사 수집, 댓글 수 사전 확인·수집, inbox 적재, 이슈 탐지,
GPT 분석·게시 진행 상황을 즉시 출력합니다.
GPT 단계에서는 현재 이슈 번호, 세부 분석 단계, 이슈별 소요시간과 예상 남은 시간을
표시합니다. 자동화에서 최종 JSON만 필요할 때는 `--no-progress`를 사용합니다.

계속 운영할 때는 기사·댓글을 즉시 한 번 수집한 뒤 스케줄러를 유지합니다.

```bash
python -m progcons.cli schedule --run-now
```

댓글 파일은 `data/comment_inbox/article-<기사ID>.json` 또는 `.jsonl`로 두면 파이프라인이
자동 적재합니다. 자세한 단계, 결과 상태와 옵션은 [`docs/PIPELINE.md`](PIPELINE.md)를
참고하세요.

사용자 화면에는 분야별 댓글 기준과 근거·이슈 가치 확인을 마친 READY 분석을 표시합니다.
수동 `prepare-feed`는 최신 snapshot을 미리 분석합니다. 스케줄러는 `AUTO_ANALYZE_TOPICS`와 별개로 매 3시간 전체 작업을 실행합니다. 기본 Agent 경로는 최대 두 분야 병렬 수집 후 두 분석 슬롯을 유지하며 완료 보고마다 다음 분야를 투입합니다. 공통 API 동시 2·키 전체 TPM/RPM을 공유합니다. Manager는 family 등록과 각 분야 종료 후 실시간 브리핑·전체 종료 후 주요 이슈를 담당합니다. 현재 시간 예산·병렬 적용·복구는 [15·16회차 수정](CYCLE15_16_PARALLEL_ANALYSIS.md), 일정과 재시작은 [백그라운드 실행](BACKGROUND_JOBS.md)을 참고하세요.

`prepare-feed`는 분석 작업을 DB 큐에 등록한 뒤 worker가 선점합니다. 동일 입력은 다시
GPT를 호출하지 않으며, 적격 이슈가 불변 아티팩트로 준비된 뒤에만 새 피드 릴리스를 한 번에
게시합니다. 한쪽 관점만 확인된 작업은 `excluded`로 종료되며 릴리스 완료를 막지 않습니다.
이 경우 토픽 종합에서 양측 주장을 확인한 직후 댓글 GPT 분석을 생략합니다.
어느 쪽 주장이 없는지는 작업 종료 로그와 `analysis_jobs.error`에 기록됩니다.
`failed`도 예외 종류와 메시지를 같은 로그 및 DB 열에 남깁니다.
완료 출력의 `excluded_reasons`와 `errors`에서 토픽별 사유를 볼 수 있습니다.
분석 중 하나라도 `failed`이면 릴리스는 `building`에 머뭅니다. 성공한 토픽의 분석 기록과
게시 연결은 DB에 저장되지만, 오늘의 피드는 `READY` 릴리스만 읽으므로 아직 표시되지 않습니다.
이때 `retry-feed <release_id>`로 동일 릴리스의 실패 작업만 다시 시도할 수 있습니다.
실패 지점까지 저장된 기사·댓글 분석도 캐시를 재사용합니다. 전체 실행 순서는
[게시 분석 점검과 복구](FEED_RECOVERY.md)를 참고하세요.

```bash
python -m progcons.cli inspect-feed 32
python -m progcons.cli inspect-topic 2674
python -m progcons.cli show-opinions 2674
python -m progcons.cli show-analysis 2689
python -m progcons.cli retry-feed 32 --progress
```

`inspect-feed`는 릴리스의 공개 상태와 토픽별 작업 사유를, `inspect-topic`은 저장된
진보·보수 주장과 부족한 관점을 요약해 보여줍니다. 두 명령은 GPT를 호출하지 않습니다.
`show-opinions`는 댓글을 포함한 전체 관점 결과이며, 최종 저장 전에 실패한 토픽은
결과가 없을 수 있습니다. `show-analysis`는 이미 완료된 중립 분석을 별도로 보여줍니다.
기사별·토픽별 관점 판정 자체는 GPT 결과가 필요하므로 게시 제외 여부를 분석 시작 전에
항상 알 수 있는 것은 아닙니다. 대기 중 입력이 바뀐 작업은 GPT 호출 전에 확인합니다.
단일 Topic 진단용 `analyze-opinions`와 연구 분석은
이 조기 종료를 적용하지 않습니다.

최근 제외·실패 작업의 저장된 사유는 PostgreSQL에서 다음 쿼리로 확인할 수 있습니다.

```sql
SELECT topic_id, status, attempts, error, finished_at
FROM analysis_jobs
WHERE status IN ('excluded', 'failed')
ORDER BY finished_at DESC
LIMIT 30;
```

새 릴리스가 준비되는 동안 사용자는 같은 현지 날짜의 직전 READY 릴리스를 계속 봅니다.
현지 날짜가 바뀌면 전날 릴리스는 오늘 피드에서 제외됩니다.

실제 운영에서는 PostgreSQL을 사용합니다. 기존 `data/progcons.db`의 기사, 댓글, Topic과
모든 GPT 분석 결과는 재분석 없이 이전할 수 있습니다. 전체 절차는
[`docs/POSTGRES_MIGRATION.md`](POSTGRES_MIGRATION.md)를 참고하세요.

### FastAPI 실행 및 사용

설치부터 Postman 요청, 응답 필드와 오류 해결까지 포함한 전체 설명은
[`docs/API_USAGE.md`](API_USAGE.md)를 참고하세요.

FastAPI는 수집기 자체가 아니라, 이미 수집·군집화된 DB를 Article Analysis와
사용자 화면에 연결하는 선택적 인터페이스입니다. 구현 파일은
`src/progcons/api.py`이며 다음 순서로 연결됩니다.

```mermaid
flowchart TD
    A["CLI collect · discover"] --> B["Article · Topic DB"]
    B --> C["FastAPI · api.py"]
    C --> D["ArticleAnalysisWorkflow"]
    D --> E["GPT API · Analysis DB"]
    E --> C
    C --> F["Swagger UI · Front-end"]
```

프로젝트 루트에서 API 의존성을 설치하고 서버를 실행합니다.

```bash
python -m pip install -e ".[api]"
python -m uvicorn progcons.api:app --reload
```

서버가 실행되면 다음 주소를 사용합니다.

| 주소 | 역할 |
|---|---|
| `http://127.0.0.1:8000/docs` | Swagger UI에서 API를 직접 실행 |
| `http://127.0.0.1:8000/redoc` | 읽기용 API 문서 |
| `POST /topics/{topic_id}/analysis` | DB의 Topic과 기사를 GPT로 분석하고 결과 저장 |
| `GET /topics/{topic_id}/analysis` | 저장된 최신 Topic 분석 결과 조회 |
| `GET /articles/{article_id}/analysis` | 저장된 최신 기사 분석 결과 조회 |
| `GET /home` | 현지 날짜 또는 `briefing_date`의 최신 READY 최대 5건과 분야별 지난 이슈 조회 |
| `GET /topics/{topic_id}` | 이슈와 연결 기사·댓글 수 조회 |
| `POST /articles/{article_id}/comments/import` | 허용된 댓글 데이터 적재 |
| `POST /topics/{topic_id}/opinion-analysis` | 기사·댓글 관점 통합 분석 |
| `GET /topics/{topic_id}/opinion-analysis` | 주장의 근거 링크와 키워드 graph 데이터 조회 |
| `GET /topics/{topic_id}/article-framings` | 내부 검증용 개별 기사 P/C/N 판정 조회 |

FastAPI는 `collect`나 `discover`를 대신 실행하지 않습니다. 먼저 아래처럼 데이터를
준비하고 `discover` 출력에서 `topic_id`를 확인해야 합니다.

```bash
python -m progcons.cli collect
python -m progcons.cli discover --method tfidf --top-k 5
python -m uvicorn progcons.api:app --reload
```

예를 들어 `topic_id=12`라면 PowerShell에서 분석을 요청합니다.

```powershell
Invoke-RestMethod -Method Post `
  "http://127.0.0.1:8000/topics/12/analysis?force=false&verify=true"
```

저장된 결과를 다시 조회할 때는 GPT를 재호출하지 않습니다.

```powershell
Invoke-RestMethod -Method Get `
  "http://127.0.0.1:8000/topics/12/analysis"
```

`POST`에는 `.env`의 `OPENAI_API_KEY`가 필요하지만, 저장 결과를 읽는 `GET`에는
OpenAI 호출이 발생하지 않습니다. Streamlit 화면은 기본적으로 FastAPI 없이 DB와
서비스 계층을 직접 사용하며, 외부 연동을 검증할 때만 FastAPI 모드로 전환할 수 있습니다.

GPT 호출은 OpenAI 공식 Python SDK의 Responses API와 Pydantic Structured Outputs를 사용합니다.

## 5. Article 및 Opinion Analysis 결과

기사별 결과에는 한 줄 요약, 핵심 사실, 중요성, 인용 주체별 주장, 수치, 개체, 미확인 질문이 들어갑니다. 기사 원문은 `P001`, `P002` 단위로 나뉘며 각 결과 문장이 해당 ID를 포함해야 저장됩니다.

Topic 결과에는 30초 요약, 공통 확인 사실, 평가가 갈리는 쟁점, 미확인 질문, 타임라인, source별 강조 차이가 들어갑니다. Topic의 evidence는 `A<article_id>:P###` 형식입니다.

동일한 `content_hash + model + prompt_version` 결과는 다시 호출하지 않고 캐시합니다. Topic에 포함된 기사 집합이 바뀌면 `article_set_hash`가 달라져 새 분석을 생성합니다.

Opinion 결과에는 다음 항목이 추가됩니다.

- 사용자가 바로 비교할 수 있는 진보적 입장과 보수적 입장
- 각 입장을 그렇게 분류한 가치·정책 우선순위 설명
- 관점과 분리된 핵심 확인 사실
- 주장별 기사 ID와 `A<article_id>:P###` 근거
- 근거 원문, 언론사, 기사 제목과 URL을 포함한 `citations`
- 댓글별 관련도, 대상, 입장, orientation, theme, keyword
- 워드클라우드용 `keyword_impacts`와 Knowledge Graph용 `keyword_relations`

키워드 영향력은 GPT가 직접 결정하지 않고 다음 요소를 코드로 결합합니다.

\[
K = 0.30F + 0.25E + 0.20R + 0.15D + 0.10C
\]

- `F`: 진영 내 댓글 빈도
- `E`: 공감·답글 반응
- `R`: 현재 이슈와의 관련도
- `D`: 반대 진영과 비교한 고유성
- `C`: 댓글 분류 신뢰도

## 6. Issue Score

각 카테고리 내 점수는 다음처럼 계산됩니다.

\[
I = 0.35V + 0.25G + 0.20D + 0.20E
\]

- `V`: 해당 cluster 기사 수
- `G`: 최근 6시간 기사량과 직전 6시간 기사량의 증가율
- `D`: 서로 다른 언론사 수
- `E`: 댓글/조회 등 engagement 합계. 아직 수집하지 않으면 0

각 값은 동일 카테고리·동일 snapshot의 cluster들 사이에서 0~1로 정규화됩니다. 첫 PoC에서 engagement가 없다면 실질적으로 V/G/D가 순위를 결정합니다. 댓글 수집기를 추가한 뒤 E가 활성화됩니다.

## 7. 2주 실험 운영안

1. 첫날: source URL, 약관, robots.txt, selector를 검증합니다.
2. 매 3시간: Manager와 7개 분야 Agent가 탐색·수집·탐지·분석을 수행합니다.
3. 분야별 READY는 선택 날짜 전체에 최신순으로 누적 표시하고 Manager가 해당 분야의 실시간 브리핑과 주요 Top5·문단을 확정합니다. 경계 준비 회차는 다음 6시간 브리핑 시작 시각에 공개합니다. [새 운영 절차](CATEGORY_AGENTS_UPGRADE.md)를 따릅니다.
4. 매일 운영자가 주요 Top5·분야별 날짜 전체 게시 목록과 source 실패율을 보고서로 점검·보관합니다. 별도의 분야 Top5 자동 저장 작업을 뜻하지 않습니다.
5. 14일 후: 일자별 topic을 연결해 이슈 생명주기와 source별 coverage를 비교합니다.

PoC 성공 기준 예시는 다음과 같습니다.

- 수집 성공률 95% 이상
- 중복률 10% 이하
- 주요 Top5·분야별 게시 표본 중 사람이 보기에 타당한 이슈 비율 80% 이상
- 서로 다른 언론사 3개 이상이 포함된 topic 비율
- BIGKinds 등 외부 benchmark의 주요 이슈와 겹치는 비율

## 8. 현재 한계와 다음 코드

- 네이버 검색 결과만으로 원 발행 언론사를 완전히 정규화하려면 도메인→언론사 매핑이 추가로 필요합니다.
- 한국어 형태소 분석을 넣으면 TF-IDF keyword 품질이 좋아집니다.
- 동일 이슈의 날짜 간 연결(topic lifecycle)은 다음 모듈에서 구현해야 합니다.
- NAVER 댓글 adapter는 비공개 웹 응답에 의존하는 PoC이므로 운영용 공식·제휴 데이터 adapter로 교체할 수 있게 공통 import 계층을 유지합니다.
- Streamlit PoC 화면까지 구현되어 있으며, 운영용 React/Vue 전환 시에도 동일한 API 계약을 사용할 수 있습니다.
- LLM 자체 확신 점수는 신뢰도로 사용하지 않습니다. 대신 근거 ID 유효성, citation 감사, 독립 source 수와 충돌 상태를 UI에 표시합니다.

## 테스트

```bash
python -m pytest -q
python -m ruff check src tests scripts_run_demo.py streamlit_app.py
```
