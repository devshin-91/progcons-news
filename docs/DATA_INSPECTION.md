# PostgreSQL·Redis 데이터 조회 가이드

> `.env.example`의 `RIGHTS_PROFILE=research`는 기존 비공개 수집·분석을 실행합니다. 외부 공개 전에는 [출처별 이용 조건](PORTFOLIO_RIGHTS.md)과 [임시 데이터 보관 정책](DATA_RETENTION.md)을 확인하세요. 가상 데모는 `RIGHTS_PROFILE=portfolio`입니다.


프로젝트 루트에서 실행한다. PostgreSQL이 원본이며 Redis는 공개 화면 응답의 임시 캐시다. 연구 코호트의 등록·댓글 판정·점수도 PostgreSQL에 저장된다. `data/research-report.json` 등은 DB에서 만든 파일 스냅샷으로 따로 보관해야 한다. 버전 교체 시에는 [누적 데이터 보존 안내](UPGRADE_DATA_PRESERVATION.md)를 따른다. 아래 SQL은 `src/progcons/models.py`의 현재 테이블·컬럼을 기준으로 하며 모두 조회 전용이다. Redis를 채우는 `warm-feed-cache` 명령은 캐시 상태를 변경한다.

## 연결과 실행

먼저 앱이 바라보는 DB를 확인한다. `db-info`에는 비밀번호가 가려져 나온다.

```bash
python -m progcons.cli db-info
```

Docker PostgreSQL이면 운영체제와 관계없이 다음 명령으로 `psql`에 들어간다. `.env`에서 `POSTGRES_USER`와 `POSTGRES_DB`를 바꿨다면 해당 이름으로 치환한다. 아래 SQL 블록을 그대로 붙여넣거나 pgAdmin의 Query Tool에서 실행한다.

```bash
docker compose exec db psql -U progcons -d progcons
```

Windows에 PostgreSQL을 직접 설치했다면 PowerShell에서 다음처럼 접속한다. 접속 암호는 프롬프트에 입력한다. Linux의 호스트 설치 환경도 `psql` 명령 형식은 같다.

```powershell
psql -h 127.0.0.1 -p 5432 -U progcons -d progcons
```

