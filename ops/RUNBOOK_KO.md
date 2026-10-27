# Prog/Cons News — Oracle 설치·실행·복구 통합 운영서

기준일: **2026-10-24, 한국시간(KST)**. 대상 경로는 `/home/ubuntu/progcons-news-cloud`다. 이 문서는 현재 운영에 쓰는 명령의 기준이며, 과거 문서에 있는 적용 예시보다 우선한다.

## 0. 서버 OS와 운영 PC를 구분하는 공통 실행기

명령과 로직은 `ops/ops.py`로 공유한다. Ubuntu·WSL은 `ops/run.sh`, Windows PowerShell은 `ops/run.ps1`로 같은 실행기를 호출한다. 아래의 cloud 설치 절차는 **Ubuntu 서버 대상**이다. Windows·Ubuntu 운영 PC는 remote·tunnel, 별도 개발용 소스는 local, Windows에서 Linux 운영 구성 전체를 재현할 때는 wsl 역할을 선택한다.

| 목적 | Windows PowerShell | Ubuntu / WSL Bash |
| --- | --- | --- |
| 환경 확인 | `.\ops\run.ps1 doctor` | `bash ops/run.sh doctor` |
| 개인키 관리자 터널 | `.\ops\run.ps1 tunnel` | `bash ops/run.sh tunnel` |
| Oracle 상태 조회 | `.\ops\run.ps1 remote status` | `bash ops/run.sh remote status` |
| 로컬 API·Streamlit | `.\ops\run.ps1 local start --apply` | `bash ops/run.sh local start --apply` |
| 현재 소스 인계 | `.\ops\run.ps1 snapshot --apply` | `bash ops/run.sh snapshot --apply` |

remote/tunnel의 공통 설정은 `ops/client.json`이며 `client.example.json`을 참고한다. `identity_file=~/.ssh/progcons.key`는 접속 명령을 실행하는 PC의 홈을 뜻한다. 키 내용은 설정에 넣지 않는다. Windows의 local은 API·Streamlit의 네이티브 프로세스 실행이다. systemd·APT·Unix 권한을 포함한 전체 cloud 운영은 Ubuntu 또는 준비된 WSL2 Ubuntu에서 실행한다.

완전한 절차와 지원 범위는 `ops/MULTIPLATFORM_KO.md`다. 압축본에서는 `app/ops/MULTIPLATFORM_KO.md`에 있다. Ubuntu의 기존 `bash ops/run.sh status` 등은 server alias로 유지한다. Windows에서는 역할을 생략했을 때 실행 대상을 추측하지 않는다.

운영 PC에서 터널·원격 관리만 쓸 때는 **Python 3.11 이상(기준 3.12)·OpenSSH Client**를 준비하고, 압축을 푼 `app` 폴더에서 실행한다. Ubuntu는 `sudo bash ops/install_client.sh --apply`, Windows는 `ops/install_client.ps1 -Apply`로 클라이언트 준비를 수행한다. Windows bootstrap은 OpenSSH Client만 설치하며, Python이 없으면 공식 Python 설치를 안내한다. PowerShell의 선택 기능 설치는 관리자 권한이 필요하다.

`ops/client.example.json`을 `ops/client.json`으로 복사해 host·user·identity_file·remote_root를 실제 값으로 지정한다. 개인키는 별도로 보관하고 그 파일의 로컬 경로만 넣는다. PowerShell 스크립트 실행이 차단된 환경에서도 `py -3 ops/ops.py tunnel`, Ubuntu에서는 `python3 ops/ops.py tunnel`로 같은 기능을 실행할 수 있다.

앱 전체가 필요 없는 운영 PC는 ZIP 최상위에서 `py -3 install.py --mode client --target "C:\Tools\ProgCons Ops" --apply` 또는 `python3 install.py --mode client --target ~/progcons-ops-client --apply`로 도구만 배치한다. 이 모드는 worker 설정을 요구하지 않고 서버용 cloud.json도 만들지 않는다. remote 명령을 쓰려면 원격 서버에도 이번 ops 도구를 먼저 설치해야 한다.

별도의 로컬 전체 소스에서는 `local setup --apply` 후 `local start --apply`로 API·Streamlit 데모를 실행한다. Windows와 Ubuntu의 venv는 각각 새로 만든다. 기존 로컬 .env·DB를 사용할 때는 `local start --mode configured --apply`를 명시한다. 전체 Linux 운영 구성은 Ubuntu 서버 또는 준비된 WSL2 Ubuntu를 대상으로 한다. Windows의 WSL 호출 예는 `.\ops\run.ps1 wsl --distribution Ubuntu-24.04 --linux-root /home/ubuntu/progcons-news-cloud status`다.

Windows 전용 실행 검사는 이 작업 환경에서 실행하지 않았다. Windows·Ubuntu 수동 portability CI와 실제 Windows용 검사를 포함했으며, 로컬 검증의 세부 범위는 VALIDATION_KO.md에 기록했다.

## 1. 이번 통합본의 범위

초기 Oracle bootstrap 전체 소스, provider v16~v23 누적본, 제어 통합 v24·v25, 성능 v26, UI v27, 현재 회차 수집 재개 도구를 파일별로 대조했다. 소스 누적 순서는 `history/SOURCE_REGISTRY.json`에 기록했다. 운영 도구 묶음의 이름은 **v28**이며, 앱 자체의 API 표시 버전 **0.16.65**와 구분한다.

