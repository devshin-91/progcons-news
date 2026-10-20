# 0.16.38: API 없이 실행하는 UI 연결 수정

확인된 코드 결함은 두 가지다. `PROGCONS_UI_FORCE_API=false`여도 `PROGCONS_API_URL`이 남아 있으면 UI가 API에 접속했다. API가 꺼져 있으면 게시물 조회 오류가 났다. 또 데이터를 받은 다음에만 상단 메뉴를 그려서 조회 오류 시 메뉴가 사라졌다. 기존 화면의 안내는 사라진 메뉴를 이용하라고 설명했다.

API 주소가 남은 환경에서 동일한 오류 화면을 먼저 재현했다. 첨부 화면만으로 사용자의 실제 DB 상태나 환경변수 값까지 확인할 수는 없다. 연결 수정 뒤에도 문제가 남으면 아래 UI 로그에서 실패한 조회를 확인한다.

## 연결 선택

실제 데이터 모드의 연결 규칙은 다음과 같다. 가상 데이터 모드는 기존 권리 프로필·데모 설정을 따른다.

| `PROGCONS_UI_FORCE_API` | API 주소 | 실제 조회 |
| --- | --- | --- |
| `false` | 있음 또는 없음 | 로컬 DB 직접 연결 |
| `true` | 있음 | 지정한 API |
| `true` | 없음 | 기본 `http://127.0.0.1:8000` API |
| 미설정 | 있음 | 기존 URL만 설정한 환경과 호환되는 API 조회 |
| 미설정 | 없음 | 로컬 DB 직접 연결 |

DB 직접 연결에서는 FastAPI 서버를 띄우거나 API 모듈을 불러오지 않는다. DB 오류가 나도 API로 전환하지 않는다. 메뉴는 조회 전에 표시한다. DB 연결·저장 결과 파싱·API 조회가 실패하면 메뉴와 선택 상태를 유지하고 `다시 불러오기` 및 `HOME_AUTO_REFRESH_SECONDS` 주기의 자동 재시도를 제공한다. 기본값은 60초다. 원인 traceback과 조회 방식은 Streamlit 서버 로그에 기록하고 공개 화면에는 일반 오류 안내를 표시한다.

## 기존 환경 적용

기존 `.env`, DB, 로그와 `data/`는 보존하고 코드를 교체한다. `.env`에서 다음 값을 설정한다. 기존 `DATABASE_URL`, 권리 프로필과 `MANAGER_CYCLE_HOURS=3`은 유지한다. DB 초기화나 재분석은 필요 없다.

```dotenv
PROGCONS_UI_FORCE_API=false
PROGCONS_UI_DEMO_MODE=false
```

OS 환경변수가 `.env`보다 우선하므로 같은 이름의 OS 값이 `true`로 남아 있으면 바꾼다. API 주소는 삭제할 필요가 없다. 같은 가상환경에서 버전을 확인하고 UI를 다시 시작한다.

```powershell
python -m pip install -e ".[ui]"
python -m progcons.cli runtime-info
```

`runtime-info`의 버전은 0.16.38이어야 한다. 터미널에서 `streamlit run`으로 실행 중이었다면 Ctrl+C로 끝내고 다음 명령을 실행한다.

```powershell
python -m streamlit run streamlit_app.py
```

백그라운드 UI가 하나 실행 중이면 다음 명령으로 재시작한다. 실행 중인 UI가 없으면 `restart` 대신 `background start ui`를 사용한다. 브라우저도 한 번 새로고침한다.

```powershell
python -m progcons.cli background restart ui
python -m progcons.cli background logs ui
```

오류가 계속되면 UI 로그의 `UI page request failed (로컬 DB 직접 연결)` traceback을 확인한다. `db-info`로 연결 DB를 확인하고 [게시 분석 점검](FEED_RECOVERY.md)과 [DB 조회](DATA_INSPECTION.md)를 따른다. 자동 재시도는 조회를 다시 실행하며 잘못된 저장 결과나 DB 설정을 임의로 수정하지 않는다.

## 검증

Streamlit AppTest와 임시 SQLite에 실제 READY 분석·게시 연결을 저장해 API가 없어도 분야 글을 읽는지 검사한다. `.env`·OS의 명시적 `false`, 기존 URL만 설정한 API 환경, 기본 연결, API 오류·저장 JSON 오류·DB 초기화 실패 후의 버튼 재시도, 오류 이후의 타이머 조회와 선택 상태 보존을 검사한다. 상세 결과와 실행 환경은 [검증 기록](CATEGORY_AGENTS_VALIDATION.md)에 있다.