`psql` 내부에서는 `\conninfo`로 연결 대상을, `\dt`로 테이블 목록을, `\d topics`처럼 `\d 테이블명`으로 컬럼을 확인한다. `\x auto`는 긴 JSON·문자열의 표시 방식을 자동 전환한다. 종료는 `\q`. pgAdmin에서는 아래의 `\` 명령을 SQL로 실행할 수 없으며, Query Tool의 연결 서버·DB를 먼저 확인한다. 서버가 다른 곳에 있다면 호스트와 포트를 그 환경에 맞춘다. `DATABASE_URL`과 Compose의 DB 설정이 서로 다른 DB를 가리킬 수 있으므로 조회 전 `db-info`와 `\conninfo`를 대조한다.

### 테이블 지도

| 영역 | 테이블 | 연결·핵심 값 |
| --- | --- | --- |
| 수집 | `collection_runs`, `articles`, `article_platform_refs`, `comments` | 수집 실행, 기사, 플랫폼별 참조·댓글 수, 원댓글 (`comments.article_id`) |
| 판정·이슈 | `issue_decisions`, `topics`, `topic_articles` | 차단·보류·중복 판정, 스냅샷 이슈, 기사 연결 |
| 기사·댓글 분석 | `article_analyses`, `topic_analyses`, `article_framing_analyses`, `comment_analyses`, `topic_opinion_analyses` | 각 분석 결과와 `status`, `model`, JSON 텍스트 |
| 게시 | `feed_releases`, `analysis_jobs`, `topic_analysis_artifacts`, `topic_publications` | 릴리스, 작업, 완성된 화면 묶음, 게시 연결 |
| 연구 | `research_cohort_topics`, `research_topic_families`, `research_analysis_jobs`, `comment_analyses`, `topic_polarization_metrics` (+ `topics`, `topic_articles`, `articles`, `comments`) | 코호트 등록, 독립 family, 원댓글, 판정 작업, 댓글별 JSON 판정, Division·Severity·복합 점수 JSON |
| 선택 데이터 | `publisher_profiles` | 언론사별 선택적 사전 정보; 실제 기사 관점 분석과 다름 |

## 명령어로 바로 확인

아래 CLI는 프로젝트 `.env`의 DB를 사용한다. `inspect-*`, `show-*`, `*-status`, `*-audit`, `*-report`는 저장된 내용을 조회하며 GPT를 호출하지 않는다.

```bash
python -m progcons.cli source-coverage
python -m progcons.cli inspect-topic 1003
python -m progcons.cli inspect-feed 32
python -m progcons.cli show-home
python -m progcons.cli decision-status
python -m progcons.cli decision-audit --limit 50
python -m progcons.cli research-status
python -m progcons.cli research-family-audit
python -m progcons.cli research-report --limit 10
python -m progcons.cli research-report > "data/research-report-$(date -u +%Y%m%dT%H%M%SZ).json"
```

위 파일명 명령은 Ubuntu Bash 예시다. Windows PowerShell에서는 `data/research-report-20260928T120000Z.json`처럼 날짜를 직접 지정할 수 있다. 고정된 파일명으로 `>`를 반복하면 이전 보고서가 덮어써진다.
`1003`은 Topic ID, `32`는 릴리스 ID 예시다. `research-report`의 특정 Topic은 출력 JSON의 `families` 구조를 확인해 필터링하거나 아래 SQL을 사용한다. CLI 옵션은 `python -m progcons.cli <명령> --help`로 확인한다.
`research-status`의 `mean_combined_severity_score`와 `mean_combined_severity_ci`는 현재 설정의 독립 family에 대한 집계다. `research-report --limit 10`은 **표시 행만** 자르며, 전체 요약은 그대로다. 200개 연구 결과 파일을 만들 때는 `--limit` 없이 저장한다.

## PostgreSQL 조회 SQL

아래의 `:topic_id` 같은 치환 변수는 **psql 전용**이다. 먼저 `\set topic_id 1003`을 입력한다. pgAdmin에서는 변수 구문 `:topic_id`를 실제 정수 `1003`으로 바꿔 실행한다. 결과가 여러 건이면 `created_at DESC, id DESC` 순으로 최신 기록을 고른다. 시간 컬럼은 DB 세션의 시간대로 표시될 수 있다.

### 기존 PostgreSQL과 코드의 테이블 확인

v4 연구 변경은 **테이블·컬럼을 추가하지 않는다.** 댓글의 `article_relevance`는
`comment_analyses.result_json` 텍스트 안에, 복합 점수는
`topic_polarization_metrics.components_json` 텍스트 안에 저장한다. 아래 조회는
현재 DB가 사용하는 필수 테이블과 컬럼의 존재만 확인하며 데이터를 바꾸지 않는다.

```sql
SELECT to_regclass('public.articles') AS articles,
       to_regclass('public.comments') AS comments,
       to_regclass('public.research_cohort_topics') AS research_cohort_topics,
       to_regclass('public.comment_analyses') AS comment_analyses,
       to_regclass('public.topic_polarization_metrics') AS topic_polarization_metrics,
       to_regclass('public.research_topic_families') AS research_topic_families,
       to_regclass('public.research_analysis_jobs') AS research_analysis_jobs;

SELECT table_name, column_name, data_type
FROM information_schema.columns
WHERE table_schema = 'public'
  AND ((table_name = 'comment_analyses' AND column_name IN
         ('topic_id','comment_id','model','prompt_version','result_json'))
    OR (table_name = 'topic_polarization_metrics' AND column_name IN
         ('topic_id','input_hash','metric_version','division_score',
          'severity_score','components_json')))
ORDER BY table_name, column_name;
```

첫 쿼리의 `NULL`은 그 테이블이 없다는 뜻이다. 이 프로젝트의 일반 CLI·scheduler는
SQLAlchemy `create_all`로 **없는 테이블을 생성**하지만, 이미 있는 테이블에 새 컬럼을
추가하거나 옛 스키마를 변경하지는 않는다. API는 시작할 때 스키마를 만들지 않는다.
`db-info`는 설정 출력만 하지만 `research-status`는 일반 CLI 초기화 과정에서 누락
테이블을 만들 수 있으므로, 교체 직후 순수 조회로 테이블 존재를 확인하려면 이 SQL을
먼저 실행한다. 단계별 명령은 [덮어쓴 직후 코호트 DB 확인](UPGRADE_DATA_PRESERVATION.md#같은-경로에-덮어쓴-직후-코호트-db-확인-명령)을 따른다.
오래된 DB에서 공개용 테이블·컬럼까지 다르다면 자동 수정을 가정하지 말고 현재 DB의
백업과 `\d <테이블명>` 결과를 확인한다. `migrate-postgres`는 SQLite→PostgreSQL 복사
명령이며 기존 PostgreSQL 스키마 업그레이드 명령이 아니다.

### 전체 규모와 최근 수집

```sql
SELECT 'articles' AS name, count(*) AS rows FROM articles
UNION ALL SELECT 'comments', count(*) FROM comments
UNION ALL SELECT 'topics', count(*) FROM topics
UNION ALL SELECT 'topic_publications', count(*) FROM topic_publications
UNION ALL SELECT 'research_topic_families', count(*) FROM research_topic_families
UNION ALL SELECT 'topic_polarization_metrics', count(*) FROM topic_polarization_metrics;