새 서버에는 최신 상태로 조립된 **전체 소스**를 설치한다. v16, v17 … v27을 차례로 실행할 필요가 없다. 현재 v26 또는 v27 서버에는 **ops 도구만** 추가할 수 있다. 이 경로는 기존 업무 소스·환경파일·DB·서비스를 교체하지 않는다.

최초 버전도 고려하되, 없는 원본을 복구했다고 주장하지 않는다. v1~v15 개별 ZIP은 이번에 접근 가능한 자료에서 찾지 못했다. 해당 변경의 남아 있는 코드와 문서는 v16 및 이후 누적본에서 확인했다. 초기 POC부터의 개발 이력, 무료 우선 0.16.67 소스, 10월 20일 전체 소스와 CI/CD 자료도 원본으로 보존했다. **0.16.67 옛 압축본을 cloud v27 위에 다시 덮어쓰면 안 된다.** 앱 버전 숫자와 cloud 패치 번호는 같은 증가 순서가 아니다.

| 파일·디렉터리 | 용도 |
| --- | --- |
| `install.py` | 빈 경로에 전체 소스 fresh 설치 / Ubuntu 서버에 tools 추가 / 운영 PC에 client 설치 / 도구 복원 |
| `app/` | bootstrap~v27을 누적한 전체 소스와 빌드된 React 화면 |
| `app/ops/ops.py`, `run.sh`, `run.ps1` | 공통 Python 실행기와 플랫폼별 얇은 진입점 |
| `app/ops/platform_ops.py`, `MULTIPLATFORM_KO.md` | SSH·WSL·네이티브 경로 처리와 플랫폼별 사용 절차 |
| `app/ops/pipeline.json` | 단계 순서와 제한시간. 알려진 Python 단계만 실행 |
| `app/ops/cloud.example.json` | 경로·공개 IP·이메일 등 비밀값 없는 설정 |
| `history/original-artifacts/` | 기존 전달본 21개의 원본. 과거 설치·설계 근거 보존 |
| `history/operator-evidence/` | 첨부 진단의 요약, v26 설치 결과, 안전한 설정 요약 |
| `history/superseded-tests/` | v25 대체 테스트와 중복되는 v24 테스트 원본 |
| `BUNDLE_MANIFEST.json` | 이번 배포 파일의 최종 SHA256. 소스 변경 검증 기준 |
| `VALIDATION_KO.md` | 이번 통합 검증과 과거 실서버 검증의 구분 |

`history`의 원본 ZIP은 이력용이다. 압축을 운영 폴더 위에 직접 풀지 않는다. 이전 installer는 원본 ZIP의 manifest와 함께 사용하도록 만들어졌다. 누적 소스 폴더에서 옛 updater를 다시 실행하는 절차는 이 운영서에 포함하지 않는다.

## 2. 현재까지 실제로 확인된 내용

| 구분 | 확인한 내용과 한계 |
| --- | --- |
| 사용자 환경 | Oracle 유료 E5.Flex, AMD x86_64, 1 OCPU·RAM 8GB. ARM 무료 인스턴스 구성과 다름 |
| 초기 배포 소스 | PostgreSQL 18·Redis·Nginx는 Docker, FastAPI는 systemd·Unix 소켓, React는 정적 파일 |
| 기존 운영 검증 | 토픽 61의 댓글 분석 182개와 단일 게시·상세 API·홈 피드 반영은 기존 v9 보고서에 기록됨 |
| 10월 24일 03:23:39 진단 | v26 설치 `installed`, UI 적용 true, 설치 전 스케줄러 active. 수집된 지문 7개가 v26과 일치 |
| 회차 #8 | Manager는 completed지만 분석 16건 중 ready 2·queued 14. 전체 완료 미확인. 이 실행의 원격 Batch 제출·유료 백업 기록은 0건 |
| 회차 #9 | 수집 도중 서비스 재시작, 분석 작업 0건, 기존 소유자는 정지. 다음 09시 예약을 기다렸으며 자동 수집 재개는 확인되지 않음 |
| 최신 10월 24일 18:26:27 진단 | #9 completed지만 분석 17/17 대기, #10은 15/15 대기, #11은 20/20 대기. 합계 52건의 분석이 남음 |
| 최신 원격·유료 기록 | #9~#11 원격 Batch 목록은 모두 0개. 유료 시도는 #9 completed 66개, #10 completed 73·failed 27개, #11 0개. 회차별 포착 기록이며 합계를 일일 전체 사용량으로 단정하지 않음 |
| v27 | 전달된 CSS·빌드 산출물과 검증 자료를 통합. 첨부 backend 지문만으로 서버의 v27 UI 적용 여부까지 증명하지 않음 |
| 이번 v28 | 스크립트·설치·설정 보존·재개 연결과 누적 소스를 로컬에서 검증. 이 문서를 만드는 환경에서 Oracle에 접속해 새 설치를 실행한 것은 아님 |

따라서 앞선 작업은 **새 환경의 부분 운영 검증을 진행한 기록**으로 남긴다. 전체 회차 완료, v26 이후 실제 처리시간, 이 새 실행기의 Oracle 설치 성공은 각각 별도 증거가 필요하다. `active`, `installed`, Manager `completed`를 전체 분석 성공으로 치환하지 않는다.

