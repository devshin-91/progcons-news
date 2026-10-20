# 로컬 PostgreSQL 백업·복원

Windows의 Docker PostgreSQL과 Windows에 직접 설치한 PostgreSQL을 모두 지원한다.
`--backend docker`(기본값)는 Docker Compose `db` 서비스에서 명령을 실행한다.
`--backend local`은 호스트의 `pg_dump`/`pg_restore`와 `.env`의 `DATABASE_URL`을 사용한다.
두 방식 모두 dump를 호스트 파일로 저장한다. D:/E:/ 경로와 DB 실행 방식은 별개의 선택이다.

Windows에서 복원 명령을 실행하기 전에 가상환경에서 `python --version`과
`python -m pip --version`을 확인한다. Python 3.11.2는 지원 범위다. pip의 새 버전
알림은 복원 오류가 아니다. 필요하면 가상환경 안에서
`python -m pip install --upgrade pip`를 실행한다. `lxml.html.clean` import 오류가
발생했다면 `python -m pip install "lxml-html-clean>=0.4.5"`를 실행하고
`python -c "from lxml.html.clean import Cleaner; print('OK')"`로 확인한 뒤
같은 복원 명령을 다시 실행한다. 이 오류는 실제 DB 복원 전에 발생한다.

## 1. 기본 설정

`.env`에서 기본 백업 경로와 보존 기간을 지정한다.

```dotenv
# 프로젝트 폴더 아래 backups
LOCAL_POSTGRES_BACKUP_DIR=backups
LOCAL_POSTGRES_BACKUP_RETENTION_DAYS=3
LOCAL_POSTGRES_COMPOSE_FILE=compose.yaml
```

Windows 절대 경로는 역슬래시보다 슬래시 표기를 권장한다.

```dotenv
LOCAL_POSTGRES_BACKUP_DIR=D:/ProgCons/PostgresBackups
```

외장하드가 `E:`라면:

```dotenv
LOCAL_POSTGRES_BACKUP_DIR=E:/ProgConsBackup
```

외장 드라이브가 연결되지 않았거나 쓰기 권한이 없으면 DB 작업을 시작하기 전에 오류를 반환한다.

Windows 직접 설치 방식에서는 `.env`의 앱 연결 주소가 백업 대상과 같아야 한다.
예: `DATABASE_URL=postgresql+psycopg://progcons:<비밀번호>@127.0.0.1:5432/progcons`.
비밀번호의 특수문자는 URL 인코딩한다. `POSTGRES_DATABASE_URL`은 마이그레이션 설정이며
이 명령에서 사용하지 않는다. Windows PostgreSQL 서비스가 실행 중이어야 한다.
서버 버전에 맞는 PostgreSQL 클라이언트 도구가 PATH에 없다면
`--pg-bin-dir "C:/Program Files/PostgreSQL/18/bin"`처럼 bin 경로를 지정한다.
직접 설치 방식에서는 `--database-user`, `--database-name`, `--compose-file`, `--service`가
적용되지 않는다. 접속 대상은 `DATABASE_URL`이 결정한다.

## 2. 백업

### Docker PostgreSQL (Windows PowerShell 또는 Linux)

`.env` 기본 경로로 백업한다. `--backend docker`는 생략 가능하다.

```powershell
python -m progcons.cli backup-postgres --backend docker
```

이번 실행에서 경로만 바꿀 수도 있다.

```powershell
python -m progcons.cli backup-postgres --output-dir "D:/ProgCons/PostgresBackups"
python -m progcons.cli backup-postgres --output-dir "E:/ProgConsBackup"
```

### Windows에 직접 설치한 PostgreSQL (PowerShell)

```powershell
python -m progcons.cli db-info
python -m progcons.cli backup-postgres --backend local --output-dir "D:/ProgCons/PostgresBackups"
# PATH에 클라이언트 도구가 없으면:
python -m progcons.cli backup-postgres --backend local --pg-bin-dir "C:/Program Files/PostgreSQL/18/bin"
```

`db-info`에서 PostgreSQL 주소를 확인한다. local 방식은 SQLite `DATABASE_URL`을 거부하며
Docker를 호출하지 않는다. `pg_dump`의 주 버전은 서버 버전과 같거나 더 높아야 한다.

