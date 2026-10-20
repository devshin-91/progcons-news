# React 기본 운영 모드

React를 기존 80번 접속의 기본 화면으로 제공하는 선택적 운영 모드다. `/api`·`/admin`은 기존 FastAPI를 계속 사용한다. 백엔드·`.env`·DB를 이동하거나 새 인스턴스로 복제하지 않는다. 기존 ABBA 실험은 별도 기록으로 보존한다.

## 기존 서버에 적용

`progcons-react-runtime-update.py`를 다운로드해 32GB WSL의 기존 venv/프로젝트 루트에서 실행한다.

```bash
cd ~/progcons-news-poc
source venv/bin/activate
python /mnt/c/Users/ckstn/Downloads/progcons-react-runtime-update.py --target .
python scripts/run_app.py start --mode react
```

설치기는 기존 파일을 `backups/react-runtime-*`에 보관하고 프론트·새 운영 도구·문서만 갱신한다. API·UI 핵심, `.env`, data, 운영 로그·실험 계획은 덮어쓰지 않는다. 동봉된 `dist-runtime`의 소스 해시가 일치하면 npm 설치 없이 빌드를 재사용한다. 전체 통합 ZIP을 새로 설치했다면 설치기 없이 마지막 `start` 명령부터 실행한다.

기동 성공 시 `ready=true`, `mode=react`, `url=http://127.0.0.1:80`이 출력된다. 기존 `PROGCONS_HTTP_PORT`를 별도로 지정했다면 실제 포트를 출력한다. 기본 LAN 주소는 현재 환경에서 `http://192.168.0.78`이다. 8081 비교 포트는 이 운영 모드에서 열지 않는다.

## 재부팅 후 실행

Docker 엔진이 실행 중인 상태에서 같은 checkout과 venv를 사용한다.

```bash
cd ~/progcons-news-poc
source venv/bin/activate
python scripts/run_app.py start
```

첫 기동의 기본은 React이며, 이후에는 마지막으로 성공한 모드를 `logs/app-runtime.json`에서 읽는다. DB·Redis를 시작하고 health를 기다린 뒤 API를 상태에 맞게 시작/재사용한다. 프로세스가 0개면 start, 1개면 재사용, 2개 이상이면 중단한다. 사용자가 별도로 실행한 다른 checkout의 프로세스나 포트 점유는 종료하지 않는다. 수집·분석·scheduler는 기동하지 않는다. 자동 로그인 작업이나 시스템 서비스는 설치하지 않는다.

기존 API가 `127.0.0.1` 전용으로 실행 중이면 Docker 프록시에서 접근할 수 없어 기동을 중단하고 해당 옵션을 알린다. 기존 추가 옵션을 기록한 뒤 필요할 때 다음처럼 명시적으로 변경한다.

```bash
python -m progcons.cli background stop api
python -m progcons.cli background start api --host 0.0.0.0 --port 8000 --root-path /api
python scripts/run_app.py start --mode react
```

UI의 경우 `--server.address=0.0.0.0 --server.port=8501`을 사용한다. API/UI가 이미 정상 실행 중이면 위 stop/start를 반복할 필요는 없다.

## 모드 전환과 진단

```bash
# React 기본 접속, Streamlit은 필요할 때 기동
python scripts/run_app.py start --mode react
# 기존 Streamlit을 기본 접속으로 복원
python scripts/run_app.py start --mode streamlit
# React와 함께 비교용 Streamlit 프로세스도 시작
python scripts/run_app.py start --mode react --with-streamlit
# 설정/코드 변경 후 현재 실행 옵션을 유지해 API/UI 재시작
python scripts/run_app.py start --mode react --restart
# 프로세스·직접 health·프록시 health·기본 화면·컨테이너 상태 진단
python scripts/run_app.py doctor
```

`--restart`는 켜진 프로세스에만 restart를 사용하고 꺼져 있으면 start한다. React 모드는 이미 실행 중인 Streamlit을 자동으로 종료하지 않는다. React 화면 검증 후 Streamlit이 필요 없으면 `python -m progcons.cli background stop ui`로 별도 종료할 수 있다. 이후 재부팅의 React 기본 기동은 UI를 시작하지 않는다.