최신 자료는 `20261024T092627750331Z.zip`에서 읽었다. 03시 자료에서 #9가 수집 중단이었다는 설명은 과거 상태다. 18시 자료의 #9는 이미 분석 작업이 생성되어 있으므로 그때의 수집 재개 명령을 다시 적용할 상황으로 보지 않는다. 이 묶음은 분석 정체의 별도 원인 수정, 일일 유료 상한 인상, 과거 마감 일괄 연장을 수행하지 않는다.

## 3. 현재 서버에서 먼저 할 일 — 재설치 없음

ZIP을 `/home/ubuntu`에 올리고 운영 폴더와 다른 곳에 푼다. 이하 경로는 ZIP 내부의 최상위 폴더 이름을 기준으로 한다.

```bash
unzip progcons-cloud-ops-v28-20261024.zip -d /home/ubuntu
cd /home/ubuntu/progcons-cloud-ops-v28
python3 install.py --mode tools
python3 install.py --mode tools --apply
```

`tools`는 현재 v26 이상 배포를 확인한 뒤 `ops/`만 설치한다. 기존 `.env`, `.env.worker`, `.env.compose`, 관리자 암호, 업무 소스, PostgreSQL, SQLite를 변경하지 않는다. 스케줄러도 정지·재시작하지 않는다. 현재 서버에서 `--mode fresh`나 `install --apply`를 실행할 필요가 없다.

```bash
cd /home/ubuntu/progcons-news-cloud
bash ops/run.sh status
bash ops/run.sh verify --apply
bash ops/run.sh diagnose --apply
```

`verify`는 HTTPS와 실제 서비스 계정의 소켓·DB 권한을 검사한다. `diagnose`는 기존 읽기 전용 배포 진단기·control·llm-status·manager-status를 연결한다. 새 추론이나 자동 회차 재개를 수행하지 않는다. 결과는 `logs/cloud-ops-v28/실행시각/`에 모인다. 기존 서버 설정이 이 운영서의 분리 정책과 다르면 검증에서 실패로 남기며, 계정이나 설정을 자동 변경해 맞추지 않는다.

처음 만들어지는 `ops/cloud.json`의 IP·프로젝트 경로를 실제 값과 비교한다. 예시는 기존 서버의 `161.33.221.57`과 운영자 이메일을 사용한다. 다른 서버를 만들 때는 반드시 바꾼다.

## 4. 새 서버 설치 전 준비

서버용 자동화의 운영 기준은 **Ubuntu 24.04 amd64·Python 3.12·systemd**다. 운영 PC의 Windows/Ubuntu 선택과는 별개다. ARM 서버로 이전하려면 이미지, UID, 패키지와 컨테이너 권한을 다시 검증해야 한다. 기존 amd64 이미지를 ARM용으로 이름만 바꾸지 않는다.

OCI에서 인스턴스·디스크·공개 IP와 기존 접속 허용 정책을 준비한다. SSH 22는 운영자 접속 범위로 제한한다. HTTP-01 인증서 발급·갱신에는 공개 TCP 80의 ACME 경로에 인증기관이 접근할 수 있어야 한다. HTTPS 443은 현재 서비스의 허용 범위에 맞춘다. 이 스크립트는 OCI 보안 목록·NSG·SSH·호스트 방화벽을 일괄 변경하지 않는다.

DB 5432·Redis 6379는 루프백, API는 `/run/progcons-api/api.sock`을 사용한다. API 8000·Streamlit 8501을 공개하는 절차가 아니다.

새 서버에 ZIP을 올리고 푼 뒤, **일반 ubuntu 계정**에서 실행한다.

```bash
cd /home/ubuntu/progcons-cloud-ops-v28
python3 install.py --mode fresh
python3 install.py --mode fresh --apply
cd /home/ubuntu/progcons-news-cloud
sudo bash ops/install_host.sh --apply
```

`fresh`는 대상 경로가 비어 있지 않으면 중단한다. 기존 Git checkout·DB·설정을 덮어쓰지 않는다. 소스 설치는 실행 가능 상태의 파일만 복사하며 비밀키나 사용자 DB를 포함하지 않는다.

호스트 스크립트는 Python·venv·ACL·git·curl·unzip·OpenSSL과 `iproute2`·`procps`를 준비한다. `iproute2`의 ss는 보안 경계 검사에, `procps`의 ps는 기존 background 제어에 실제 사용된다. Docker가 없으면 공식 APT 저장소의 Docker CE·Buildx·Compose 플러그인을 설치한다. 기존 Docker를 제거·업그레이드하거나 운영자를 Docker 그룹에 넣지 않는다. 충돌 패키지나 기존 저장소 설정이 있으면 자동 삭제하지 않고 중단한다. OS 전체 upgrade·reboot는 별도 운영 작업이다.

`net-tools`는 netstat·ifconfig 등 익숙한 진단 명령을 위한 선택 항목이다. 현재 자동화는 ss·ip 계열을 기준으로 한다. `build-essential`은 GCC·G++·make 등의 빌드 도구이며, 현재 Ubuntu amd64 기본 API 의존성은 사전 빌드 wheel로 설치한 검증 이력이 있다. 소스 배포본의 C/C++ 확장을 빌드하거나 선택 의존성을 확장할 때 빌드 도구가 필요할 수 있다. 모든 네이티브 의존성이 이것만으로 해결되는 것은 아니며, 패키지에 따라 추가 헤더·라이브러리가 필요하다. Docker 이미지 안에서 필요한 빌드 도구는 이미지의 Dockerfile에서 준비한다.

두 선택 항목을 함께 준비하려면:

