# 0.16.37: API 시작 시 3시간 환경변수 오류

2026-10-03의 traceback은 `api.py`가 `Settings()`를 만드는 단계에서 실패한 것이다. `MANAGER_CYCLE_HOURS=3`은 정상 설정이지만, `.env`와 OS 환경변수에서 전달된 문자열 `"3"`을 `Literal[2, 3]`이 자동으로 정수로 바꾸지 않아 오류가 났다. 0.16.36의 숫자 입력 검사는 이 경로를 놓쳤다.

0.16.37은 해당 필드의 검증 전에 문자열 2·3을 정수로 변환한다. 기본 3시간·기존 2시간 명시 설정을 모두 지원한다. 따옴표와 공백이 있는 지원 값도 읽고, 1·4·3.0·빈 값 등 잘못된 설정은 계속 거부한다. API뿐 아니라 같은 Settings를 사용하는 UI·CLI·Manager·Agent에도 적용된다.

## 기존 환경에 적용

기존 `.env`, DB, 로그와 `data/`를 보존한 채 수정 코드를 교체한다. `MANAGER_CYCLE_HOURS=3`은 그대로 둔다. 별도 DB 작업이나 재분석은 필요 없다. 같은 가상환경에서 실행한다.

```powershell
python -m pip install -e ".[api,ui]"
python -m progcons.cli runtime-info
python -m progcons.cli background start api
Invoke-RestMethod http://127.0.0.1:8000/health
Invoke-RestMethod http://127.0.0.1:8000/ready
```

`runtime-info`에서 `version=0.16.37`, `cycle_hours=3`을 확인한다. API 시작 실패로 프로세스가 없는 상태이므로 `start`를 사용한다. `restart`는 현재 프로세스가 하나 실행 중일 때만 사용할 수 있다. 기존 host·port·`--root-path` 옵션이 있었다면 `start api` 뒤에 같은 옵션을 붙인다. API를 포그라운드로 실행하거나 다른 포트를 쓴다면 기존 명령과 주소로 다시 시작한다. `/health`는 프로세스 응답, `/ready`는 DB 연결을 확인한다. 별도로 실행 중인 UI·schedule도 새 코드로 다시 시작할 수 있다. 기존 0.16.36 런타임 설정을 이미 적용했다면 설정 도구를 다시 실행할 필요는 없다.

## 재발 방지 검사

OS 환경변수와 `.env`의 2·3, 따옴표·주석, OS 설정 우선순위, 잘못된 값 거부를 검사한다. 배포 `.env.example`과 실제 설정 도구가 생성한 파일도 Settings로 읽는다. API는 캐시된 모듈을 재사용하지 않고 별도 Python 프로세스에서 처음 import하여 `/health`·`/ready` 응답을 확인한다. 실제 Uvicorn 시작 확인과 전체 검사 결과는 [검증 기록](CATEGORY_AGENTS_VALIDATION.md)에 기록한다.

검증 전 변환 방법은 [Pydantic 공식 Field before validators](https://docs.pydantic.dev/latest/concepts/validators/#field-before-validator)를 따른다.