백업 파일명은 UTC 시각을 포함한다.

```text
progcons-20260923T120000Z.dump
```

동일 초에 다시 실행하면 `-1`, `-2`가 붙으므로 기존 파일을 덮어쓰지 않는다. 먼저
`.dump.partial`에 기록하고 성공한 경우에만 최종 이름으로 전환한다. 이어서 `pg_restore --list`로
파일 형식을 검증하며, 검증 실패 시 해당 파일을 제거한다.

결과에는 경로, 크기, SHA-256, 오래되어 삭제된 백업 목록이 표시된다.

```json
{
  "status": "completed",
  "backup_file": "D:\\ProgCons\\PostgresBackups\\progcons-20260923T120000Z.dump",
  "size_bytes": 12345678,
  "sha256": "...",
  "retention_days": 3,
  "deleted_old_backups": []
}
```

자동 삭제를 사용하지 않으려면:

```powershell
python -m progcons.cli backup-postgres --retention-days 0
```

자동 삭제는 지정 폴더의 `progcons-*.dump`만 대상으로 하며 다른 파일은 건드리지 않는다.
백업은 수집 원문을 포함할 수 있다. 새 기본 보관은 3일로 줄였지만
백업 생성 당시 거의 72시간이 지난 원문은 총 6일 가까이 남을 수 있다.
기존 `.env`·외부 복사본·복원본의 보관 기간도 별도로 점검한다.
자세한 범위는 [임시 데이터 보관](DATA_RETENTION.md)을 참고한다.

## 3. 복원

복원 전 다음 프로세스를 중지한다.

- `python -m progcons.cli schedule`
- Streamlit
- FastAPI
- 수동 pipeline/analyze-research

### Docker PostgreSQL

