# SQLite → PostgreSQL 운영 전환

## 먼저 알아둘 점

`DATABASE_URL=sqlite:///data/progcons.db`인 동안 새 기사와 GPT 분석 결과는 계속
`data/progcons.db`에 저장됩니다. 기존 분석 결과도 PostgreSQL로 그대로 이전되며,
ID·해시·모델·프롬프트 버전을 보존하므로 같은 설정에서는 다시 GPT를 호출하지 않습니다.

상대 SQLite 경로는 프로젝트 루트 기준으로 해석됩니다. 프로젝트 밖에서 명령을 실행해도 형제 `data` 폴더에 새 빈 DB를 만들지 않습니다.

마이그레이션은 기사, Topic, 댓글, 모든 단계의 분석 결과, 게시 아티팩트와 작업 상태를
PK 그대로 복사합니다. 이전이 끝난 뒤 PostgreSQL sequence도 각 테이블의 최댓값 다음으로
맞춥니다.

## 1. PostgreSQL 준비

예시 SQL:

```sql
CREATE USER progcons WITH PASSWORD '강한-비밀번호';
CREATE DATABASE progcons OWNER progcons;
```

`.env`에는 아직 SQLite를 운영 DB로 유지한 채 대상 주소만 추가합니다.

```env
DATABASE_URL=sqlite:///data/progcons.db
MIGRATION_SOURCE_URL=sqlite:///data/progcons.db
POSTGRES_DATABASE_URL=postgresql+psycopg://progcons:강한-비밀번호@localhost:5432/progcons
```

비밀번호에 `@`, `:`, `/`, `#` 같은 문자가 있으면 URL 인코딩해야 합니다.

## 2. 쓰기 작업 정지 및 백업

사이트 조회는 유지해도 되지만 `collect`, `discover`, `prepare-feed`, `schedule` 프로세스는
모두 종료합니다. 그다음 SQLite 파일을 별도 위치에 복사해 백업합니다.

Windows CMD 예시:

```cmd
copy data\progcons.db data\progcons-before-postgres.db
```

SQLite WAL 파일이 남아 있다면 프로세스를 모두 종료한 뒤 백업해야 마지막 커밋까지 본 DB에
반영됩니다.

## 3. 데이터 이전

```cmd
python -m pip install -e ".[ui]"
python -m progcons.cli migrate-postgres
```

명령은 다음을 자동 수행합니다.

1. PostgreSQL 스키마 생성
2. 외래키 순서에 맞춰 기존 PK 그대로 복사
3. PostgreSQL PK sequence 재설정
4. 기존 최종 분석을 불변 아티팩트와 피드 릴리스로 backfill
5. 테이블별 행 개수 비교
6. 저장된 분석 JSON 파싱 검증

대상 테이블에 일부 데이터만 들어 있으면 안전을 위해 중단합니다. 실패 원인을 해결한 뒤에는
비어 있는 새 데이터베이스로 다시 실행하는 것이 가장 안전합니다.

## 4. PostgreSQL로 전환

검증이 성공한 뒤 `.env`의 운영 연결만 변경합니다.

```env
DATABASE_URL=postgresql+psycopg://progcons:강한-비밀번호@localhost:5432/progcons
```

기존 모델과 프롬프트 설정은 첫 확인이 끝날 때까지 변경하지 않습니다. 설정을 동시에 바꾸면
정상적인 캐시 무효화로 인해 새 분석 작업이 생성됩니다.

## 5. 확인 및 재시작

```cmd
python -m progcons.cli show-home
python -m streamlit run streamlit_app.py
```

기존 분석 상세와 근거가 보이는지 확인한 다음 scheduler를 시작합니다.

```cmd
python -m progcons.cli schedule
```

## 운영 동시성

- PostgreSQL advisory lock은 여러 scheduler 프로세스가 같은 정기 작업을 중복 실행하지 않게 합니다.
- `analysis_jobs`는 `FOR UPDATE SKIP LOCKED`로 worker별 작업을 선점합니다.
- 동일 `(topic_id, input_hash)` 작업은 한 번만 생성됩니다.
- worker가 중단된 작업은 `ANALYSIS_JOB_TIMEOUT_MINUTES` 이후 다시 선점할 수 있습니다.
- 분석 결과는 `topic_analysis_artifacts`에 불변 스냅샷으로 저장됩니다.
- 새 `feed_releases`가 모두 준비되기 전까지 사이트는 이전 READY 릴리스를 계속 제공합니다.
- 마지막 Topic까지 완료되면 한 트랜잭션으로 새 릴리스가 READY가 됩니다.

`prepare-feed --force`는 의도적으로 캐시를 무시하므로 일반 운영에서는 사용하지 않습니다.