```bash
sudo bash ops/install_host.sh --apply --with-net-tools --with-build-tools
```

`--with-build-tools`는 `build-essential`과 `python3-dev`를 추가한다. `--apply` 없이 같은 옵션을 주면 패키지 목록만 확인한다. 기본 설치에서 컴파일러가 필요 없는 wheel을 억지로 소스 빌드하지 않는다.

공식 설치 근거: [Docker Ubuntu 설치](https://docs.docker.com/engine/install/ubuntu/).

## 5. 설정과 설치 파이프라인

`ops/cloud.json`은 설치기가 생성한다. 편집기로 경로·공개 IPv4·ACME 이메일을 확인한다. 비밀키나 DB 암호를 JSON에 넣지 않는다.

신규 DB는 `database_mode`를 `new`로 둔다. 이전 DB 복원은 12절의 두 백업 경로를 지정한다. Groq·Gemini 무료 플랜 확인값은 기본 false다. 실제 계정의 무료 조건을 확인한 경우에만 true로 설정한다. 이 값이 과금 API의 증명은 아니다.

```bash
nano ops/cloud.json
bash ops/run.sh install
bash ops/run.sh install --apply
```

첫 명령은 계획만 출력한다. 실행 시 단계 하나가 실패하면 다음 단계와 자동 시작을 중단한다. 관리자 비밀번호 단계는 터미널에서 숨김 입력을 받는다. 실행 로그에는 비밀번호를 쓰지 않는다.

| 단계 | 수행 내용 | 완료 기준 |
| --- | --- | --- |
| preflight | OS·아키텍처·systemd·Docker·신규 경로 검사 | 지원 환경, 기존 운영 재설치 차단 |
| venv | `venv` 생성, 기존 `ci/constraints.txt`로 API 의존성 설치, pip check | 고정 제약 설치·의존성 무결성 |
| configure | 운영자·워커·API 설정을 서로 다른 자격 증명으로 생성 | 3개 파일 생성, 기존 파일은 보존 |
| images | 기존 보안 Dockerfile로 db·redis·nginx 빌드 | digest·패키지·UID 검사 통과 |
| data | 신규 PostgreSQL 볼륨 소유권 준비, DB·Redis 시작 | PostgreSQL 18·Redis health 통과 |
| database | 신규 스키마 생성 또는 빈 DB 복원, 읽기 계정 권한 설정 | 현재 컬럼 존재·API 쓰기 권한 없음 |
| api-install | UID/GID 60000 API 계정·ACL·systemd·tmpfiles 설치 | 실제 계정으로 import·비밀파일 경계 확인 |
| api-start | API 서비스 활성화·시작 | Unix 소켓 기반 서비스 기동 |
| http-bootstrap | 인증서가 없을 때 ACME 전용 HTTP 진입점 | ACME 파일 제공, 다른 화면은 503 |
| tls | IP 인증서·HTTPS·갱신 타이머·Nginx reload hook | TLS 활성화, 갱신 dry-run 통과 |
| admin | 숨김 암호 입력, 상태 파일 공유, 스케줄 유닛 설치 | 무인증·오인증 401 / 정상 인증 200 |
| verify | HTTPS·ready·React·관리 경계·DB 읽기 권한 검사 | 상세 보고서 PASS |

설치 파이프라인은 **스케줄러를 시작하지 않는다.** 키를 설정하고 운영 시작 명령을 실행해야 실제 수집·추론이 시작된다. 서버에서는 npm 빌드가 필요 없다. v27까지의 React 소스와 `frontend/dist-runtime` 빌드가 함께 들어 있다.

기존 이미지 digest와 보안 패키지 검사는 그대로 유지했다. 오래된 digest를 내려받을 수 없거나 빌드 중 지정 버전 검사가 실패하면 `images`에서 중단한다. 임의로 검사를 지우는 대신 원래 이미지·스캔 절차를 갱신한다.

## 6. 파일·계정 분리

| 파일·실행 주체 | 접근 범위 |
| --- | --- |
| `.env.compose`, 0600 | pgbootstrap 관리자 DB 자격 증명, Compose 설정. 운영자용 |
| `.env.worker`, 0600 | progcons 쓰기 DB 자격 증명, 실제 수집·LLM 키·스케줄 정책 |
| `.env`, 최초 0600 → API 설치 후 0640 | progcons_api 읽기 DB 계정, Redis와 공개 읽기 설정. LLM 키 없음 |
| `.admin-password`, 0640 | 관리자 암호 원문을 별도 비공개 파일에 저장. dotenv 보간 없음 |
| `progcons-web`, UID/GID 60000 | API 코드·API 설정 읽기. 워커 키·Docker 소켓 접근 없음 |
| ubuntu 운영자 | 수집·분석 스케줄러 실행, 제한된 sudo로 systemd·Docker 관리 |

신규 설치 SQL은 관리자·쓰기·읽기 계정의 비밀번호를 다르게 만든다. 읽기 계정에는 public 테이블의 SELECT만 주고, writer가 앞으로 만드는 테이블에도 SELECT 기본 권한을 설정한다. API 계정의 superuser·role 생성 권한과 INSERT/UPDATE/DELETE가 발견되면 중단한다. 현재 서버의 기존 계정을 이 정책으로 자동 변환하지 않는다.

API systemd의 NoNewPrivileges·ProtectSystem·ProtectHome·PrivateTmp·빈 capability 집합과 Unix 소켓 구성을 유지했다. 예전 TCP 8000 방화벽 스크립트를 이 Unix 소켓 환경에 자동으로 이식하지 않는다.

## 7. 키 입력과 실제 호출 확인

키는 터미널에서 숨김 입력한다. 빈 입력은 기존 값을 유지한다. 명령행 인자·셸 이력·JSON에 키를 넣지 않는다.

```bash
bash ops/run.sh secrets --key OPENAI_API_KEY --apply
bash ops/run.sh secrets --apply
```

두 번째 명령은 지원하는 수집·LLM 키를 차례로 묻는다. OpenRouter·Groq·Gemini 무료 키와 Gemini 유료 키는 따로 취급한다. 기존 실행 중인 워커의 키를 변경했다면 상태를 확인한 뒤 restart로 다시 읽힌다. ADMIN_PASSWORD는 이 도구로 받지 않으며 `admin` 프로필의 별도 암호 파일 방식을 사용한다.

NAVER에는 `NAVER_CLIENT_ID`·`NAVER_CLIENT_SECRET`, Daum에는 `KAKAO_REST_API_KEY`가 필요하다. start/restart는 `config/sources.yaml`에서 켠 수집기의 필수 키가 비어 있으면 실행 전에 중단한다. 특정 소스를 의도적으로 쓰지 않을 경우 해당 source의 enabled를 false로 정리한다. 키 존재 검사는 실제 검색 권한·잔여 쿼터의 증명은 아니다.

기존 서버에서 이미 확인한 키를 이번 도구 설치 때문에 다시 호출할 필요는 없다. 새 계정·새 키를 검증할 때만 다음을 실행한다.

```bash
bash ops/run.sh providers
bash ops/run.sh providers --apply
```

이 명령은 기존 무료 공급자 진단기와 **합성 입력 1건의 gpt-6-luna 동기 호출**을 연결한다. 무료 진단의 최대 추론 수는 JSON 기본값 3, 별도로 유료 직접 호출 1건이다. 운영 기사·댓글을 보내지 않는다. 테스트 직접 호출은 운영 요청 장부·일일 100회 카운터 바깥의 별도 검증 비용이다. HTTP 자동 재시도는 끈다.

무료 공급자 진단이 실패하고 유료 작은 호출만 통과하면 부분 결과를 저장하고 실패 종료한다. 이를 무료 전체 정상이나 전체 처리량 검증으로 표시하지 않는다. 모델 목록 조회·키 존재·작은 합성 호출 성공은 실제 큰 입력의 성공이나 완료시간 보장이 아니다.

## 8. IP 인증서와 관리자 접속

IP 인증서는 `progcons-ip` 이름으로 `/etc/letsencrypt/live/progcons-ip/`에 저장한다. Certbot은 별도 `/opt/progcons-certbot` venv를 사용하며, 새 설치 버전은 JSON의 5.8.0이다. 기존 설치가 있으면 5.4 이상인지 확인해 재사용한다.

새 IP 인증서는 webroot·shortlived 프로필로 발급한다. 기존 인증서가 있으면 IP 일치와 잔여 유효시간을 검사하고 강제 재발급하지 않는다. 만료가 임박해 검사에서 중단됐다면 원래 갱신 서비스와 journal을 먼저 확인한다. 인증서 발급 후 기존 cloud/TLS Compose를 시작하고, 하루 두 번의 갱신 타이머와 Nginx reload hook을 설치한다.

공식 근거: [Let's Encrypt IP 인증서](https://letsencrypt.org/2026/03/11/shorter-certs-certbot.html), [Certbot 사용 가이드](https://eff-certbot.readthedocs.io/en/stable/using.html). IP 인증서의 수명은 짧으므로 갱신 timer·hook·80번 ACME 접근이 함께 동작해야 한다.

공개 HTTPS의 `/admin`, `/api/admin`은 403으로 유지한다. Windows·Ubuntu 운영 PC에서 동일한 tunnel 명령을 사용한다. 아래의 identity는 각각 그 PC의 개인키 파일 경로다.

```powershell
.\ops\run.ps1 tunnel --identity "C:\Users\ckstn\Keys with spaces\oracle.key"
```

```bash
bash ops/run.sh tunnel --identity "$HOME/.ssh/oracle.key"
```

공통 Python을 직접 부를 때는 Windows에서 `py -3 ops/ops.py tunnel ...`, Ubuntu에서 `python3 ops/ops.py tunnel ...`이다. 접속 대상은 client.json 또는 --host/--user/--port로 지정한다. SSH는 전경에서 실행하며 호스트키 확인·키 암호 입력을 그대로 유지한다. Ctrl+C로 터널을 끝낸다. Ubuntu 키 mode와 Windows ACL을 같은 chmod 검사로 취급하지 않는다.

브라우저는 `http://127.0.0.1:18080/admin`, 계정은 `admin`이다. 새 서버면 IP를 바꾼다. 운영자의 progcons-web 보조 그룹이 추가된 직후에는 **새 SSH 로그인**으로 접속해야 소켓 권한이 반영된다. 터널 로컬 포트는 127.0.0.1에만 바인딩한다.

암호를 바꾸거나 신규 관리자 설정을 별도로 실행하려면:

```bash
bash ops/run.sh admin --apply
```

이 단계는 기존 설정 도구의 정지 조건을 그대로 사용한다. 동작 중인 스케줄이 있으면 우선 중단하고, 암호·API 검증을 마친 뒤 필요한 경우 start한다. 설치 완료 후 암호를 매번 다시 설정할 필요는 없다.

## 9. 실행·중지·로그

```bash
bash ops/run.sh start
bash ops/run.sh start --apply
bash ops/run.sh status
bash ops/run.sh logs --job schedule --lines 100
```

start는 기존 control 구현으로 단일 통합 스케줄러를 시작한다. `--run-now`를 자동 전달하지 않는다. 이미 대기 중인 분석은 내부 복구 tick에서 진행될 수 있으므로, 현재 상태와 회차 마감을 확인한다.

```bash
bash ops/run.sh stop --apply
bash ops/run.sh restart --apply
bash ops/run.sh logs --job api --lines 100
bash ops/run.sh logs --job db --lines 50
bash ops/run.sh logs --job redis --lines 50
bash ops/run.sh logs --job nginx --lines 50
```

stop/restart의 대상은 기존 앱 제어 경로다. DB·Redis·공유 Nginx를 같은 명령으로 중지하지 않는다. React는 Nginx가 제공하는 정적 UI이므로 별도 UI 프로세스가 없는 것이 정상이다. db/redis/nginx 조회는 실제 Compose 라벨과 마운트로 프로젝트를 식별한다.

| 관찰값 | 해석 |
| --- | --- |
| systemd active | 프로세스 기동 상태. DB 연결·게시 완료와 별개 |
| `/api/ready` database=ok | API의 실제 DB 접속 확인 |
| Manager completed | 수집·선별 orchestration 종료일 수 있음 |
| analysis_pending / queued / waiting_batch | 남은 분석·원격 결과가 있음 |
| ready / excluded / failed | 작업별 결과. excluded는 게시 기준에 따른 정상 제외일 수도 있음 |
| `backup_unknown` / `submission_unknown` | 원격 결과가 불명확. 시간만으로 재전송하지 않음 |
| 이전 회차 completed + 새 회차 미시작 | 다음 예약을 기다리는지, 중단 수집이 남았는지 함께 확인 |

## 10. 스케줄·처리시간·비용 정책

새 설치는 기존 cloud v19/v21/v26의 설정을 명시적으로 재현한다. 기존 서버의 설정은 tools 설치나 verify가 변경하지 않는다.

| 작업 시작 | 정시 주요 이슈 공개 목표 | 기본 grace 종료 | 다음 정규 작업 |
| --- | --- | --- | --- |
| 03:00 | 06:00 | 08:30 | 09:00 |
| 09:00 | 12:00 | 14:30 | 15:00 |
| 15:00 | 18:00 | 20:30 | 21:00 |
| 21:00 | 다음날 00:00 | 다음날 02:30 | 다음날 03:00 |

목표 180분 + grace 150분, 다음 회차 전 여유 30분이다. 늦게 시작하거나 재개한 회차에 330분을 새로 더하지 않는다. 공개 시각에는 준비된 게시 결과부터 반영한다. 회수·분석 재개·유료 백업·상태 저장·주요 이슈 반영은 분리된 예약 작업을 유지한다. 구형 단독 Batch timer를 통합 schedule과 함께 켜지 않는다.

v26의 요청별 무료 누적 예산은 30초·실제 시도 최대 2회다. 재시작·재개로 초기화하지 않는다. 댓글 분석은 기본 4개 단위의 안정된 하위 요청으로 나누고 완료 결과를 재사용한다. 무료 예산 종료 후 OpenAI 동기 호출 경로를 쓸 수 있으므로 **Batch 할인 단가가 적용되는 경로와 구분**한다. 유료 백업 일일 요청 상한 기본값은 100회다.

이미 원격 Batch가 진행 중인 요청, 유료 결과가 불명확한 요청, 완료 응답은 새 직접 호출로 겹쳐 보내지 않는다. 기존 원격 취소·결과 회수·과금 시도 장부를 유지한다. 이 정책은 처리시간과 중복 과금 방지를 함께 고려한 것이며, 3시간 완료를 보장하지 않는다.

#8의 지연을 Batch 대기로만 설명하면 안 된다. 해당 첨부 진단에서는 원격 Batch 제출 0·유료 백업 0이며, 무료 호출 실패·반복 재시도 기록이 큰 비중을 차지했다. 또한 #8은 v26 적용 전 시작한 실행이므로 v26 적용 후 성능 수치가 아니다.

v26 이후의 최신 #9~#11도 전체 분석이 끝나지 않았다. 원격 Batch 기록 0개와 `backup_queued` 대기를 구분해야 한다. #10에서 유료 시도가 100개 포착됐고 #11에는 0개였지만, 이 기록만으로 유일한 정체 원인을 확정하지 않는다. 일일 상한·회차 dispatch 마감·하위 요청 수·paid pump 결과를 함께 확인하는 별도 분석 과제가 남아 있다. 새 설치 성공이나 작은 공급자 시험 통과를 이 문제의 해결로 보고하지 않는다.

## 11. 중단 회차 진단과 재개

역사적 #8·#9를 명령의 기본값으로 넣지 않았다. 현재 회차 번호를 확인하고 명시한다. 아래에서 `cycle_id`에는 조회한 회차 번호를 직접 입력한다.

```bash
read -r -p '확인한 회차 ID: ' cycle_id
bash ops/run.sh evidence --cycle "$cycle_id" --apply
bash ops/run.sh status --cycle "$cycle_id"
```

`evidence`는 기존 `capture_cycle_evidence.py`를 사용한다. 실제 회차·Agent·요청·소유자·서비스 로그를 연결해 보고서를 만든다. 서비스를 중지하거나 추론을 실행하지 않는다.

**분석 작업이 아직 만들어지기 전 수집 중단**이라면:

```bash
bash ops/run.sh resume-collection --cycle "$cycle_id"
bash ops/run.sh resume-collection --cycle "$cycle_id" --apply
```

기존 `resume_current_cycle.py`를 통합한 경로다. 스케줄러가 active이고, 현재 시간대의 회차이며, 기존 소유자가 정지했고, 원래 작업 마감 안에 있을 때만 같은 회차의 수집 재개 요청을 넣는다. 분석 입력·게시가 이미 있으면 거절한다. 현재 03시 작업의 원래 마감이 08:30이면 이를 유지하며, 새 회차나 새 330분을 만들지 않는다. 중복 요청은 기존 접수를 재사용한다.

**분석 작업이 있고 grace가 끝나 보류 중**이라면:

```bash
bash ops/run.sh resume-analysis --cycle "$cycle_id" --minutes 30
bash ops/run.sh resume-analysis --cycle "$cycle_id" --minutes 30 --apply
```

이는 기존 control의 명시적 추가 처리 허용이다. 수집 재개와 다른 동작이며 대상 회차·남은 분석·다음 회차와의 관계를 먼저 확인한다. 완료 결과·실패 증거·과금 장부를 지우지 않는다. 회차가 예전 시간대로 넘어갔거나 도구가 거절하면 보고된 이유를 확인한다.

`resumed`는 같은 회차의 소유자·복구 기록을 확인했다는 뜻이다. `queued`·`running`은 접수되었지만 실제 재개가 아직 확인되지 않았을 수 있다. `manager_finished`도 전체 분석 완료가 아니다. 임의 SQL로 status를 바꾸거나 신규 Manager를 하나 더 실행하지 않는다.

## 12. 백업과 새 서버 복원

```bash
bash ops/run.sh backup --apply
```

백업은 PostgreSQL custom dump와 `pg_restore --list` 검사, LLM SQLite online backup, 환경파일·관리자 암호의 비공개 사본, SHA256 manifest를 만든다. 경로는 해당 실행 디렉터리의 `private-backup/`이다. 키와 저장 응답이 포함되므로 진단 공유용 ZIP으로 사용하지 않는다.

DB dump와 SQLite는 각각 일관된 백업이지만 둘을 합친 분산 트랜잭션 스냅샷은 아니다. 이전 시점의 앱·라우터 상태를 함께 맞춰야 하는 이전 작업에서는 status 확인 → stop → backup 순서로 진행하고, 운영을 다시 할 때만 start한다. 정지해도 이미 원격에 전송된 Batch는 끝나지 않을 수 있다.

새 서버 복원은 `ops/cloud.json`에 다음 세 항목을 설정한 뒤 install을 실행한다.

```json
{
  "database_mode": "restore",
  "database_backup": "/home/ubuntu/restore/postgres.dump",
  "router_backup": "/home/ubuntu/restore/llm-router.sqlite3"
}
```

이는 전체 JSON에서 해당 필드만 바꾸는 예다. PostgreSQL은 **빈 public 스키마**에만 복원한다. `--clean`, DROP, 기존 DB 위 덮어쓰기를 사용하지 않는다. 역할 소유권·ACL은 dump에서 가져오지 않고 신규 계정으로 재구성한다. 현재 코드가 요구하는 컬럼이 빠진 옛 스키마는 자동 추측 마이그레이션하지 않고 거절한다. 검증된 최신 백업을 사용한다.

LLM 라우터 백업을 함께 요구하는 이유는 유료 시도와 `unknown` 상태를 보존하기 위해서다. 새 DB만 복원해 이미 보낸 요청을 새 요청처럼 취급하지 않는다. SQLite 목적지가 이미 있으면 덮어쓰지 않는다. 실제 공급자 키는 새 서버의 worker 파일에 별도로 입력한다.

기존 DB가 있는 현재 서버에서는 `database` 설치 단계를 실행하지 않는다. `init-db`도 재배포의 기본 명령으로 사용하지 않는다. 현재 코드의 create_all은 테이블 삭제가 아니지만, 신규 설치·스키마 변경·백업 복원의 목적은 구분해야 한다.

## 13. 보안·화면·CI/CD 연결

```bash
bash ops/run.sh security --apply
```

이 단계는 기존 verify 경계 검사에 공개 바인딩된 내부 TCP 포트가 없는지 확인을 더한다. TLS·ready·관리 경로 403·Unix 소켓 무인증 401·서비스 UID·키 분리·DB 쓰기 권한을 검사한다. 호스트에서의 관찰이며, 별도 PC의 외부 도달성·CVE 스캔·전체 보안 인증과 구분한다.

기존 SEC-01~10 점검 패키지는 `ops/security-reference/`에 보존했다. 그 host 프로필의 TCP 8000 방화벽·옛 프로젝트 경로를 현재 UDS 배포의 기대값으로 그대로 사용하지 않는다. 실제 시스템 설계가 다른 부분은 현재 `security` 단계가 담당한다. 기존 모듈의 원리·HTTP·인벤토리·스캔 기능은 원본 설명서에 남겼다.

v27은 v26 메뉴의 단일 span에 옛 `last-child` CSS가 적용되어 글씨가 11px로 줄고 모바일에서 사라지던 문제를 수정한 버전이다. 통합본의 일반 메뉴·요약·본문은 기본 16px, 보조 정보 14px, 카드 제목은 데스크톱 20px·모바일 19px다. source CSS와 빌드 파일을 함께 보존했고 이전 해시 assets도 남겨 열린 탭의 참조를 유지했다. 적용 후 브라우저 강력 새로고침으로 확인한다.

기존 GitHub CI/CD workflow·제약 파일·artifact 검증·배포 도구도 전체 소스에 포함되어 있다. 그러나 WSL의 `progcons-wsl32` runner와 기존 배포 경로가 Oracle로 이전됐다는 증거는 없다. 이 설치기로 GitHub CD의 대상을 자동 변경하거나 옛 runner를 Oracle에 중복 등록하지 않는다. Oracle CD로 연결할 때는 실제 runner·배포 경로·권한·정확한 artifact와 checksum을 별도 확인한다. 이 새 ops 검증은 기존 CI artifact 검증의 대체물이 아니다.

## 14. 실패 시 재실행·복원

각 실행은 `logs/cloud-ops-v28/UTC시각/` 아래 `report.json`, 단계별 비공개 로그, 검증 결과를 남긴다. 성공 종료 0, 실패는 해당 단계의 비영(非0) 종료코드, 사용자 중단은 130이다. 로그에는 비밀파일을 통째로 출력하지 않는다.

실패 원인을 해결한 뒤, 설치 파이프라인의 실패 지점부터 실행할 수 있다.

```bash
bash ops/run.sh install --from-stage tls
bash ops/run.sh install --from-stage tls --apply
```

`--from-stage`는 앞 단계를 자동 성공 처리하지 않는다. 해당 단계의 파일·서비스·자격 증명 선행 조건을 다시 검사한다. DB 복원 도중 실패해 일부 테이블이 생겼다면 비어 있지 않은 DB 검사가 재실행을 차단한다. 남은 내용을 지워 처음부터 시도하는 동작은 없다. 보고서와 백업을 확인해 복원 계획을 세운다.

| 실패 | 확인할 위치·조치 |
| --- | --- |
| OS/amd64 불일치 | host 보고서. 현재 프로필에 맞는 이미지·OS 준비 |
| 의존성 고정 설치 실패 | venv.log, constraints. 임의 unpinned 설치로 넘어가지 않음 |
| PostgreSQL 볼륨·권한 오류 | data.log·DB 로그. PostgreSQL 18 여부·기존 볼륨 식별 |
| API 502·ready 실패 | API journal, 소켓·service UID·DB 읽기 계정·부모 디렉터리 ACL |
| 인증서 발급/갱신 실패 | tls.log, ACME 80 접근·공개 IP·Certbot 버전·renew service |
| 관리자 503 | 암호 파일·ADMIN_PASSWORD_FILE·API 재시작 상태 |
| source_mismatch·알 수 없는 ops 파일 | 사용자 수정과 해시 비교. 강제 전체 덮어쓰기 금지 |
| Manager 중단/DB running | 현재 소유자·자식·분석 작업 수 확인 후 11절 선택 |
| paid unknown | 실제 공급자 요청 결과와 장부 확인. elapsed만으로 재시도하지 않음 |

ops 도구만 되돌리려면 설치기가 출력한 **실제** backup 경로를 사용한다.

```bash
python3 install.py --restore /home/ubuntu/progcons-news-cloud/logs/cloud-ops-installer/실제시각
python3 install.py --restore /home/ubuntu/progcons-news-cloud/logs/cloud-ops-installer/실제시각 --apply
```

현재 파일이 설치 이후 수정됐으면 복원을 거절한다. 이 복원은 업무 소스·설정·DB·서비스 상태를 복원하는 명령이 아니다. 과거 v26/v27 업무 소스 롤백은 해당 원본 패키지의 검증된 installer와 그때의 백업을 사용한다.

## 15. 다음 대화에 가져갈 인계 자료

```bash
bash ops/run.sh handoff --apply
```

현재 실제 Python·프론트 소스, 배포 스크립트, 파일 지문, 제약 파일, 이 운영서, 버전 출처와 안전한 worker 설정 필드를 `progcons-current-source-context.zip`으로 묶는다. `.env*`, 암호, DB, 기사·댓글 원본 로그는 제외한다. 소스에 공급자 토큰 형태가 감지되면 내보내기를 중단한다.

실행 상태까지 이어서 분석해야 하면 `evidence --cycle`의 ZIP도 함께 보관한다. **소스/문맥 ZIP + 특정 회차 증거 ZIP**이 다음 수정의 입력이다. 파일 지문만 보고 실제 소스 전체를 읽은 것처럼 판단하지 않도록 소스 자체를 포함했다.

다음 담당자는 `HANDOFF_KO.md` → 이 운영서 → `SOURCE_REGISTRY.json` → 실제 소스 → 최신 회차 증거 순서로 읽는다. 새 변경 후에는 기존 파일을 원본으로 보존하고, 새 최종 manifest와 검증 결과를 함께 갱신한다.

Windows·Ubuntu 공통 소스 인계는 `snapshot --apply`로 수행한다. 예: `py -3 ops/ops.py snapshot --apply` 또는 `bash ops/run.sh snapshot --apply`. 서버 control·fcntl을 거치지 않으며 client.json·개인키·.env·DB는 제외한다. 특정 회차 증거는 서버에서 evidence를 실행하거나 운영 PC에서 remote evidence로 요청한다.