PostgreSQL `db` container는 실행 중이어야 한다.
Ubuntu·WSL은 먼저 [OS·Docker 권한 준비](UBUNTU_SETUP.md#2-docker-권한과-연결-확인)를
마친다. 백업을 가져오는 새 환경은 복원 전에 `init-db`나 앱을 실행하지 않는다.
`init-db`로 생성한 테이블과 백업의 스키마가 다르면 아래 명령도 의존성 충돌로
실패할 수 있다. 이 경우 [7절](#7-init-db-이후-복원-충돌-해결-ubuntu-bash)을 따른다.

```powershell
docker compose up -d db redis
python -m progcons.cli restore-postgres "D:/ProgCons/PostgresBackups/progcons-20260923T120000Z.dump" --backend docker
```

### Windows에 직접 설치한 PostgreSQL

Windows PostgreSQL 서비스를 실행하고 `.env`의 `DATABASE_URL`이 복원하려는 DB인지 확인한다.
현재 DB 안전 백업을 저장할 여유 공간도 확보한다.

```powershell
python -m progcons.cli db-info
python -m progcons.cli restore-postgres "D:/ProgCons/PostgresBackups/progcons-20260923T120000Z.dump" --backend local
# PATH에 클라이언트 도구가 없으면 위 명령에 --pg-bin-dir "C:/Program Files/PostgreSQL/18/bin" 추가
```

복원 명령은 다음 순서로 동작한다.

1. 사용자 확인
2. 복원 대상 dump 형식 검증
3. 현재 PostgreSQL을 같은 폴더에 안전 백업
4. `--single-transaction`으로 복원
5. `REDIS_URL`을 설정했고 앱 `DATABASE_URL`이 복원 대상과 일치한다면 기존 피드 캐시
   무효화 및 첫 화면 미리 준비
6. 성공 결과와 안전 백업 경로 출력

안전 백업을 다른 드라이브에 둘 수도 있다.

```powershell
python -m progcons.cli restore-postgres `
  "D:/ProgCons/PostgresBackups/progcons-20260923T120000Z.dump" `
  --safety-backup-dir "E:/BeforeRestore"
```

자동화 환경에서만 `--yes`를 사용한다.

```powershell
python -m progcons.cli restore-postgres "E:/ProgConsBackup/progcons-....dump" --yes
```

복원 중 오류가 발생하면 단일 트랜잭션이 rollback되며, 오류 메시지에 복원 전 안전 백업 경로가
표시된다.

복원 결과에 `cache.status=skipped`가 나온다면 `.env`의 `DATABASE_URL`과
`POSTGRES_PORT`를 실제 Docker 접속 대상에 맞춘 다음
`python -m progcons.cli warm-feed-cache`를 실행한다. pgAdmin으로 직접 복원한 경우에도
같은 명령으로 캐시를 비우고 준비한다. Redis가 없는 환경은 캐시가 `disabled`로 표시되며
DB 조회는 계속 동작한다. PostgreSQL 데이터 볼륨의 메이저 버전을 변경할 때는 별도의 논리 백업과 복원이 필요하다.

## 4. Windows 작업 스케줄러로 매일 백업

가상환경 Python의 절대 경로를 사용하면 로그인 shell 설정에 영향을 덜 받는다.

예시:

```text
프로그램/스크립트:
C:\Users\사용자\miniforge3\envs\progcons\python.exe

인수 추가:
-m progcons.cli backup-postgres --backend local --output-dir "D:/ProgCons/PostgresBackups"

시작 위치:
D:\Projects\progcons-news-poc
```

Docker 방식으로 예약 백업한다면 인수의 `--backend local`을 `--backend docker`로 바꾼다.

권장 설정:

- 매일 pipeline이 실행되지 않는 시각에 수행
- 예약된 시각을 놓친 경우 가능한 즉시 실행
- 노트북은 AC 전원 연결 시 실행
- 작업이 1시간 이상 실행되면 중지
- 실패 시 10분 간격으로 2회 재시도

백업이 pipeline과 겹쳐도 PostgreSQL custom dump는 일관된 snapshot을 생성하지만, 디스크와 CPU
경합을 피하려면 수집·분석 시각과 분리하는 편이 좋다.

## 5. 외장하드 사용 시 주의

- 드라이브 문자가 바뀌지 않도록 Windows 디스크 관리에서 고정한다.
- NTFS 또는 exFAT 등 대용량 파일을 지원하는 파일시스템을 사용한다.
- 외장하드 하나만 유일한 백업으로 사용하지 않는다.
- 주기적으로 다른 PC 또는 테스트 DB에서 복원 시험을 한다.
- SHA-256과 파일 크기를 함께 기록한다.
- BitLocker 등으로 외장 드라이브 암호화를 고려한다.

## 6. 오류 해결

### `docker 명령을 찾지 못했습니다`

Docker Desktop이 실행 중인지 확인하고 새 PowerShell을 연다.

```powershell
docker version
docker compose version
```

### `service db is not running`

```powershell
docker compose up -d db
docker compose ps
```

### `백업 경로를 사용할 수 없습니다`

외장 드라이브 연결, 드라이브 문자, 폴더 쓰기 권한과 남은 공간을 확인한다.

### 복원 시 lock 또는 연결 오류

scheduler·Streamlit·FastAPI·수동 CLI를 모두 중지하고 다시 실행한다. PostgreSQL container나
Windows PostgreSQL 서비스는 실행한 채 둔다.

### `pg_dump`/`pg_restore` 명령을 찾지 못했습니다

PostgreSQL 설치 폴더의 `bin`을 PATH에 추가하거나 `--pg-bin-dir`을 지정한다.

### `permission denied ... /var/run/docker.sock`

Ubuntu 사용자의 Docker 그룹·현재 로그인 세션 권한을 확인한다.
[Docker 권한 설정](UBUNTU_SETUP.md#2-docker-권한과-연결-확인) 후 `sudo` 없이
`docker ps`가 성공하는지 먼저 확인한다. Docker 백엔드는 컨테이너 안의
`pg_dump`·`pg_restore`를 사용하므로 호스트에 PostgreSQL 도구를 별도로 설치할 필요가 없다.

## 7. init-db 이후 복원 충돌 해결 (Ubuntu Bash)

### 원인과 상태

대표 오류:

```text
cannot drop constraint topics_pkey on table public.topics
because other objects depend on it
constraint published_topic_history_topic_id_fkey ... depends on index public.topics_pkey
```

`init-db`는 최신 모델의 누락 테이블을 생성한다. 이후 구버전 dump를 복원하면
대상 DB에만 존재하는 `published_topic_history` 등의 외래키가 `topics`의 기본키를
참조할 수 있다. 현재 `restore-postgres`는 `--clean --if-exists --no-owner
--exit-on-error --single-transaction`을 사용한다. `--clean`은 dump에 있는 복원 대상
객체를 삭제하며 대상 DB에만 있는 모든 테이블을 삭제하는 기능이 아니다.
따라서 이 외래키가 남으면 기본키 삭제가 거부된다. 정확한 스키마 차이는 dump와
대상 DB를 비교해 확인한다. `init-db`를 실행했다고 항상 실패하는 것은 아니다.

현재 CLI 구현은 단일 트랜잭션이므로 SQL 복원 도중 오류가 나면 그 복원 변경은
롤백된다. 앞서 만들어 둔 안전 백업은 남는다. CLI가 자동으로 빈 DB를 만들어
이름을 바꾸는 기능은 없다. SQL의 CASCADE 힌트를 그대로 적용하거나 Docker 볼륨을
삭제하지 말고, **별도 빈 DB 복원 → 내용 확인 → 이름 교체**를 사용한다.

근거: [pg_restore](https://www.postgresql.org/docs/18/app-pgrestore.html),
[의존성 추적](https://www.postgresql.org/docs/18/ddl-depend.html),
[ALTER DATABASE](https://www.postgresql.org/docs/18/sql-alterdatabase.html).

### 7.1 작업 중지·설정·안전 백업

아래 예시는 컨테이너 `progcons-postgres`, 사용자·DB 이름 `progcons` 기준이다.
`.env`와 실제 대상이 다르면 명령의 사용자·DB·컨테이너 이름을 바꾼다.
원격 DB나 `--backend local`에는 이 Docker 예시를 그대로 적용하지 않는다.
각 단계에서 오류가 나면 다음 단계로 넘어가지 않는다. 같은 Ubuntu Bash 세션에서
진행하며 새 터미널을 열었다면 venv와 변수를 다시 설정한다.

```bash
source venv/bin/activate
python -m progcons.cli background status all
python -m progcons.cli background stop schedule
python -m progcons.cli background stop ui
python -m progcons.cli background stop api
```

`pipeline`, `prepare-feed`, `manager`, `research`가 실행 중이면 해당 작업도 중지한다.
포그라운드·다른 PC의 작업, systemd·cron 등 자동 재시작 작업도 중지한다.
PostgreSQL·Redis 컨테이너는 실행한 채 유지한다.

```bash
python -m progcons.cli db-info
docker compose -f compose.yaml ps db redis
python -m progcons.cli backup-postgres --backend docker --output-dir backups/before-restore --retention-days 0
restore_file="$HOME/progcons-20261012T175355Z.dump"
restore_stamp="$(date -u +%Y%m%dT%H%M%SZ)"
restore_db="progcons_restore_${restore_stamp}"
before_db="progcons_before_${restore_stamp}"
```

`restore_file`은 실제 파일로 변경한다. 백업 성공 결과와 백업 파일을 확인한다.
기존 DB·새 DB·dump·안전 백업을 함께 보관할 디스크 공간이 필요하다.

### 7.2 새 DB 생성·복원·내용 확인

아래 괄호 블록은 중간 오류 시 그 블록을 즉시 종료한다. 기존 `progcons`에는 쓰지 않는다.
`template0`에서 만든 새 DB에는 `init-db`를 실행하지 않는다.

```bash
(
  set -e
  test -s "$restore_file"
  docker exec -i progcons-postgres pg_restore --list < "$restore_file" > /dev/null
  docker exec progcons-postgres createdb -U progcons --maintenance-db=postgres --template=template0 --owner=progcons "$restore_db"
  docker exec -i progcons-postgres pg_restore -U progcons -d "$restore_db" --no-owner --single-transaction --exit-on-error < "$restore_file"
  docker exec progcons-postgres psql -X -U progcons -d "$restore_db" -v ON_ERROR_STOP=1 -c 'SELECT current_database(); SELECT count(*) AS topics_count FROM public.topics;'
)
```

**블록이 정상 종료하고 예상한 토픽 수를 확인한 경우에만** 다음으로 진행한다.
필요하면 예상한 날짜의 이슈·연구 데이터도 새 DB에서 조회한다. 실패한 새 DB는 기존 DB와
분리돼 있으므로 원인을 해결하고 새로운 시각 이름으로 재시도할 수 있다.

### 7.3 DB 이름 교체

앱의 모든 연결을 중지한 상태에서 진행한다. 연결 종료는 이 두 DB만 대상으로 한다.
두 번의 이름 변경을 한 트랜잭션으로 묶어 중간 오류 시 이름 변경도 롤백한다.

```bash
docker exec -i progcons-postgres psql -X -U progcons -d postgres \
  -v ON_ERROR_STOP=1 -v restore_db="$restore_db" -v before_db="$before_db" <<'SQL'
BEGIN;
SELECT pg_terminate_backend(pid)
FROM pg_stat_activity
WHERE datname IN ('progcons', :'restore_db')
  AND pid <> pg_backend_pid();
ALTER DATABASE progcons RENAME TO :"before_db";
ALTER DATABASE :"restore_db" RENAME TO progcons;
ALTER DATABASE :"before_db" ALLOW_CONNECTIONS false;
COMMIT;
SQL
```

`COMMIT`을 확인한다. 새 셸에서도 되돌릴 수 있도록 `restore_db`·`before_db`의 실제 이름을
`printf '%s\n' "$restore_db" "$before_db"`로 확인해 기록한다. 이전 DB는 `before_db` 이름으로 보관하고 연결을 비활성화한다.
컨테이너·데이터 볼륨은 유지한다. 앱의 DB 이름은 `progcons` 그대로이므로 `.env` URL은
바꾸지 않는다. 기존 데이터와 백업을 병합하는 작업이 아니라 사용하는 DB를 교체하는 작업이다.

### 7.4 현재 스키마·캐시·화면 확인

```bash
python -m progcons.cli db-info
python -m progcons.cli init-db
python -m progcons.cli warm-feed-cache
python -m progcons.cli show-home
```

여기서는 **복원 성공 후** `init-db`를 실행해 현재 코드의 누락 테이블을 생성한다.
기존 컬럼·자료형까지 모두 변환하는 마이그레이션은 아니므로 컬럼 오류가 있으면
[스키마 확인](DATA_INSPECTION.md#기존-postgresql과-코드의-테이블-확인)부터 진행한다.
Docker의 `pg_restore`를 직접 사용했으므로 CLI 복원 후의 캐시 무효화는 자동 실행되지
않았다. `warm-feed-cache`로 같은 DB의 Redis 캐시를 갱신한다.
확인 후 [API·UI·Nginx 시작](UBUNTU_SETUP.md#5-apiui-시작-후-nginx-시작)으로 돌아가
화면을 확인하고 필요한 경우에만 schedule을 재개한다.

### 7.5 교체 후 이전 DB로 되돌리기

앱·스케줄러를 다시 모두 중지한다. 같은 셸에 `restore_db`·`before_db` 변수가 남아 있는
경우의 예시다. 새 셸에서는 기록한 정확한 DB 이름으로 변수를 설정한다.
교체 후 새 DB에 기록한 데이터는 이전 DB에 포함되지 않으므로 복원한 DB도 별도 이름으로 남긴다.

```bash
docker exec -i progcons-postgres psql -X -U progcons -d postgres \
  -v ON_ERROR_STOP=1 -v restore_db="$restore_db" -v before_db="$before_db" <<'SQL'
BEGIN;
SELECT pg_terminate_backend(pid)
FROM pg_stat_activity
WHERE datname IN ('progcons', :'before_db')
  AND pid <> pg_backend_pid();
ALTER DATABASE progcons RENAME TO :"restore_db";
ALTER DATABASE :"before_db" RENAME TO progcons;
ALTER DATABASE progcons ALLOW_CONNECTIONS true;
COMMIT;
SQL
```

되돌린 뒤에도 `warm-feed-cache`와 화면 확인을 수행한다. DB 생성·소유권·연결 종료 권한
오류가 나면 해당 DB의 관리자 계정으로 처리한다. 이전 DB·안전 백업 삭제는 이번 복원
절차에 포함하지 않는다. 검증과 필요한 보관 기간을 충족한 뒤 별도로 정리한다.
