# Windows·Ubuntu 공통 실행과 관리자 접속

기준: 2026-10-24. **명령과 Python 로직은 공유하고, 셸 진입점과 OS에 종속된 작업만 나눈다.** 서버에 설치하는 환경과 그 서버를 관리하는 PC의 환경을 별도로 지정한다.

## 1. 실행 구조

| 구성 | 역할 |
| --- | --- |
| `ops/ops.py` | Windows·Ubuntu 공통 명령 해석과 실행 대상 선택. 표준 라이브러리만 사용 |
| `ops/run.sh` | Ubuntu·WSL에서 Python을 고르고 인자를 전달하는 얇은 진입점 |
| `ops/run.ps1` | Windows PowerShell에서 같은 Python 실행기에 인자를 전달 |
| `platform_ops.py` | 경로·Python venv·SSH·WSL·로컬 자식 환경을 처리 |
| `cloud_ops.py` | Ubuntu 서버의 기존 설치/제어 파이프라인. Linux를 선택한 뒤에만 import |
| 기존 `progcons.cli background` | Windows·Linux의 로컬 프로세스 소유권·중복 실행·중지 로직 재사용 |

명령을 셸 문자열로 재조합하지 않고 인자 배열로 전달한다. SSH의 원격 Linux 셸 경계에서는 한 번만 POSIX 인용을 적용한다. 개인키 파일에 공백이 있어도 한 인자로 처리한다.

| 실행 대상 | Windows 네이티브 | Ubuntu | Windows의 WSL2 Ubuntu |
| --- | --- | --- | --- |
| 환경 확인 `doctor` | 구현 | 구현 | 구현 |
| 개인키로 관리자 터널 `tunnel` | Windows OpenSSH Client | Linux OpenSSH Client | Linux OpenSSH Client |
| Oracle 원격 제어 `remote` | SSH로 서버의 같은 명령 실행 | SSH로 서버의 같은 명령 실행 | SSH로 서버의 같은 명령 실행 |
| 로컬 API·Streamlit `local` | 기존 Windows PID 제어 재사용 | 기존 Linux 프로세스 제어 재사용 | Linux 프로세스 제어 |
| cloud 전체 설치·systemd·UID·APT `server` | `remote` 또는 명시적 `wsl` 경로 사용 | Ubuntu 24.04 amd64 서버 기준 | systemd·Docker가 준비된 Ubuntu 24.04 기준 |
| React+Nginx의 동일 cloud 구성 | Ubuntu 서버 원격 실행 또는 WSL 사용 | 기존 cloud 구성 유지 | Linux 구성으로 실행 |

Windows에 systemd·APT를 흉내 내어 설치하지 않는다. Windows 네이티브의 `local` 범위는 API·Streamlit이다. 수집/분석 worker와 Linux 운영 구성 전체는 Ubuntu 서버 또는 WSL2에서 기존 경로로 실행한다. 이전 source에 Windows worker 명령이 있다고 해서 모든 최신 LLM 복구 모듈의 Windows 운영 호환성을 새로 입증한 것은 아니다.

## 2. 가장 짧은 사용법

압축을 푼 `app` 디렉터리에서 바로 사용할 수 있다. 서버 관리·터널만 쓸 PC에는 앱 의존성 전체를 설치할 필요가 없다. **Python 3.11 이상과 OpenSSH Client**가 필요하며, 앱 설치·테스트의 기준 Python은 3.12다.

| 작업 | Windows PowerShell | Ubuntu / WSL Bash |
| --- | --- | --- |
| 환경 확인 | `.\ops\run.ps1 doctor` | `bash ops/run.sh doctor` |
| 관리자 접속 | `.\ops\run.ps1 tunnel` | `bash ops/run.sh tunnel` |
| 서버 상태 | `.\ops\run.ps1 remote status` | `bash ops/run.sh remote status` |
| 서버 로그 | `.\ops\run.ps1 remote logs --job schedule` | `bash ops/run.sh remote logs --job schedule` |
| 재시작 계획 | `.\ops\run.ps1 remote restart` | `bash ops/run.sh remote restart` |
| 재시작 실행 | `.\ops\run.ps1 remote restart --apply` | `bash ops/run.sh remote restart --apply` |

이 표는 아래의 `ops/client.json`을 준비한 경우다. `status`와 `logs`는 조회를 실행한다. 나머지 원격 변경 명령은 `--apply`가 없으면 접속하지 않고 계획만 출력한다. `--plan`은 터널·원격 조회에도 접속 없는 계획 출력을 요청한다.