SELECT id, source_id, status, fetched_count, inserted_count,
       started_at, finished_at, left(error, 200) AS error
FROM collection_runs ORDER BY started_at DESC, id DESC LIMIT 30;

SELECT source_kind, category, count(*) AS articles,
       max(collected_at) AS last_collected
FROM articles GROUP BY source_kind, category ORDER BY source_kind, articles DESC;

SELECT id, source_kind, category, publisher, left(title, 120) AS title,
       published_at, collected_at, engagement, url
FROM articles ORDER BY collected_at DESC, id DESC LIMIT 30;
```

`engagement`는 기사에 기록된 값이며 실제 저장된 댓글 수는 별도로 집계한다.

### 이슈·기사·원댓글

```sql
\set topic_id 1003

SELECT id, category, label, snapshot_at, article_count, publisher_count,
       issue_score, volume_score, growth_score, diversity_score, engagement_score
FROM topics WHERE id = :topic_id;

SELECT a.id AS article_id, a.publisher, left(a.title, 120) AS title,
       a.url, a.published_at, count(c.id) AS stored_comments
FROM topic_articles ta
JOIN articles a ON a.id = ta.article_id
LEFT JOIN comments c ON c.article_id = a.id
WHERE ta.topic_id = :topic_id
GROUP BY a.id, a.publisher, a.title, a.url, a.published_at
ORDER BY stored_comments DESC, a.published_at DESC;

SELECT c.id, c.article_id, c.platform, c.posted_at, c.like_count,
       left(c.body, 180) AS comment_excerpt
FROM comments c JOIN topic_articles ta ON ta.article_id = c.article_id
WHERE ta.topic_id = :topic_id
ORDER BY c.like_count DESC, c.id DESC LIMIT 30;

SELECT r.article_id, r.platform, r.external_id, r.comment_count,
       r.status, r.checked_at, left(r.last_error, 160) AS last_error
FROM article_platform_refs r
JOIN topic_articles ta ON ta.article_id = r.article_id
WHERE ta.topic_id = :topic_id ORDER BY r.article_id, r.platform;
```

`article_platform_refs.comment_count`는 플랫폼 참조에 기록된 수다. DB의 원댓글 건수는 `comments`를 센 값이다. 여러 Topic이 같은 기사를 공유할 수 있으므로 전체 원댓글 수를 합산할 때는 기사 중복을 조심한다.

### 릴리스·게시·작업 실패

```sql
SELECT id, status, expected_count, ready_count, snapshot_at,
       created_at, published_at
FROM feed_releases ORDER BY id DESC LIMIT 20;

SELECT p.id AS publication_id, p.release_id, p.topic_id, t.label,
       p.artifact_id, p.published_at
FROM topic_publications p
JOIN feed_releases r ON r.id = p.release_id
JOIN topics t ON t.id = p.topic_id
WHERE r.status = 'ready'
ORDER BY p.published_at DESC, p.id DESC LIMIT 50;

SELECT j.id, j.release_id, j.topic_id, t.label, j.status, j.attempts,
       j.force_recompute, left(j.error, 250) AS reason,
       j.created_at, j.started_at, j.finished_at
FROM analysis_jobs j JOIN topics t ON t.id = j.topic_id
ORDER BY j.id DESC LIMIT 50;

SELECT status, count(*) AS jobs FROM analysis_jobs
GROUP BY status ORDER BY jobs DESC;

SELECT a.id, a.topic_id, a.status, a.opinion_record_id, a.created_at,
       left(a.bundle_json, 300) AS bundle_excerpt