Nginx는 임시 컨테이너에서 렌더링된 설정의 `nginx -t`를 먼저 실행한다. 전환 후 API·UI health가 실패하면 기존 legacy/AB/React/Streamlit Nginx 구성을 복원하고 성공 모드 상태를 갱신하지 않는다. 처음 시작한 DB·Redis·Python 프로세스는 진단을 위해 유지된다. 사용자 정의 Nginx 배포를 식별하지 못하면 전환을 중단한다. 이 도구는 Linux/WSL의 현재 단일 호스트 8000/8501 구성을 대상으로 한다.

진단은 `/health`·`/_stcore/health`를 사용하며 반복 `/ready` SQL 검사를 하지 않는다. Compose 환경값과 Docker inspect 원문은 실행 로그에 쓰지 않는다. 오류는 `logs/runtime-start.log`, `logs/api.log`, `logs/ui.log`, `docker compose logs nginx`에서 확인한다.

## Windows LAN 전달 확인

WSL health가 성공한 뒤 32GB Windows PowerShell에서 실행한다. `ListenAddress`는 현재 Wi-Fi/Ethernet 주소로 바꾼다. `Check`는 전송 규칙을 변경하지 않는다.

```powershell
$helper='\\wsl.localhost\Ubuntu-24.04\home\ckstn\progcons-news-poc\deploy\scripts\wsl_runtime_lan.ps1'
powershell.exe -NoProfile -ExecutionPolicy Bypass -File $helper -Action Check -ListenAddress 192.168.0.78
```

WSL 주소에는 접속되지만 Windows 수신/전달에 문제가 있으면 **32GB 관리자 PowerShell**에서 같은 helper를 `-Action Apply`로 실행한다. 현재 WSL eth0 IP를 읽고 지정한 주소/포트만 재등록한다. 이전 규칙 목록을 기록하고 해당 포트만 LocalSubnet 범위로 허용한다. IP Helper 전체를 재시작하거나 22번·기존 8081 규칙을 삭제하지 않는다. 기본 대상 포트는 80이며 다른 포트는 `-Ports`로 명시한다.

## React 기능 QA

16GB에도 같은 업데이트 파일을 기존 프로젝트 루트에서 실행해 새 점검 도구를 가져온다. 이 장비에서는 `run_app.py start`를 실행하지 않는다.

```powershell
python "$env:USERPROFILE\Downloads\progcons-react-runtime-update.py" --target .
python scripts/check_react_runtime.py --base-url http://192.168.0.78 --date 2026-10-10 --other-date 2026-10-09 --headed --output reports/react-runtime-check.json
```

검사는 홈·7분야·날짜 변경·직접 상세 링크/새로고침·출처·그래프·테마·뒤로/앞으로 가기·목록 복귀를 확인한다. 별도 브라우저 context에만 503과 빈 피드를 주입해 오류·재시도·빈 화면도 확인한다. 서버 응답·DB·캐시 세대를 변경하지 않고 모델을 호출하지 않는다. 이 기능 검사는 A/B 성능 표본에 합치지 않는다. `passed=true`로 끝나야 새 운영 모드의 기능 점검 완료로 기록한다.

## 소스 변경 후 빌드

```bash
python scripts/run_app.py start --mode react --build
```

WSL용 Linux Node 22.12 이상과 npm을 검사하고, Vite가 설치되지 않았으면 `frontend/`에서 `npm ci`를 실행한다. Windows Node/npm을 WSL 경로에서 사용하는 경우 명확한 오류로 중단한다. 일반 빌드 `npm run build`는 가상 데이터 기본값이므로 운영 배포에는 `npm run build:runtime`을 사용한다. 운영 빌드는 API/off/full, 60초 갱신, 일반 독자에게 측정 도구 비표시다. 이 빌드의 추가 기능 QA는 기존 ABBA 0.3.0 실측과 별도로 기록한다.

## 현재 검증 범위

프론트 테스트 25개, 운영 기동 판단·복구·설정 로그 비공개·실제 로컬 HTTP probe 테스트 11개, 기존 A/B 테스트 17개와 운영 빌드를 확인했다. 작업환경에는 Docker 엔진·PowerShell 실행 환경이 없고 브라우저 다운로드가 실패했으므로 실제 Docker/Windows 전환 및 새 운영 빌드의 브라우저 QA는 사용자 환경에서 위 명령으로 확인해야 한다. 기존 ABBA 실측 성공을 새 운영 배포의 성공으로 대체하지 않는다.

구성 근거: [Docker Compose의 volume target 기준 병합](https://docs.docker.com/reference/compose-file/merge/), [Microsoft WSL LAN 네트워크 안내](https://learn.microsoft.com/windows/wsl/networking).