PowerShell 스크립트 실행 정책 때문에 `.ps1`이 차단되면 공통 Python 진입점을 직접 사용한다. 시스템 전체 실행 정책을 바꿀 필요는 없다.

```powershell
py -3 ops/ops.py doctor
py -3 ops/ops.py remote status
py -3 ops/ops.py tunnel
```

Ubuntu에서도 셸 wrapper 없이 `python3 ops/ops.py ...`로 동일한 명령을 실행할 수 있다. 특정 Python을 골라야 하면 `PROGCONS_OPS_PYTHON`에 실행 파일 경로를 지정한다. PowerShell과 Bash wrapper가 둘 다 이 설정을 사용한다.

## 3. 운영 PC 준비

Ubuntu 운영 PC의 패키지 준비:

```bash
sudo bash ops/install_client.sh --apply
```

이 스크립트는 Python·venv·pip·OpenSSH Client·인증서·unzip을 준비한다. 서버용 Docker나 systemd 서비스를 설치하지 않는다. 서버 자체의 설치는 기존 `install_host.sh`와 `server install` 절차를 사용한다.

Windows는 Python을 준비한 뒤 다음으로 OpenSSH Client를 확인한다.

```powershell
.\ops\install_client.ps1
.\ops\install_client.ps1 -Apply
```

OpenSSH Client가 없을 때만 Windows 선택 기능으로 설치한다. 그 설치에는 관리자 PowerShell이 필요하다. OpenSSH Server·sshd 서비스·방화벽 규칙은 추가하지 않는다. Python 명령이 없으면 공식 Python 설치가 필요하다고 표시한다. 이 bootstrap은 Python 자체를 다운로드해 자동 설치하는 도구가 아니다.

PowerShell wrapper·client bootstrap은 PowerShell 5.1 이상을 대상으로 작성했다. Windows 실행 정책은 직접 Python 명령 또는 사용자의 기존 조직 정책을 따른다.

전체 앱 소스가 필요 없는 운영 PC에 도구만 따로 배치하려면, ZIP 최상위의 installer를 사용한다.

```powershell
py -3 install.py --mode client --target "C:\Tools\ProgCons Ops" --apply
```

Ubuntu에서도 `python3 install.py --mode client --target ~/progcons-ops-client --apply`로 같은 도구를 배치한다. `client` 모드는 worker 설정을 요구하지 않고, 서버용 cloud.json을 만들지 않는다. `.env`·DB·서비스·개인키를 복사하지 않는다. `tools` 모드는 기존 Ubuntu cloud 서버에 ops만 추가할 때 유지한다.

## 4. 공통 SSH 설정

`ops/client.example.json`을 `ops/client.json`으로 복사하고 실제 접속 대상과 개인키 경로를 확인한다. `~/.ssh/progcons.key`의 `~`는 **현재 명령을 실행하는 PC의 사용자 홈**이다. Windows의 사용자 홈과 Ubuntu·WSL의 홈은 서로 다르다.

```json
{
  "schema_version": 1,
  "host": "161.33.221.57",
  "user": "ubuntu",
  "port": 22,
  "identity_file": "~/.ssh/progcons.key",
  "remote_root": "/home/ubuntu/progcons-news-cloud",
  "remote_socket": "/run/progcons-api/api.sock",
  "local_port": 18080
}
```

키 파일 내용·암호·API 키는 JSON에 저장하지 않는다. 상대 identity_file 경로는 해당 client.json 디렉터리를 기준으로 해석한다. 명령행의 `--identity`, `--host`, `--user`, `--port`, `--remote-root`, `--local-port`로 해당 값만 바꿀 수 있다. `--ssh-config`는 별도 JSON을 고른다.

개인키를 다른 위치에 둔 경우:

```powershell
.\ops\run.ps1 tunnel --identity "C:\Users\ckstn\Keys with spaces\oracle.key"
```

```bash
bash ops/run.sh tunnel --identity "$HOME/.ssh/oracle.key"
```

둘 다 같은 SSH 로직으로 `127.0.0.1:18080 → 원격 /run/progcons-api/api.sock`을 연결한다. 공개 관리자 포트를 새로 열지 않는다. 터널이 연결된 뒤 브라우저에서 `http://127.0.0.1:18080/admin`에 접속한다. 사용자명은 admin, 암호는 서버에서 설정한 관리자 암호다.