FROM topic_analysis_artifacts a
WHERE a.topic_id = :topic_id ORDER BY a.id DESC LIMIT 10;
```

`analysis_jobs.status`의 사유는 `error`에 저장된다. `topic_publications` 자체의 존재만으로 현재 공개 화면에 표시된다고 단정하지 말고, 위처럼 `feed_releases.status = 'ready'`를 함께 확인한다. 릴리스별 현황은 `inspect-feed <release_id>`가 더 간단하다.

### 저장된 분석 결과

```sql
SELECT id, article_id, model, prompt_version, status, created_at,
       jsonb_pretty(result_json::jsonb) AS result
FROM article_analyses
WHERE article_id IN (SELECT article_id FROM topic_articles WHERE topic_id = :topic_id)
ORDER BY created_at DESC, id DESC LIMIT 5;

SELECT id, model, prompt_version, status, created_at,
       jsonb_pretty(result_json::jsonb) AS result
FROM topic_analyses WHERE topic_id = :topic_id
ORDER BY created_at DESC, id DESC LIMIT 5;

SELECT id, model, prompt_version, status, created_at,
       result_json::jsonb #> '{framing,progressive_claims}' AS progressive_claims,
       result_json::jsonb #> '{framing,conservative_claims}' AS conservative_claims,
       result_json::jsonb -> 'orientation_counts' AS orientation_counts
FROM topic_opinion_analyses WHERE topic_id = :topic_id
ORDER BY created_at DESC, id DESC LIMIT 5;

SELECT id, article_id, model, status, created_at,
       left(result_json, 300) AS result_excerpt
FROM article_framing_analyses WHERE topic_id = :topic_id
ORDER BY created_at DESC, id DESC LIMIT 20;

SELECT id, comment_id, model, status, created_at,
       left(result_json, 300) AS result_excerpt
FROM comment_analyses WHERE topic_id = :topic_id
ORDER BY created_at DESC, id DESC LIMIT 20;
```

JSON은 테이블에서 `Text`로 저장된다. `::jsonb` 조회는 해당 값이 올바른 JSON일 때 작동한다. 분석 상태와 양측 주장의 간단한 요약은 `inspect-topic <topic_id>`로 볼 수 있다.

### 중복·제외 판정

```sql
SELECT stage, decision, reason_code, count(*) AS records,
       sum(hit_count) AS total_hits
FROM issue_decisions GROUP BY stage, decision, reason_code
ORDER BY records DESC LIMIT 50;

SELECT id, stage, entity_type, decision, reason_code,
       left(reason_detail, 200) AS detail, article_id, topic_id,
       similarity_method, similarity_score, similarity_threshold,
       blocks_collection, blocks_analysis, terminal, retry_after,
       hit_count, last_seen_at
FROM issue_decisions ORDER BY last_seen_at DESC, id DESC LIMIT 50;

SELECT id, stage, decision, reason_code, reason_detail,
       matched_decision_id, matched_family_key, similarity_score,
       blocks_analysis, updated_at
FROM issue_decisions WHERE topic_id = :topic_id
ORDER BY updated_at DESC, id DESC LIMIT 30;
```

이 테이블은 버전별 판정 이력을 포함한다. `count(*)`는 고유 이슈 수가 아니고 `hit_count`는 재사용 횟수다. 현재 적용 판정과 사유를 요약하려면 `decision-status` 또는 `decision-audit` CLI를 사용한다.

### 연구 코호트·family·지표

연구를 한 번도 진행하지 않았다면 판정·지표의 행 수가 0일 수 있다. 테이블이
없으면 위 `to_regclass` 결과가 `NULL`이다. 테이블이 있는데 행이 0이면
DB 연결 대상과 등록·분석 실행 이력을 확인한다. 이 쿼리는 PostgreSQL 원본의
**실제 저장 행 수**를 조회하며, JSON 보고서 파일이 있는지 여부와 다르다.

```sql
SELECT 'research_cohort_topics' AS table_name, count(*) AS rows FROM research_cohort_topics
UNION ALL SELECT 'research_topic_families', count(*) FROM research_topic_families
UNION ALL SELECT 'research_analysis_jobs', count(*) FROM research_analysis_jobs
UNION ALL SELECT 'topic_polarization_metrics', count(*) FROM topic_polarization_metrics
UNION ALL SELECT 'research_comment_judgements', count(*) FROM comment_analyses
WHERE prompt_version LIKE 'research-comment-judgement-%';

-- 버전별 댓글 판정과 점수: 구버전 기록과 v4 결과를 구별한다.
SELECT prompt_version, model, status, count(*) AS judgements
FROM comment_analyses WHERE prompt_version LIKE 'research-comment-judgement-%'
GROUP BY prompt_version, model, status ORDER BY prompt_version, model, status;

