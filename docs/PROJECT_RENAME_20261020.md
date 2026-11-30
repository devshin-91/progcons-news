# Prog & Cons / progcons-news 이름 변경

기준: GitHub 커밋 `7ac62d61f68b1bba1181509ce852aeaa02b97673`의 실제 소스.
Python/애플리케이션 버전 0.16.65, 프론트엔드 버전 0.3.0 및 의존성 버전은 유지한다.
브랜드 변경 이력은 Git 커밋으로 구분한다.

| 용도 | 이름 |
| --- | --- |
| 서비스 브랜드 | Prog & Cons |
| GitHub 저장소 | https://github.com/devshin-91/progcons-news |
| Python 배포 패키지 | progcons-news |
| Python import / CLI | progcons / progcons |
| 운영 폴더 목표 | /home/<user>/progcons-news |
| 개발 작업 폴더 | /home/<user>/progcons-dev |

React 상단 로고·하단 로고·탭 제목, Streamlit 제목·브랜드 링크, API 제목, CLI 설명을
통일했다. HTML/JSX에서 `&amp;`로 인코딩하고 접근성 이름에는 `Prog & Cons 홈`을 사용한다.
기존 북마크, API 경로, DB 이름, 캐시 키, 환경변수 이름, 서비스 계정은 그대로 사용할 수 있다.

## 소스와 개발 환경

배포 ZIP의 `progcons-news/`에는 갱신된 전체 추적 소스가 있다. 운영 디렉터리에 전체를
덮어쓰는 용도가 아니다. `tools/apply.py`는 검토된 변경 파일만 기존 개발 체크아웃에 적용한다.
파일별 이전/이후 SHA-256을 검사하며, 알 수 없는 로컬 수정은 첫 쓰기 전에 차단한다.
기존 파일은 inode·권한·ACL을 유지하는 방식으로 기록한다. `.env`, data, logs, venv,
node_modules, 생성된 프론트엔드와 호스트 설정은 패치 대상에 들어 있지 않다.

개발 venv에서는 배포 패키지 이름 변경 후 `python -m pip uninstall -y progcons-news-poc`와
`python -m pip install --no-deps -e .`를 실행한다. import 이름은 `progcons`이다.
CI의 constraints 파일을 다시 캡처하거나 의존성을 업그레이드할 필요는 없다.
`uv.lock`에서는 프로젝트 자신의 이름만 바꾸고 해상된 의존성을 유지했다.

전체 회귀 검사 중 기존 `test_two_analysis_slots_refill_without_a_pair_barrier`에서
0.9초 수면 안에 세 번째 작업이 시작된다는 가정이 실행 부하에 따라 실패했다.
첫 작업이 세 번째 작업의 시작 신호를 기다리도록 테스트 worker를 수정했다.
슬롯 즉시 보충·동시 실행 상한·첫 작업 실패 시 후속 작업 완료 검사는 유지하며,
실제 category_agents.py나 스케줄러 동작은 변경하지 않았다.

백그라운드 프로세스 테스트에서도 자식 PID 파일이 생성된 직후 아직 내용이 비어 있는
순간을 읽는 경쟁 조건이 발견됐다. 테스트용 worker가 로그를 먼저 flush하고 PID를
임시 파일에 완성한 뒤 rename으로 준비 완료를 알리도록 수정했다. 운영 background.sh는
변경하지 않았다.

## 기존 운영 호스트 이전 순서

이 변경에는 `pyproject.toml` 보호 해시 변경이 있으므로 기존의 app-only CD로 바로 배포하면
차단되는 것이 정상이다. 보호 검사를 지우거나 기존 `current.json`을 삭제해서 우회하지 않는다.

1. 개발 체크아웃에 패치를 적용하고 새 이름의 저장소에서 CI를 통과시킨다.
2. `deploy/rename/host_audit.py --owner <user>`을 sudo로 실행해 읽기 전용 JSON 보고서를 만든다.
   Docker 환경변수·`.env` 값·프로세스 인수·토큰은 출력하지 않는다.