터널은 현재 터미널에서 유지된다. Ctrl+C로 끝낸다. 로컬 포트가 이미 사용 중이면 다른 프로세스를 죽이지 않고 실패한다. 다른 포트가 필요하면 `--local-port 18081`을 주고 그 포트의 URL로 접속한다. `ExitOnForwardFailure`도 유지해 포트 충돌을 성공으로 표시하지 않는다.

SSH 호스트키 확인과 개인키 암호 입력은 OpenSSH가 담당한다. 검증을 끄거나 개인키 암호를 프로그램이 보관하지 않는다. 최초 연결에서 표시되는 호스트키는 사용자가 확인한다.

Ubuntu의 키 파일은 그룹·다른 사용자에게 권한이 있으면 중단한다. 해당 개인키 파일에 `chmod 600` 또는 400을 적용한다. Windows는 POSIX chmod로 ACL을 판정하지 않으며 Windows OpenSSH의 파일 ACL 검사를 따른다. WSL에서 `/mnt/c/...` 키 권한이 맞지 않으면 WSL 사용자 홈의 SSH 디렉터리에서 적절한 Linux 권한으로 사용하는 방법을 선택한다.

이 연결의 원격 소켓은 Linux 서버에 있다. Windows 로컬 Unix socket을 생성하거나 Windows sshd로 연결하는 방식이 아니다. OpenSSH 버전에 따른 문법 검사는 수동 portability CI에도 포함했다. 이 환경에서 실제 Windows 인증 연결까지 검증했다고 주장하지 않는다.

## 5. 서버 관리와 설치 대상 구분

운영 PC에서 `remote status`를 실행하면 다음 흐름으로 진행한다.

1. 운영 PC의 OpenSSH Client와 개인키로 서버에 접속한다.
2. 원격 프로젝트의 `venv/bin/python`과 `ops/ops.py server`를 실행한다.
3. 기존 Ubuntu 파이프라인이 실제 systemd·DB·Docker 상태를 조회한다.
4. 서버의 종료코드를 운영 PC에 그대로 돌려준다.

원격 서버에도 이 개정판의 ops 도구가 먼저 설치되어 있어야 한다. 이번 명령은 파일 업로드나 서버 ops 업데이트를 암묵적으로 수행하지 않는다. 기존 서버 적용은 `install.py --mode tools --apply`를 서버에서 한 번 실행한다. client 모드는 서버 설치를 대신하지 않는다.

```powershell
.\ops\run.ps1 remote evidence --cycle 12 --apply
.\ops\run.ps1 remote verify --apply
```

회차 번호 12는 사용법 예시다. 실제 현재 ID로 바꾼다. Ubuntu에서도 `bash ops/run.sh remote ...` 뒤의 인자는 같다. remote의 `--server-config`는 서버의 cloud 설정 경로이며, `--ssh-config`는 운영 PC의 접속 설정 경로다.

관리자 암호·키를 숨김 입력하는 `remote admin`, `remote secrets`, 관리자 단계가 포함된 `remote install`은 실제 대화형 터미널이 필요하다. SSH PTY를 할당해 입력하며 비밀번호를 명령행 문자열로 넘기지 않는다. 서버에서 필요한 sudo 권한도 그 서버의 기존 설정을 따른다.

Ubuntu 서버에 직접 로그인해 있는 경우:

```bash
bash ops/run.sh server status
bash ops/run.sh server verify --apply
bash ops/run.sh server start --apply
```

기존 Ubuntu 명령인 `bash ops/run.sh status`·`start --apply`도 호환 alias로 유지한다. 새 문서·자동화에는 역할이 명확한 server/remote/local을 우선한다. Windows에서 역할 없는 status를 실행하면 대상을 추측하지 않고 선택을 요구한다.

## 6. Windows 네이티브 로컬 앱

로컬 PC의 전체 소스 디렉터리에서:

```powershell
.\ops\run.ps1 local setup --apply
.\ops\run.ps1 local start api --apply
.\ops\run.ps1 local start ui --apply
.\ops\run.ps1 local status
.\ops\run.ps1 local logs api --lines 50
.\ops\run.ps1 local stop --apply
```

Ubuntu에서도 `bash ops/run.sh local ...`로 같다. setup은 해당 OS의 venv를 만들고 api/ui 의존성을 고정 제약으로 설치한다. Windows의 venv/Scripts/python.exe와 Linux의 venv/bin/python을 구분한다. 다른 OS에서 만든 venv는 덮어쓰거나 공유하지 않는다.