SELECT metric_version, status, count(*) AS results,
       count(*) FILTER (WHERE division_score IS NOT NULL AND severity_score IS NOT NULL) AS with_scores
FROM topic_polarization_metrics
GROUP BY metric_version, status ORDER BY metric_version, status;
```

아래 쿼리는 등록 Topic과 대표 family를 연결한다. `research_cohort_topics`에는
중복 병합된 Topic도 남으므로 `count(*)`를 독립 family 수로 해석하지 않는다.

```sql
SELECT status, count(*) AS topic_records FROM research_cohort_topics
GROUP BY status ORDER BY topic_records DESC;

SELECT status, count(*) AS families FROM research_topic_families
GROUP BY status ORDER BY families DESC;

SELECT f.family_key, f.representative_topic_id AS topic_id, f.label,
       f.member_count, f.status, f.reason, f.raw_comment_count,
       f.analyzed_comment_count, f.last_seen_at
FROM research_topic_families f
ORDER BY f.last_seen_at DESC, f.id DESC LIMIT 50;

SELECT c.topic_id, c.topic_family_key, c.status, c.reason,
       c.raw_comment_count, c.analyzed_comment_count,
       f.status AS family_status, f.member_count
FROM research_cohort_topics c
LEFT JOIN research_topic_families f ON f.family_key = c.topic_family_key
WHERE c.topic_id = :topic_id ORDER BY c.id DESC;

SELECT m.id, m.topic_id, m.metric_version, m.status,
       m.n_total, m.n_relevant, m.n_progressive, m.n_conservative, m.n_neutral,
       m.division_score, m.division_ci_low, m.division_ci_high,
       m.severity_score, m.severity_ci_low, m.severity_ci_high,
       m.components_json::jsonb ->> 'combined_severity_score' AS combined_severity_score,
       m.components_json::jsonb -> 'combined_severity_ci' AS combined_severity_ci,
       m.components_json::jsonb ->> 'off_topic_share' AS off_topic_share,
       m.components_json::jsonb ->> 'off_topic_political' AS off_topic_political_share,
       m.components_json::jsonb ->> 'off_topic_hostile_share' AS off_topic_hostile_share,
       m.components_json::jsonb ->> 'n_article_relevant' AS n_article_relevant,
       m.components_json::jsonb ->> 'n_unjudged' AS n_unjudged,
       m.components_json::jsonb ->> 'model' AS judge_model,
       m.components_json::jsonb ->> 'prompt_version' AS judge_prompt,
       m.components_json::jsonb AS components, m.created_at
FROM topic_polarization_metrics m
WHERE m.topic_id = :topic_id ORDER BY m.created_at DESC, m.id DESC;

SELECT j.id, j.family_key, j.topic_id, j.status, j.attempts,
       left(j.error, 250) AS error, j.started_at, j.finished_at
FROM research_analysis_jobs j ORDER BY j.id DESC LIMIT 30;
```

특정 Topic의 원댓글과 연구 판정·점수를 함께 추적하려면 `\set topic_id 1003`을 입력한다.
pgAdmin에서는 `:topic_id`를 실제 숫자로 치환한다. 댓글 자체는 `comments`에 저장되며
`comment_analyses.result_json`은 댓글에 대한 판정 결과다.

```sql
SELECT t.id AS topic_id, t.label, c.status AS cohort_status, c.reason,
       c.topic_family_key, f.representative_topic_id, f.status AS family_status,
       count(DISTINCT ta.article_id) AS linked_articles,
       count(DISTINCT cm.id) AS stored_comments
FROM topics t
LEFT JOIN research_cohort_topics c ON c.topic_id = t.id
LEFT JOIN research_topic_families f ON f.family_key = c.topic_family_key
LEFT JOIN topic_articles ta ON ta.topic_id = t.id
LEFT JOIN comments cm ON cm.article_id = ta.article_id
WHERE t.id = :topic_id
GROUP BY t.id, t.label, c.status, c.reason, c.topic_family_key,
         f.representative_topic_id, f.status;

SELECT ca.id, ca.comment_id, ca.model, ca.prompt_version, ca.status,
       ca.result_json::jsonb ->> 'article_relevance' AS article_relevance,
       ca.result_json::jsonb ->> 'orientation' AS orientation,
       ca.result_json::jsonb ->> 'hostility_level' AS hostility_level,
       ca.created_at