3. 실제 systemd unit/drop-in, venv, Compose 프로젝트명·config_files·bind mount,
   PostgreSQL 볼륨과 방화벽이 참조하는 컨테이너·네트워크를 보고 이전·원복 명령을 확정한다.
4. 실행 중인 수집·분석과 미래 예약 실행을 중지하고, runner가 배포 작업을 새로 받지 않도록
   유지보수 구간을 잡는다. maintenance JSON 자체가 스케줄러를 멈추는 기능은 아니다.
5. 현재 unit·CD 설정·state·ACL·해당 경로를 쓰는 로컬 설정과 이전 venv를 백업한다.
   새 venv 재생성에 필요한 동일 버전 의존성을 미리 확보해 API 중단 시간을 줄인다.
6. API를 중지한 뒤 같은 파일시스템에서 폴더를 이전한다. venv는 새 절대 경로에서 재생성한다.
   단순히 activate 파일이나 console script 일부만 문자열 치환해서 이전하지 않는다.
7. systemd의 WorkingDirectory·ExecStart·PROGCONS_PROJECT_ROOT 및 관련 drop-in 경로,
   CD의 project 경로, 실제 경로를 포함한 로컬 설정을 백업 후 갱신한다.
   검토한 새 `deploy/cicd/cicd.py`도 root 소유 `/opt/progcons-cicd/cicd.py`에 설치한다.
8. 기존 Compose 프로젝트·네트워크·DB 볼륨 식별자를 고정한다. 폴더명 변경만으로 Docker
   리소스의 이름이 함께 바뀌는 것은 아니다. 실제 overlay 목록 그대로 Nginx만 재생성해
   새 bind mount 경로를 연결한다. DB/Redis 컨테이너와 볼륨은 이전 대상이 아니다.
9. 새 CI 산출물과 소스 변경의 해시를 대조하고 원래 보안 fixture를 보존한다. 새 venv의
   progcons import 원점과 lock 버전을 검사하고 API·Nginx·실제 제공 HTML을 검사한다.
10. 새 release의 보호 해시와 실제 파일을 검증한 결과로 CD 기준 상태를 명시적으로 이전한다.
    이전 상태·저널은 보관한다. 이름 변경 이전 트랜잭션의 rollback은 새 배포 기준과 일치하지
    않아 차단될 수 있다. 호스트 경로 이전의 원복은 별도 이전 백업을 사용한다.
11. 새 호스트 설정으로 CD plan을 확인하고 runner·예약 작업을 복귀시킨다.

이 패키지는 1·2단계를 실행할 수 있도록 준비했다. 실제 호스트 JSON이 아직 제공되지 않아
3단계 이후의 자동 이동 명령은 포함하지 않았다. 소스 테스트로 systemd·Docker·ACL의
실제 호스트 이전까지 성공했다고 판단하지 않는다.

## 예전 이름이 남는 곳

과거 측정 결과·개발 이력·ZIP 파일 이름은 원본을 식별하는 증거라서 보존한다.
세 개의 과거 업데이트 스크립트는 `progcons-news/`와 `progcons-news-poc/`를 모두 읽고,
둘 다 포함한 모호한 ZIP은 쓰기 전에 거부한다. 동일 버전이면서 다른 파일을 덮어쓰는
기존 금지 규칙은 유지했다. 예전 업데이트 도구로 이 브랜드 패치를 덮어쓰지 않는다.

서버 서비스 이름 `progcons-api.service`, 서비스 계정 `progcons-web`, CD state 디렉터리,
러너 이름 `progcons-wsl32`는 프로젝트 폴더 경로와 별개인 운영 식별자다.
터미널 바로가기는 새 안내에서 `news`를 사용한다. 실제 `.bashrc`나 `poc.sh`의 기존 설정은
개별 경로 점검 후 변경하며, 이 소스 패치가 사용자 홈 설정을 자동 덮어쓰지는 않는다.

## 공식 근거

- Python venv의 절대 shebang 및 폴더 이전 시 재생성 안내:
  https://docs.python.org/3.12/library/venv.html#how-venvs-work
- Compose 프로젝트 이름 결정 순서와 디렉터리 이름의 관계:
  https://docs.docker.com/compose/how-tos/project-name/
