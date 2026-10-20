# Windows 로그 추적 오류 수정 — 0.16.30

> 이전 패치의 변경 원인과 당시 적용·검증 기록이다. 최신 운영·화면·교체 절차는 [문서 안내](README.md)를 먼저 참고한다.

## 원인과 수정

`test_follow_waits_for_creation_and_follows_appends_and_rotation`은 로그가 생길 때까지 기다리고, 추가된 줄을 읽고, 파일 이름을 바꾼 뒤 새 로그를 읽는 검사다. 0.16.29의 조회 코드는 일반 읽기 핸들을 계속 열어 두었다. Windows에서는 이 핸들이 이름 변경에 필요한 삭제 공유를 허용하지 않아 `path.rename()`이 `PermissionError: [WinError 32]`로 실패했다. 실제 `manager-logs --follow`와 `agent-logs --follow`도 같은 코드를 사용했다.

0.16.30은 Windows에서 `CreateFileW`로 읽기 전용 핸들을 열면서 `FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE`를 지정한다. 조회 중인 파일의 기록·이름 변경을 허용하고, 교체 뒤 같은 경로의 새 로그를 추적한다. 기존 로그를 생성하거나 비우지 않으며 핸들·스트림 생성 실패와 `Ctrl+C` 종료 때 자원을 정리한다. Linux는 기존 파일 열기를 사용한다.

참고: [Microsoft CreateFileW의 공유 모드](https://learn.microsoft.com/en-us/windows/win32/api/fileapi/nf-fileapi-createfilew), [CRT 파일 핸들 소유권](https://learn.microsoft.com/en-us/cpp/c-runtime-library/reference/open-osfhandle?view=msvc-170).

## 백그라운드 상태 출력

`[manager] 실행 중인 프로세스 없음`은 상태 조회가 현재 등록된 작업을 찾지 못했다는 뜻이다. `이전 PID 파일: ... (현재 실행 중인 ... 아님)`은 예전 실행의 PID 기록을 알리는 안내다. 이 표시는 로그 회귀 테스트의 WinError 32와 별개이며, 이 오류를 고치기 위해 PID 파일을 지울 필요는 없다.

## 적용과 확인

진행 중인 작업이 끝난 뒤 해당 작업을 중지하고, 기존 프로젝트 경로에 새 ZIP의 코드를 덮어쓴다. `.env`, `data/`, `logs/`, 백업과 기존 DB를 보존한다. 이 패치는 의존성과 DB 스키마를 바꾸지 않으므로 설치·DB 초기화·재수집은 필요 없다. 이미 열린 로그 조회 창은 `Ctrl+C`로 닫고 다시 실행한다.

프로젝트 폴더의 활성 가상환경에서 다음을 실행한다. PowerShell과 Bash 명령은 같다.

```bash
python -c "import progcons; print(progcons.__version__)"
python -m pytest -q tests/test_runtime_logs.py
python -m pytest -q
```

버전은 `0.16.30`이어야 한다. 로그 추적 검사 9개가 통과하는지 확인한다. 전체 테스트의 실행 개수와 선택적 건너뛰기 수는 설치된 기능과 운영체제에 따라 달라질 수 있다.

```bash
python -m progcons.cli manager-logs --follow
python -m progcons.cli agent-logs international --follow
```

검증 환경은 Linux이며 Windows API 호출은 테스트 대역으로 확인했다. Windows에서 실행할 때는 회전 검사 두 개가 실제 Windows 공유 핸들을 사용하도록 구성했다. 이번 작업에서 Windows 실기기 검증은 수행하지 않았다. 전체 결과는 [검증 기록](CATEGORY_AGENTS_VALIDATION.md)에 있다.