FROM comment_analyses ca
WHERE ca.topic_id = :topic_id AND ca.prompt_version LIKE 'research-comment-judgement-%'
ORDER BY ca.created_at DESC, ca.id DESC LIMIT 30;
```

`research_cohort_topics`는 Topic 단위 기록이고 `research_topic_families`는 중복을 합친 독립 이슈다. v4의 `n_relevant`는 기사 관련 댓글 수가 아니라 유효 판정 댓글 수다. 실제 기사 관련 댓글 수는 `components_json::jsonb ->> 'n_article_relevant'`로 조회한다. 지표 테이블에는 입력 해시와 버전에 따라 같은 Topic의 여러 기록이 존재할 수 있다. 전체 목표 진행률과 평균은 단순 테이블 평균 대신 `research-status`·`research-report`의 현재 집계 규칙을 사용한다. `division_score`가 `NULL`인 경우 상태와 `components`를 함께 확인한다.

#### 현재 버전의 family별 복합 점수

다음 쿼리는 **대표 Topic당 최신 v4 기록**을 조회한다. `gpt-5-mini`는 실제 `.env`의 `RESEARCH_JUDGE_MODEL`로 바꾼다. 모델·프롬프트·표본 버전을 함께 제한해 서로 다른 연구 실험을 섞지 않는다. 점수 내림차순은 표본 안에서만 비교하며 검증된 위험 등급 순위는 아니다.

```sql
SELECT f.family_key, f.category, f.label, f.representative_topic_id,
       m.n_total, m.n_relevant AS n_judged_v4,
       (m.components_json::jsonb ->> 'n_article_relevant')::integer AS n_article_relevant,
       m.division_score, m.severity_score,
       (m.components_json::jsonb ->> 'combined_severity_score')::double precision AS combined_score,
       m.components_json::jsonb -> 'combined_severity_ci' AS combined_ci,
       (m.components_json::jsonb ->> 'off_topic_political')::double precision AS political_drift,
       (m.components_json::jsonb ->> 'off_topic_hostile_share')::double precision AS joint_drift_hostility
FROM research_topic_families f
JOIN LATERAL (
    SELECT m.* FROM topic_polarization_metrics m
    WHERE m.topic_id = f.representative_topic_id
      AND m.metric_version = 'division-severity-v4'
      AND m.components_json::jsonb ->> 'model' = 'gpt-5-mini'
      AND m.components_json::jsonb ->> 'prompt_version' = 'research-comment-judgement-v2'
      AND m.components_json::jsonb ->> 'sampling_version' = 'comment-rich-articles-v1'
    ORDER BY m.created_at DESC, m.id DESC LIMIT 1
) m ON true
WHERE m.status IN ('scored', 'one_sided')
  AND m.division_score IS NOT NULL AND m.severity_score IS NOT NULL
  AND m.components_json::jsonb ->> 'combined_severity_score' IS NOT NULL
ORDER BY combined_score DESC, f.family_key LIMIT 50;
```

`one_sided`도 포함한다. 이 SQL은 행 검사와 정렬용이다. 같은 family의 여러 Topic이나 구버전 점수를 단순 평균하지 말고 전체 완료 수·평균·신뢰구간은 `research-status`/`research-report`를 사용한다.

#### 특정 Topic의 댓글별 판정 확인

`\set topic_id 1003`을 먼저 실행한다. 아래 값은 **모델이 판정한 정도**이며, `article_relevance < 0.65`도 v4 점수에서 자동 제외되지 않는다. 본문과 요약이 모두 없는 기사는 연구 표본에서 제외된다. `result_json`에는 분석 당시의 기사 맥락 hash가 있으며, 최신 기사/표본과 일치하는지는 CLI의 연구 재계산 규칙으로 확인한다.

```sql
WITH latest AS (
    SELECT DISTINCT ON (ca.comment_id)
           ca.comment_id, ca.result_json::jsonb AS result, ca.created_at
    FROM comment_analyses ca
    JOIN comments c ON c.id = ca.comment_id
    WHERE ca.topic_id = :topic_id
      AND ca.prompt_version = 'research-comment-judgement-v2'
      AND ca.model = 'gpt-5-mini'
      AND ca.content_hash = c.content_hash
    ORDER BY ca.comment_id, ca.created_at DESC, ca.id DESC
)
SELECT c.id AS comment_id, c.article_id, left(a.title, 100) AS article_title,
       left(c.body, 180) AS comment_excerpt,
       (l.result ->> 'article_relevance')::double precision AS article_relevance,
       (l.result ->> 'issue_relevance')::double precision AS issue_relevance,
       l.result ->> 'orientation' AS orientation,
       (l.result ->> 'confidence')::double precision AS confidence,
       l.result ->> 'theme' AS theme,
       (l.result ->> 'hostility_level')::integer AS hostility,
       (l.result ->> 'personal_insult_level')::integer AS personal_insult,
       (l.result ->> 'group_attack_level')::integer AS group_attack,
       (l.result ->> 'threat_level')::integer AS threat
