# 0.16.45: 사회 171번 API 제어 DB 잠금

사용자가 올린 0.16.44 로그에서 사회 수집·댓글 수집은 완료됐고, 릴리스 171번은 8067·8069·8071·8073 READY, 8074 failed다. 실패는 `CommentBatchAnalysisOutput` 요청 준비 중 `OperationalError: database is locked`로 기록됐으며 `queue_seconds=0.016`, `call_seconds=0`, `http_status=null`이다. 이 요청에서 OpenAI HTTP 호출이 시작됐다는 근거는 없다. 이번 사유는 앞선 7980의 refusal과 다르다.

## 설정을 먼저 바꿀 필요가 없는 이유

`DATABASE_URL`의 운영 PostgreSQL과 `logs/openai-state/*.sqlite3`의 로컬 API 제어 저장소는 별개다. 후자는 같은 호스트·API 키의 Manager·분야 Agent·수동 작업이 API 동시 호출 수·TPM·RPM·제공자 쿨다운을 공유하기 위해 사용한다. 따라서 PostgreSQL을 사용해도 `api_state_backend=sqlite`가 표시된다. 이번 요청 준비 중 오류는 이 제어 저장소가 가장 유력한 경로지만, 첨부에는 traceback·SQLite 오류 코드·SQL 작업 단계가 없어 어느 문장에서 발생했는지 확정하지 않았다.

API 동시 호출 2개, 두 분야 병렬, TPM 180000·RPM 60, API 대기 600초 설정을 유지한다. `OPENAI_MAX_CONCURRENT_REQUESTS=1`로 줄이는 것은 API 호출 동시 수를 줄일 뿐 제어 DB의 동시 읽기·기록을 없애지 않는다. 이번 보완 때문에 동시 설정을 줄이거나 API 대기를 늘릴 필요는 없다. `DATABASE_URL`도 기존 값을 그대로 사용한다.

## 코드에서 확인한 누락과 수정

0.16.44의 제어 DB는 `timeout=0`이고, `BEGIN IMMEDIATE`의 BUSY/LOCKED만 재시도했다. 그 뒤 테이블 확인·조회·저장·COMMIT에는 잠금 재시도가 없었다. 별도 진단 조회 `snapshot()`은 연결의 context manager를 사용했지만 명시적 close가 없었다. Python의 SQLite 연결 context manager는 트랜잭션 종료를 처리하며 연결 자체를 닫지는 않는다.

0.16.45는 제어 DB의 각 connect·begin·schema·read·write·commit 작업에서 지원하는 일시적 BUSY/LOCKED를 최대 기존 5초와 호출의 남은 시간 예산 안에서 재시도한다. 조회 snapshot은 1초 범위에서 재시도하고 연결을 명시적으로 닫는다. 확장 오류 코드의 기본 코드를 확인하되 `SQLITE_BUSY_SNAPSHOT`은 동일한 문장을 반복해 복구하지 않는다. 디스크·권한·손상 등 잠금 외 오류도 그대로 실패한다.

재시도 대상은 실패한 DB 작업 하나다. 트랜잭션 본문·분석·HTTP 요청 전체를 재실행하지 않는다. COMMIT에 실패한 동안 트랜잭션을 보존하고, 제한을 넘기면 롤백하고 API를 호출하지 않는다. 아직 승인되지 않은 요청의 정리도 호출 예산을 넘겨 추가로 오래 기다리지 않는다. 이미 받은 유효 응답과 0.16.43의 보수적 예약 정리 보완은 유지한다.

후속 오류에는 `state_backend`, `state_scope`, `state_operation`, `sqlite_errorcode`, `sqlite_errorname`을 기록한다. SQL·키·댓글·응답 원문은 추가하지 않는다. 이로써 다음 잠금이 begin·write·commit 중 어디에서 났는지 구분할 수 있다.

## 기존 Windows 환경에 적용

작업을 정상 종료하고 새 압축본의 코드·문서·테스트를 교체한다. 기존 `.env`, 운영 DB/볼륨, 로그와 제어 상태 파일, 백업, `data/`를 보존한다. 로그·제어 DB·leases를 지우는 방식으로 한도 예약을 초기화하지 않는다. DB 스키마나 프롬프트 버전 변경은 없다. 새 `prepare-feed`, `init-db`, runtime-only 설정 적용도 필요 없다.

```powershell
python -m pip install -e ".[api,ui,dev]"
python -m pytest -q
python -m progcons.cli inspect-feed 171 --brief --check-inputs
```

8074가 failed이고 `input=current`이면 실패 작업만 실행한다. 캐시에 없는 분석은 API 비용이 발생할 수 있다.

```powershell
python -m progcons.cli retry-feed 171
python -m progcons.cli inspect-feed 171 --brief --check-inputs
```

기존 READY 4건은 재분석하지 않는다. 수집이 진행되어 실패 작업의 입력이 바뀌었다면 일반 retry는 실행 전에 중단한다. 검사에서 `input=changed(...)`가 확인된 경우에만 실패 작업의 현재 입력을 명시적으로 갱신한다.

```powershell
python -m progcons.cli retry-feed 171 --refresh-inputs
```

작업이 다른 오류로 실패하면 해당 사유를 확인한다. 이번 수정은 잠금 경합 처리의 누락을 보완한 것이며 영구 잠금이나 실제 운영 복구 성공을 보장하지 않는다. 운영 171번은 이 환경에서 직접 실행하지 않았다.

## 재현과 검증

임시 SQLite의 실제 별도 읽기 연결로 COMMIT을 막았다. 잠금을 풀면 승인·예약·HTTP 호출이 한 번만 이뤄지고, 잠금을 유지하면 제한 안에서 실패하며 승인·lease·예약을 남기지 않는지 검사한다. BUSY/LOCKED·확장 BUSY·비잠금 오류·stale snapshot 구분, 읽기 연결 닫기, 실제 SDK MockTransport의 호출 수와 잠금 단계 진단을 검증한다. 전체 결과는 [검증 기록](CATEGORY_AGENTS_VALIDATION.md)을 따른다. Windows 실기기·운영 PostgreSQL·유료 API는 실행하지 않았다.

- [SQLite 트랜잭션과 COMMIT 재시도](https://www.sqlite.org/lang_transaction.html)
- [SQLite 기본·확장 오류 코드](https://www.sqlite.org/rescode.html)
- [Python SQLite 연결 context manager](https://docs.python.org/3/library/sqlite3.html#how-to-use-the-connection-context-manager)
