# Windows Docker Desktop의 PostgreSQL 응답 시간

PostgreSQL 18은 Docker named volume을 `/var/lib/postgresql`에 연결한다. Windows 폴더를
DB 데이터 디렉터리에 bind mount하지 않는다. Streamlit·CLI·scheduler는 Windows
호스트 Python으로 실행하고, `compose.yaml`에서는 DB·Redis만 시작한다. Windows의
Docker host networking 동작은 Ubuntu와 다를 수 있으므로 이 문서에서는 Nginx
컨테이너를 시작하지 않고 `http://127.0.0.1:8501`로 Streamlit에 접속한다.

## 선택 가능한 DB

| 구성 | 시작 명령 | `.env DATABASE_URL` |
| --- | --- | --- |
| Windows에 직접 설치한 PostgreSQL | `docker compose up -d redis` (Redis가 필요할 때만) | Windows PostgreSQL의 접속 주소 |
| Docker PostgreSQL·Redis | `docker compose up -d db redis` | `postgresql+psycopg://...@127.0.0.1:${POSTGRES_PORT}/...` |

다른 PostgreSQL이 Windows의 5432를 쓰면 `POSTGRES_PORT=5433`으로 바꾸고
`DATABASE_URL`·`POSTGRES_DATABASE_URL`도 `127.0.0.1:5433`을 사용한다.
`POSTGRES_PASSWORD`는 첫 DB 생성 때 정해지며 기존 볼륨의 암호는 환경변수만
바꿔도 변경되지 않는다. Redis 포트를 바꾸면 `REDIS_PORT`와 `REDIS_URL`을 함께 바꾼다.

```powershell
docker compose -f compose.yaml config --quiet
docker compose -f compose.yaml up -d db redis
python -m progcons.cli db-info
python -m progcons.cli bench-db --rounds 5 --home
```

첫 연결과 재사용한 연결의 시간, 캐시를 거치지 않는 홈 조회 시간을 비교한다. 같은 데이터량과
설정에서 반복 측정한다. 단순 쿼리는 빠른데 홈 조회만 느리면 DB 실행 계획
`EXPLAIN (ANALYZE, BUFFERS)`과 인덱스·리소스를 확인한다. 이 명령만으로 WSL 네트워크가
원인이라고 단정할 수 없다. `--home`은 캐시 없는 조회이므로 Redis 캐시 적중 속도와
다르다.

같은 DB에서 캐시를 공유할 때에만 동일한 `FEED_CACHE_NAMESPACE`를 사용한다. 다른 DB를
번갈아 사용하면 namespace를 분리한다. 프로젝트 폴더나 Compose 프로젝트 이름을 바꾸면
새 named volume이 만들어질 수 있으므로 `docker compose ls`로 확인한다. 기존 데이터가
필요하면 논리 백업·복원을 수행하고, `docker compose down -v`는 사용하지 않는다.