FROM latest l
JOIN comments c ON c.id = l.comment_id
JOIN articles a ON a.id = c.article_id
ORDER BY article_relevance ASC NULLS LAST, comment_id LIMIT 100;
```

## Redis 조회와 사용

`docs/FEED_CACHE.md`에 캐시 갱신 흐름이 있다. 로컬 Compose에서 Redis만 필요하면 `docker compose up -d redis`; Docker DB도 쓴다면 `docker compose up -d db redis`. 앱의 `.env`에는 `REDIS_URL=redis://127.0.0.1:6379/0`을 설정하고 API·UI·worker를 재시작한다. `REDIS_URL=`이면 앱은 DB를 직접 조회한다. Redis가 비어도 게시 데이터는 PostgreSQL에 남는다.

```bash
docker compose ps redis
docker compose exec -T redis redis-cli PING
python -m progcons.cli warm-feed-cache
```

`PONG`은 Redis 서버 응답이고, `warm-feed-cache`의 `{"status":"warmed","warmed":3}`는 카테고리당 5·6·100개의 홈 목록 세 종류를 준비했다는 뜻이다. `disabled`면 Redis를 사용하지 않고 DB에서 읽는다. `unavailable`이면 연결을 확인한다. 앱과 worker가 동일한 PostgreSQL에 서로 다른 URL로 접속한다면 동일한 `FEED_CACHE_NAMESPACE`를 지정할 수 있다. 서로 다른 DB에는 다른 namespace를 써야 한다. namespace가 비어 있으면 `DATABASE_URL`을 이용한다.

Compose 안의 `redis-cli`는 Redis 컨테이너의 DB 0에 연결한다. `.env`의 `REDIS_URL` 끝이 `/1` 등이라면 아래 모든 `redis-cli` 호출에 `-n 1`을 넣어 같은 DB를 조회한다. `REDIS_PORT`로 호스트 포트만 바꿔도 컨테이너 안에서는 기본 6379를 사용한다. 별도 Redis 서버·인증·TLS 구성에서는 해당 서버의 `redis-cli` 연결 옵션을 적용한다.

### 캐시 키와 조회 명령

```bash
docker compose exec -T redis redis-cli --scan --pattern 'progcons:home-v9-date-visibility:*'
docker compose exec -T redis redis-cli --scan --pattern 'progcons:home-v9-date-visibility:*:generation'
docker compose exec -T redis redis-cli INFO memory
docker compose exec -T redis redis-cli INFO stats
docker compose exec -T redis redis-cli DBSIZE
```

조회된 키 하나를 복사해 `<KEY>`를 교체한다. 키가 검색되지 않으면 Redis DB 번호, 앱의 `REDIS_URL`, namespace, 캐시 사용 시점과 `warm-feed-cache` 결과를 확인한다.

```bash
docker compose exec -T redis redis-cli TYPE '<KEY>'
docker compose exec -T redis redis-cli TTL '<KEY>'
docker compose exec -T redis redis-cli --raw GET '<KEY>'
```

화면 결과 키는 JSON 문자열이다. 읽기 좋게 보려면 `docker compose exec -T redis redis-cli --raw GET '<KEY>' | python -m json.tool`을 사용한다. 만료되거나 없는 키의 `TTL`은 `-2`, 만료가 설정되지 않은 키는 `-1`이다. `generation` 키는 만료되지 않는다.

