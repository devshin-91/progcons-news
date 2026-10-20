# Windows 테스트 오류 수정 — 0.16.27

> 이전 패치의 변경 원인과 당시 적용·검증 기록이다. 최신 운영·화면·교체 절차는 [문서 안내](README.md)를 먼저 참고한다.

2026-10-02에 전달받은 `pytest` 결과의 두 실패를 수정했다. 운영용 압축본을 업데이트하며 코호트 전용 압축본은 변경하지 않는다.

## SQLite 파일을 열 수 없는 오류

실패한 검사는 `test_relative_sqlite_database_is_created_under_project_root`다. SQLAlchemy 2.1의 렌더링된 URL은 Windows 드라이브의 `:`와 경로의 `\` 등을 `%3A`, `%5C`로 인코딩한다. 기존 DB 연결 코드는 URL 앞의 `sqlite:///`를 잘라 만든 문자열로 폴더를 생성했기 때문에 인코딩된 이름의 폴더를 만들었다. SQLite 드라이버는 디코딩된 실제 경로를 사용하므로 필요한 폴더가 없어 `unable to open database file`이 발생했다.

`src/progcons/db.py`에서 `make_url()`로 URL을 해석하고 `URL.database`에 해당하는 실제 경로의 부모 폴더를 생성한다. 같은 URL 객체를 엔진에도 전달하여 폴더 생성과 DB 연결이 동일한 경로를 사용하도록 했다. `sqlite+pysqlite`도 동일하게 처리하며 메모리 DB와 SQLite URI는 일반 파일 폴더를 생성하지 않는다.

한글·공백·`#`·리터럴 `%20`이 포함된 경로를 실제로 열어 두 SQLite 드라이버의 회귀 테스트를 추가했다. 수정 전에는 두 검사가 모두 같은 파일 열기 오류로 실패했다. 리터럴 `%20`은 URL을 두 번 디코딩하여 이름이 바뀌는 문제도 검사한다.

URL 해석 참고: [SQLAlchemy 2.1 엔진과 URL](https://docs.sqlalchemy.org/en/21/core/engines.html), [SQLite URL](https://docs.sqlalchemy.org/en/21/dialects/sqlite.html).

## 정상 Agent가 시간초과로 표시된 테스트

실패한 검사는 `test_unresponsive_category_is_terminated_and_other_reports_are_preserved`다. 기존 테스트는 필드 검증을 우회해 6초 예산을 넣었고 이 시간에 프로세스 시작·모듈 로딩·DB 연결도 포함됐다. Windows에서 시작 시간이 길면 IT·과학의 의도된 실패 보고를 받기 전에 종료하여 `failed` 대신 `timeout`이 됐다.

새 테스트는 검증된 1분 설정으로 시작하고 부모 프로세스의 테스트 시계만 제어한다. 정상 5개 분야의 완료와 IT·과학의 실패 보고, 문화 분야의 대기 진입을 확인한 뒤 시계를 만료시킨다. 이어서 문화 프로세스 종료·대기 중 점유한 실행 허가 회수·각 분야 상태·자식 프로세스 정리를 검사한다. 시작 지연이 없는 경우와 각 프로세스의 시작을 7초 늦춘 경우를 모두 실행한다. 모의 대기는 Manager가 실제로 프로세스를 종료해야 끝난다.

운영 코드의 105분 기본 예산과 구간 끝 2분 전 제한은 그대로다. 시간초과 조건을 삭제하거나 테스트를 건너뛰는 수정은 아니다.

## 적용

기존 프로젝트에 수정 코드를 교체하고 가상환경을 활성화한 터미널에서 실행한다. `.env`, 운영 DB, 백업, 누적 데이터와 로그는 유지한다. 이 패치는 DB 스키마를 변경하지 않으므로 `init-db`나 `upgrade-schema`를 다시 실행할 필요가 없다.

```powershell
python -m pytest -q
python -m ruff check src tests scripts_run_demo.py scripts/configure_category_agents.py streamlit_app.py
```

이미 실행 중인 API·UI·예약 작업은 새 코드를 읽도록 기존 백그라운드 명령으로 재시작한다. 예약 작업은 `background stop schedule` 후 `background start schedule`, API와 UI는 `background restart api`, `background restart ui`를 사용한다.

최종 검증 결과는 [검증 기록](CATEGORY_AGENTS_VALIDATION.md)에 있다. 이번 검증 환경은 Linux/Python 3.12/SQLAlchemy 2.1.1이며 실제 Windows 컴퓨터에서 전체 실행한 결과는 아니다. 인코딩 경로 오류를 실제 파일 열기로 재현하고 Windows의 느린 시작 조건을 별도 지연으로 검사했다.