기본 local 모드는 **합성 데이터 데모**다. 자식 프로세스에만 portfolio/demo 설정을 주고 LLM·수집 키·쓰기 API 토큰을 비운다. 기존 .env 파일은 편집하지 않는다. API는 127.0.0.1:8000, Streamlit은 127.0.0.1:8501로 시작한다. Docker·실제 PostgreSQL이 없는 Windows에서도 데모용 진입 경로를 사용할 수 있게 했다.

기존 로컬 DB로 API·Streamlit을 구동하려면, 준비해 둔 로컬 .env와 DB를 사용하는 **configured 모드**를 명시한다.

```powershell
.\ops\run.ps1 local start api --mode configured --apply
.\ops\run.ps1 local start ui --mode configured --apply
```

이 경로는 DB 초기화·Docker 기동·백업 복원을 자동 수행하지 않는다. 로컬 PostgreSQL·Redis 설정이 필요하면 기존 개발 환경 절차로 먼저 준비한다. 재시작할 때도 같은 data mode를 지정한다. API·UI 프로세스 소유권과 PID 재사용 방지는 기존 플랫폼별 background 구현을 재사용한다.

cloud worker 설정이 있는 checkout은 local 실행을 거절한다. 운영 서버 소스와 로컬 학습용 소스를 별도 경로에 둔다. React/Nginx의 동일 배포 구성까지 Windows에서 재현하려면 다음 WSL 경로를 사용한다.

## 7. Windows에서 Ubuntu 운영 구성 전체를 실행할 때

Windows에서 Python venv와 Linux venv를 공유하지 않고, WSL2의 Ubuntu 안에 소스를 별도로 배치한다. 해당 Ubuntu의 systemd·Docker·cloud.json·Linux 경로를 먼저 준비한다. 이 adapter가 WSL 설치·배포판 변환·종료·재부팅을 자동 수행하지는 않는다.

```powershell
wsl.exe --list --verbose
.\ops\run.ps1 wsl --distribution Ubuntu-24.04 --linux-root /home/ckstn/progcons-news-cloud status
.\ops\run.ps1 wsl --distribution Ubuntu-24.04 --linux-root /home/ckstn/progcons-news-cloud install --apply
```

배포판 이름·사용자명·경로는 실제 설치값으로 바꾼다. adapter는 wsl.exe의 distribution·cd·exec 인자를 분리해서 전달한다. 실행은 WSL 내부의 Bash → 공통 Python → Ubuntu server backend로 이어진다. Git Bash의 존재를 WSL이나 Ubuntu 설치로 간주하지 않는다.

## 8. 검증 범위

이 개정판은 공통 실행기와 Windows 분기의 모의 시험, Ubuntu의 실제 Bash 전달·OpenSSH 문법·합성 API 기동/조회/중지로 검증한다. 현재 작업 환경에서 native Windows·PowerShell·WSL 실행을 실제로 했다는 뜻은 아니다.

`ops/tests/test_portability.py`에는 Windows 전용 PowerShell 인자 전달, 실제 Windows FILETIME/PID 확인과 해당 시험 프로세스 중지 검사가 있다. `.github/workflows/ops-portability.yml`은 ubuntu-24.04/windows-latest에서 이를 실행하는 **수동 workflow_dispatch**다. 여기서 GitHub에 업로드하거나 실행하지 않았다. Windows 전용 skip를 Windows 통과로 세지 않는다.

현재 소스를 Windows에서도 인계하려면 `.\ops\run.ps1 snapshot --apply`, Ubuntu에서는 `bash ops/run.sh snapshot --apply`를 사용한다. cloud server 모듈 없이 실제 소스와 문서를 내보내며, 대상 checkout이 다른 설치 패키지의 설정을 잘못 요약하지 않도록 경로를 확인한다.

기존 cloud pipeline 검증은 Linux 전용이다. 공통 client 진입점에서 fcntl이나 Linux 서비스 모듈을 미리 import하지 않는 것도 검사한다. 새 client 설정은 소스 인계 ZIP에 포함하지 않고, 개인키 파일은 읽어 복사하거나 묶지 않는다. wrapper 소스와 예시 설정·이 문서는 인계 ZIP에 포함한다.

공식 참고:

- [OpenSSH forwarding 문법](https://man.openbsd.org/ssh.1)
- [Windows OpenSSH 개요](https://learn.microsoft.com/en-us/windows-server/administration/openssh/openssh-overview)
- [WSL 기본 명령](https://learn.microsoft.com/en-us/windows/wsl/basic-commands)
- [Python venv의 플랫폼별 구조·재생성](https://docs.python.org/3/library/venv.html)