| 키 형태 | 값과 생성 시점 |
| --- | --- |
| `progcons:home-v9-date-visibility:<DB식별자>:generation` | 분야 Agent·Manager 게시, 복원·수동 준비 시 바뀌는 현 세대 문자열 |
| `progcons:home-v12-live-categories:<DB식별자>:<세대>:<선택 날짜>:<현재 날짜>-<시간대 번호>:<조회 주기 구간>:1:<top>:<category>` | 공개 홈 응답 JSON. 선택 날짜의 시간대별 주요 브리핑·날짜 전체 분야 글·실시간 분야 개요. 시간대 번호는 새벽 0·아침 1·오후 2·저녁 3 |
| `progcons:home-v9-date-visibility:<DB식별자>:<세대>:topic:<topic_id>:detail` | 상세 페이지 응답 JSON |
| `progcons:home-v9-date-visibility:<DB식별자>:<세대>:topic:<topic_id>:opinion` | 관점·댓글 요약 응답 JSON |
| `progcons:home-v9-date-visibility:<DB식별자>:<세대>:topic:<topic_id>:framings` | 기사별 프레이밍 응답 JSON |

`<DB식별자>`는 namespace 또는 DB URL의 SHA-256 앞 20자리이며 비밀번호를 키에 직접 넣지 않는다. 홈 키의 날짜는 `FEED_TIMEZONE`의 날짜다(기본 설정은 서울 시간). `ready_only=false` 홈 조회는 Redis를 우회한다. 세대가 바뀌면 예전 세대 키가 잠시 검색될 수 있으나 읽기에 사용되지 않고, 결과 키는 3600초 후 만료된다. 상세·의견·프레이밍은 최초 조회에서 생성되며 값이 `None`인 의견은 캐시하지 않는다. `generation`과 결과 키 모두 문자열이므로 Redis `GET`으로 조회한다. 앱에서 쓰는 명령은 `SETNX`, `GET`, `SET`, `SETEX`다.

캐시 갱신은 `python -m progcons.cli warm-feed-cache`를 사용한다. 임의의 Redis 키를 직접 삭제하거나 전체 Redis DB를 비우면 다른 작업의 키까지 지울 수 있다. 직접 SQL로 게시 데이터를 바꿨다면 화면과 DB의 일치성을 위해 이 명령을 실행한다.
## 브리핑 표시 문구 (2026-10-01 추가)

기존 분석 아티팩트와 독립적으로 저장한 제목·한줄 개요·설명 문단을 확인합니다. `init-db`로 새 테이블을 추가한 뒤 사용할 수 있습니다.

```sql
SELECT b.artifact_id, a.topic_id, b.model, b.prompt_version, b.updated_at,
       b.result_json::jsonb ->> 'short_title' AS short_title,
       b.result_json::jsonb ->> 'lead' AS lead,
       b.result_json::jsonb ->> 'paragraph' AS paragraph
FROM topic_reader_briefings b
JOIN topic_analysis_artifacts a ON a.id = b.artifact_id
ORDER BY b.updated_at DESC;

SELECT fingerprint, model, created_at,
       result_json::jsonb ->> 'summary' AS summary
FROM edition_reader_briefings
ORDER BY created_at DESC;
```


## Manager·Agent 운영 상태와 보고서

```sql
SELECT id, window_key, status, phase, started_at, finished_at, main_visible_at
FROM manager_cycles ORDER BY id DESC LIMIT 10;

SELECT cycle_id, category, status, phase, pid, updated_at, finished_at
FROM category_agent_runs ORDER BY cycle_id DESC, category;

SELECT cycle_id, category, report_json
FROM category_agent_runs WHERE cycle_id = 1 ORDER BY category;
```

SQL 대신 최신 상태·회차별 보고서를 읽을 수도 있다. 아래 회차 12는 실제 `manager-status`에서 확인한 ID로 바꾼다.

```bash
python -m progcons.cli manager-status
python -m progcons.cli manager-report --cycle-id 12
python -m progcons.cli agent-report 국제 --cycle-id 12
python -m progcons.cli agent-report 국제 --cycle-id 12 --output data/international-cycle-12.json
python -m progcons.cli manager-logs --cycle-id 12
python -m progcons.cli agent-logs international --cycle-id 12 --follow
```

상태·보고서 명령과 인증된 `/admin`은 DB를 읽는다. 파일 로그 명령은 DB 연결 없이 자체 이벤트 파일을 읽는다. 보고서에는 검색어·필수 이슈 힌트·소스 결과·선별·제외·오류가 들어 있다. 같은 회차의 상태·오류·완료 보고를 함께 확인하며 예전 오류는 코드 교체로 지워지지 않는다. [로그와 보고서 안내](MANAGER_AGENT_LOGS.md), [Agent 적용](CATEGORY_AGENTS_UPGRADE.md)을 참고한다.
