# Ubuntu·Windows 백그라운드 작업과 예약 실행

> 2026-10-20: SEC 보안 패치 및 systemd/CD가 적용된 기존 호스트의 이름 변경은 [전용 이전 안내](PROJECT_RENAME_20261020.md)를 따른다. 아래 일반 설치·교체 절차를 해당 호스트에 그대로 실행하지 않는다.
> 2026-10-06 / 0.16.46: 기본 운영 주기는 6시간(KST 00·06·12·18시)입니다. 아래의 3시간 설명은 `MANAGER_CYCLE_HOURS=3`을 명시한 기존 운영에 해당합니다. 최신 적용·실패 복구·페이지 진단은 [안내](READER_LOADING_AND_CREDIT_RECOVERY.md)를 따릅니다.

> `.env.example`의 `RIGHTS_PROFILE=research`는 기존 비공개 수집·분석을 실행합니다. 외부 공개 전에는 [출처별 이용 조건](PORTFOLIO_RIGHTS.md)과 [임시 데이터 보관 정책](DATA_RETENTION.md)을 확인하세요. 가상 데모는 `RIGHTS_PROFILE=portfolio`입니다.


`pipeline`, `prepare-feed`, `schedule`, 1회 Manager, 연구 분석, API와 UI를 SSH 세션과 분리해 실행할 때 사용한다.
API·UI도 호스트 Python 프로세스입니다. Nginx 연결은 [README의 Nginx 실행](../README_OPERATIONS.md#한-서버에서-시작하기)을 따릅니다.
프로젝트 루트에서 해당 운영체제의 가상환경을 활성화한 뒤 실행한다.
Ubuntu는 `/proc`, Bash, `flock`, `nohup`, `setsid`, `tail`을 사용하고 Windows PowerShell은
Windows 프로세스 API와 작업 스케줄러를 사용한다. 폴더 이동과 가상환경 활성화는
[`poc` 터미널 바로가기](TERMINAL_SHORTCUTS.md)를 참고한다.

```bash
cd /home/ubuntu/progcons-news
source venv/bin/activate
python -m progcons.cli db-info
python -m progcons.cli background status all
```

새 코드를 배포했는데 `background` 명령이 없다면 활성화한 가상환경에서
`python -m pip install -e ".[ui,api,embedding,browser]"`를 다시 실행한다.
Windows에서는 `venv\Scripts\Activate.ps1` 또는 `.venv\Scripts\Activate.ps1`을
실제 환경에 맞게 실행한다. 아래 `python -m ...` 명령은 PowerShell에서도 같다.

## 명령 형식

```text
python -m progcons.cli background start  <작업> [해당 작업의 옵션...]
python -m progcons.cli background status <작업|all>
python -m progcons.cli background logs   <작업>
python -m progcons.cli background stop   <작업> [--pid PID]
python -m progcons.cli background restart <api|ui>
```

`<작업>`에는 `pipeline`, `prepare-feed`, `schedule`, `manager`, `research`, `api`, `ui` 중 하나를 넣는다.
`manager`는 현재 3시간 회차의 `manager-run`을 한 번 실행하고 종료한다. 정기 Manager 운영은 `schedule`을 사용한다.
`research`는 Python CLI의 `analyze-research`를 실행한다. `analyze-research`를
작업 이름으로 넣어도 같은 `research` 작업과 로그로 취급한다.
`all`은 `status`에서만 사용한다. `restart`는 실행 중인 API/UI가 정확히 한 개일 때만
종료를 기다린 뒤 **기존 실행 옵션을 그대로 사용해** 다시 시작한다. API의 `--root-path /api`도
유지된다. 프로세스가 없으면 `start`를 사용하고, 호스트·포트 등의 실행 옵션을 바꾸려면
`stop` 후 새 옵션으로 `start`한다. `restart`는 `pipeline`·`prepare-feed`·`schedule`·`manager`·`research`를
받지 않는다. `start` 뒤 옵션은 공통 스크립트가 해석하지
않고 해당 실행 명령에 그대로 전달한다. 작업별 옵션은 다음 명령으로 확인한다.

```bash
python -m progcons.cli pipeline --help
python -m progcons.cli prepare-feed --help
python -m progcons.cli schedule --help
python -m progcons.cli manager-run --help
python -m progcons.cli analyze-research --help
python -m uvicorn --help
python -m streamlit run --help
```

| 작업 | 실행 방식 | 예시로 전달할 수 있는 옵션 |
| --- | --- | --- |
| `pipeline` | 수집 → 이슈 탐지 → 선택적 분석·게시 후 종료 | `--top-k 10 --limit 5 --no-analyze`, `--analyze`, `--method tfidf`, `--force`, `--no-progress` |
| `prepare-feed` | 기존 최신 이슈 snapshot을 분석·게시한 뒤 종료 | `--limit 5`, `--force`, `--no-progress` |
| `schedule` | 예약 시각까지 대기하며 반복 | `--run-now`, `--no-progress` |
| `manager` | 7개 분야 작업과 주요 이슈 편집을 현재 회차에 1회 실행한 뒤 종료 | `--no-progress` |
| `research` | `analyze-research`를 1회 실행한 뒤 종료 | `--limit 5`, `--force`, `--no-progress` |
| `api` | FastAPI를 계속 실행 (기본 `127.0.0.1:8000`) | `--host 127.0.0.1 --port 8000` |
| `ui` | Streamlit을 계속 실행 (기본 `127.0.0.1:8501`) | `--server.address=127.0.0.1 --server.port=8501` |

`--limit`처럼 값이 필요한 옵션도 `start <작업>` 뒤에 붙인다. 예를 들어
`background start pipeline --top-k 10 --limit 5`는 포그라운드 명령
`python -m progcons.cli pipeline --top-k 10 --limit 5`와 같은 작업을 실행한다.

## 실행 예시

아래 네 명령은 **각각 별도의 운영 예시**다. 필요한 작업만 선택한다.
`AUTO_ANALYZE_TOPICS=false`일 때 `pipeline`은 기본적으로 분석·게시를 하지 않는다.
`--analyze`를 붙이면 GPT 분석·게시를 실행하므로 API 호출 비용이 발생한다.
`prepare-feed`도 GPT 분석·게시 작업이다.
`research`도 GPT를 사용하며 연구 코호트의 적격 family를 분석한다.
연구 실행 전 `.env`의 `RESEARCH_JUDGE_PROMPT_VERSION=research-comment-judgement-v2`와
`RESEARCH_METRIC_VERSION=division-severity-v4`를 확인한다. 새 judge는 댓글이 달린
기사 본문 일부 또는 요약을 읽으므로 이전 댓글 전용 판정보다 입력 토큰이 늘 수 있다.
진행·복합 점수·기사 이탈 성분은 `research-status`, `research-report`에서 확인한다.

```bash
# 수집과 이슈 탐지만 1회 실행
python -m progcons.cli background start pipeline --top-k 10 --no-analyze

# 이미 탐지한 이슈를 최대 5개 분석·게시
python -m progcons.cli background start prepare-feed --limit 5 --progress

# 즉시 Manager 전체 주기를 수행한 후 정기 예약도 계속 수행
python -m progcons.cli background start schedule --run-now

# 연구용 family 최대 5개 분석
python -m progcons.cli background start research --limit 5 --progress
```

`start`는 작업을 시작하고 곧바로 PID와 로그 경로를 출력한다. 실제 작업의 성공 여부는
로그에서 확인한다. `pipeline`, `prepare-feed`, `manager`, `research`는 완료 후 프로세스가 사라지는 것이
정상이다. `schedule`, `api`, `ui`는 계속 실행된다. 동일한 프로젝트 폴더에서 같은 작업이 이미
실행 중이면 중복 시작을 거부한다. 서로 다른 이름의 작업은 동시에 시작할 수 있지만,
스케줄러의 분석과 수동 `prepare-feed`를 겹치지 않게 한다. 수동 `pipeline`을
실행하기 전에는 스케줄러를 중지한다.
연구 분석은 공개 게시 작업과 별도 DB worker lock을 사용하지만, 동시에 돌리면
DB·API 사용량이 늘어난다. 수집만 하는 `pipeline --no-analyze`와 병행할 때도
서버 자원과 로그를 확인한다.

## 브리핑과 3시간 예약 일정

`FEED_TIMEZONE=Asia/Seoul`, `MANAGER_CYCLE_HOURS=3` 기준 00·03·06·09·12·15·18·21시에 회차를 예약한다. 기본 수집은 최대 두 분야 병렬, 모든 수집 종료 후 분석은 rolling_two로 두 슬롯을 유지하고 완료 보고 시 다음 분야를 투입한다. 공통 API 동시 상한 2와 키 전체 TPM/RPM을 공유한다. family 한 번 등록·모든 메뉴 브리핑은 Manager가 맡는다. 예약 시작 지연은 300초까지 허용한다. 실제 Manager 시작부터 전체 165분 예산을 적용하고 구간 끝 제한·가중 배분은 제거했다. 늦게 시작한 회차가 다음 예약을 넘겨도 중복 실행하지 않는다. [시간 제한·병렬 적용·복구](CYCLE15_16_PARALLEL_ANALYSIS.md)를 참고한다. 연구 예약은 별도다.

| 주요 브리핑 | 한국시간 범위 | 공개 시각 |
| --- | --- | --- |
| ✦ 새벽 | 00:00 이상~06:00 미만 | 전날 21–00시 결과는 00시부터, 00–03시는 완료 즉시 |
| ☀ 아침 | 06:00 이상~12:00 미만 | 03–06시 결과는 06시부터, 06–09시는 완료 즉시 |
| ◷ 오후 | 12:00 이상~18:00 미만 | 09–12시 결과는 12시부터, 12–15시는 완료 즉시 |
| ☾ 저녁 | 18:00 이상~다음 날 00:00 미만 | 15–18시 결과는 18시부터, 18–21시는 완료 즉시 |

Manager는 최근 연속성과 전 분야 중요도를 비교하여 주요 Top5를 저장한다. 각 분야 글은 Agent READY 확정 직후 해당 날짜 전체 목록에 최신순으로 누적한다. 시간대 아이콘은 주요 메뉴에만 있고, 분야는 Manager가 해당 분야 완료 후 실시간 브리핑을 갱신한다. 늦은 주요 결과는 실제 완료 시각부터 공개한다. 상세 보고서는 `/admin`에서 60초, 실행 중 상태는 5초 갱신하며 열린 보고서를 유지한다. [시간표와 게시 예시](LIVE_BRIEFING_UPDATE.md)를 참고한다.

`AUTO_ANALYZE_TOPICS`는 수동 `pipeline`의 기본 동작이며 예약 주기의 분석은 명시적으로 실행한다. `--run-now`는 현재 한 주기를 즉시 실행하며 이후 정규 3시간 시각을 바꾸지 않는다. 코드·설정 교체 후에는 실행 프로세스를 다시 시작해야 한다.

```bash
python -m progcons.cli background stop schedule
python -m progcons.cli background start schedule
python -m progcons.cli background status schedule
python -m progcons.cli background logs schedule
```

즉시 한 주기를 수행하려면 시작 명령에 `--run-now`를 붙인다. 이미 실행 중인 수동 `prepare-feed`/`pipeline`은 먼저 마친다. [화면·분류 설계](UI_UX_BRIEFING.md)를 함께 참고한다.

## API와 UI 실행

API와 UI를 별개 프로세스로 시작한다. `.[api,ui]` 의존성이 설치되어 있어야 한다.
Compose의 Nginx 컨테이너가 호스트 API·UI에 접속하는 구성에서는 두 앱을
`0.0.0.0`에 바인딩한다. Nginx 없이 같은 PC에서 직접 사용할 경우에는
`127.0.0.1` 바인딩을 사용할 수 있다. 외부 접근 범위는 방화벽·보안 그룹으로 제한한다.
UI가 API를 호출하도록 `.env`의 `PROGCONS_API_URL=http://127.0.0.1:8000`과
`PROGCONS_UI_FORCE_API=true`를 설정한다.

```bash
python -m progcons.cli background start api --host 0.0.0.0 --root-path /api
python -m progcons.cli background start ui --server.address=0.0.0.0 --server.headless=true
python -m progcons.cli background status all
python -m progcons.cli background logs api
python -m progcons.cli background logs ui
python -m progcons.cli background restart ui
python -m progcons.cli background restart api
python -m progcons.cli background stop ui
python -m progcons.cli background stop api
```

Nginx의 공개 API 주소는 `http://EC2_PUBLIC_IP/api/health`, 문서는
`http://EC2_PUBLIC_IP/api/docs`이다. Nginx가 `/api`를 제거한 뒤 로컬 API로
전달하므로 `--root-path /api`를 지정해야 Swagger의 요청 경로가 맞는다.
Streamlit 서버와 API가 같은 EC2에 있다면 퍼블릭 IP로 화면을 열어도
`PROGCONS_API_URL`은 계속 `http://127.0.0.1:8000`으로 둔다.
보안 그룹에는 Nginx의 80번 포트만 연다. 서버별 규칙과 직접 접속 예시는
[Ubuntu·AWS 배포 가이드](UBUNTU_AWS_DEPLOYMENT.md#ec2-보안-그룹-한-서버-테스트)를 참고한다.

`logs`는 실시간으로 표시하므로 API와 UI 로그는 각각 별도 터미널에서 확인한다.
API의 `--reload`와 `--workers`는 이 명령에서 지원하지 않는다. 두 옵션이 만드는
추가 프로세스를 현재 PID 관리 방식으로 안전하게 종료할 수 없기 때문이다.
새 UI 파일 또는 `.env`를 배포한 뒤에는 `background restart ui`, API 코드·설정을 바꿨다면
`background restart api`를 실행한다. 재시작 뒤 `background status ui`와
`curl -fsS http://127.0.0.1/api/ready`로 실행 상태와 API 연결을 확인한다.
이 명령은 현재 프로젝트 폴더의 프로세스만 대상으로 하며 기존 프로세스가 10초 안에
종료되지 않으면 새 프로세스를 시작하지 않고 오류를 반환한다.
포트가 이미 사용 중이라면 로그의 바인딩 오류를 확인하고 기존 서비스를 중지한다.
재부팅 후 자동 시작이나 장애 후 자동 복구가 필요하면 systemd 서비스를 구성한다.

### 첫 실행 이메일 안내에서 UI가 시작되지 않을 때

포그라운드로 먼저 실행할 필요 없이 처음부터 백그라운드 UI를 시작할 수 있다.
단, Streamlit의 첫 실행 안내가 입력을 요구하지 않도록 `--server.headless=true`를
명시한다. WSL의 데스크톱 환경 감지 등에 따른 기본값에 의존하지 않는다.
[Streamlit 공식 설정](https://docs.streamlit.io/develop/api-reference/configuration/config.toml).

UI 로그의 마지막이 `Welcome to Streamlit!`·`Email:`이고 8501에 연결할 수 없다면
이 안내 단계에서 서버가 시작되지 못했을 수 있다. 시작 명령이 실행됐거나 PID가
있다는 사실만으로 HTTP 서버가 준비됐다고 판단하지 않는다.

Ubuntu Bash에서 (PowerShell에서도 같은 start/stop 명령을 사용할 수 있다):

```bash
python -m progcons.cli background stop ui
python -m progcons.cli background start ui --server.address=0.0.0.0 --server.port=8501 --server.headless=true
python -m progcons.cli background status ui
curl -i --max-time 5 http://127.0.0.1:8501/_stcore/health
```

PowerShell에서는 마지막 확인 명령 대신
`Invoke-RestMethod http://127.0.0.1:8501/_stcore/health`를 사용한다.
시작 직후 아직 준비 중이면 로그를 확인하고 다시 요청한다.
`200 OK`·`ok`가 나오면 nginx 주소를 새로고침한다. 직접 UI는 정상이지만 nginx만
502이면 nginx 업스트림 주소와 컨테이너→호스트 연결을 확인한다.
직접 UI도 연결되지 않는 상태에서 WSL 포트 전달을 추가하는 것은 이 문제의 해결이 아니다.

`restart ui`는 기존 실행 옵션을 유지하므로 이전 명령에 headless 옵션이 없었다면
위처럼 **stop 후 옵션을 붙여 start**한다. 로그는 `background logs ui`로 확인하며
`Ctrl+C`는 로그 보기만 종료한다. headless는 입력 안내·브라우저 자동 열기를 생략하는
옵션이며, 웹 UI·바인딩·포트·인증 설정과 별개다. 텔레메트리 수집 여부도 별도 설정이다.
포그라운드 첫 실행에서는 이메일을 비워 Enter로 진행하거나 같은 headless 옵션을 사용한다.

`prepare-feed`는 후보 선별 결과가 나오기 전에도 설정·DB 연결, 연구 코호트 등록,
기존 게시물 중복 확인, 후보 선별·작업 큐 생성을 순서대로 기록한다. 준비 단계가
30초 이상 걸리면 현재 단계와 경과 시간을 반복 출력한다. 이 메시지는 프로세스가
살아 있다는 뜻이며, DB 작업이 실제로 전진하고 있다는 보장은 아니다.
스케줄러와 `pipeline`은 이슈 탐지 중 연구 family를 이미 등록하므로 게시 준비에서
같은 등록을 다시 실행하지 않는다. 게시 중복 확인도 같은 실행에서 이미 최신화한
family를 재사용한다. 단독 `prepare-feed`는 필요한 등록을 직접 실행한다.
최신 snapshot에 분석할 이슈가 없거나, 저장 댓글 기준을 통과한 이슈가 없거나,
통과한 이슈가 모두 기존 게시 family·활성 Decision Ledger 판정으로 제외되면
`작업 큐 생성 건너뜀`과 사유를 출력한다. 후보 선별이 진행된 경우 최신 이슈,
댓글 통과, family 통합, 기존 게시·판정 제외, 최종 후보 수를 함께 표시한다.
이 경우 GPT를 호출하지 않으며 `prepare-feed` 결과는 `status=skipped`로 정상 종료한다.
`schedule` 로그에도 게시 분석을 건너뛴 사유가 표시된다. DB/API 장애나 예상하지
못한 예외는 계속 `실패`로 표시되므로 두 경우를 구분해서 확인한다.
분석이 끝날 때는 릴리스 최종 상태와 피드 캐시 갱신을 표시한다. **릴리스 처리 완료
후에도** 게시 후 중복 확인·정리, 필요 시 캐시 갱신, 연구 family 동기화를 거친 뒤
최종 결과 JSON을 출력한다. 이 후처리에도 시작·완료와 30초 간격 경과 시간이 나온다.
`--no-progress`를 지정하면 단계 및 경과 시간 메시지는 출력하지 않는다.

```text
  [prepare-feed] 연구 코호트 등록·family 정리 시작
  [prepare-feed] 연구 코호트 등록·family 정리 처리 중 (30초 경과)
  [prepare-feed] 연구 코호트 등록·family 정리 완료 (35초)
  [prepare-feed] 기존 게시물 중복 확인 시작
  ...
  릴리스 처리 완료: 게시=1, 제외=14, 오류=0
  [prepare-feed] 게시 후 중복 확인·정리 시작
  [prepare-feed] 게시 후 중복 확인·정리 처리 중 (30초 경과)
  [prepare-feed] 게시 후 중복 확인·정리 완료 (42초)
  [prepare-feed] 분석 후 연구 family 동기화 시작
```

## 상태, 로그, 종료

```bash
python -m progcons.cli background status all
python -m progcons.cli background status prepare-feed
python -m progcons.cli background logs prepare-feed
python -m progcons.cli background stop prepare-feed
python -m progcons.cli background status research
python -m progcons.cli background logs research
python -m progcons.cli background stop research
python -m progcons.cli background status api
python -m progcons.cli background status ui
```

`status`는 같은 프로젝트 폴더에서 실행 중인 실제 프로세스와 PID를 확인한다.
`logs`는 마지막 100줄을 보여준 뒤 새 로그를 계속 출력한다. 로그 보기 중
`Ctrl+C`는 **로그 화면만** 닫는다. 작업 종료에는 `stop`을 사용한다.

`stop`은 해당 작업의 프로세스가 하나일 때 `SIGTERM`을 보낸다. 같은 작업의
프로세스가 여럿이라면 중지할 PID를 지정해야 한다.

```bash
python -m progcons.cli background status schedule
python -m progcons.cli background stop schedule --pid 12345
python -m progcons.cli background status schedule
```

Ubuntu는 PID 파일의 숫자만 믿지 않고 `/proc`에서 실행 경로와 명령을 대조해
다른 프로젝트 폴더의 작업을 제외한다. Windows는 이 프로젝트에서 시작할 때
기록한 PID·생성 시각·실행 파일·프로젝트 경로를 함께 확인한다. 프로세스가
종료되고 PID가 재사용되면 중지 대상에 포함하지 않는다. Windows의 PID 메타데이터
파일을 삭제한 채 프로세스를 계속 실행하면 해당 작업의 상태를 조회하거나
종료할 수 없으므로 `logs/*.pid.json`을 실행 중에는 보존한다.
`stop` 직후 다시 `status`로 종료 상태를 확인한다.

## 로그 파일과 실행 범위

| 작업 | 공통 로그 | Ubuntu PID | Windows 메타데이터 |
| --- | --- | --- | --- |
| `pipeline` | `logs/pipeline.log` | `logs/pipeline.pid` | `logs/pipeline.pid.json` |
| `prepare-feed` | `logs/prepare-feed.log` | `logs/prepare-feed.pid` | `logs/prepare-feed.pid.json` |
| `schedule` | `logs/schedule.log` | `logs/schedule.pid` | `logs/schedule.pid.json` |
| `manager` | `logs/manager.log` | `logs/manager.pid` | `logs/manager.pid.json` |
| `research` | `logs/research.log` | `logs/research.pid` | `logs/research.pid.json` |
| `api` | `logs/api.log` | `logs/api.pid` | `logs/api.pid.json` |
| `ui` | `logs/ui.log` | `logs/ui.pid` | `logs/ui.pid.json` |

같은 작업을 새로 시작하거나 API/UI를 재시작하면 기존 `.log` 파일을
`logs/archive/<작업>-<UTC시각>-<PID>.log`로 옮긴 뒤 새 로그를 만든다.
Manager·Agent 자체 로그는 실행 출력과 별도로 `logs/manager/events.log`, `logs/agents/<분야>.log`에 누적한다. `manager-logs --follow`, `agent-logs politics --follow`, `--cycle-id`별 조회와 1회 실행 예시는 [Manager·Agent 로그 안내](MANAGER_AGENT_LOGS.md)를 따른다. 자체 로그는 다음 회차가 시작되어도 지우거나 초기화하지 않는다.
새 버전으로 `background start manager/schedule`을 실행한 Ubuntu 프로세스는 독립 그룹에 속하므로 `stop` 시 분야별 자식도 함께 종료한다. 실행 중인 회차를 중단했다면 DB 상태와 다음 회차의 복구 로그를 확인한다.
폴더를 통째로 교체할 때에는 [누적 데이터 보존 안내](UPGRADE_DATA_PRESERVATION.md)에 따라
이전 `logs/`도 별도 보관한다. 종료된 1회 작업의 PID 파일은 남을 수 있으며,
`status`가 이전 PID로 표시한다. `.env`와 활성화된 가상환경 Python은 시작할 때 적용된다.
Ubuntu에서는 SSH 연결을 끊어도 실행은 계속되지만 재부팅 후에는 별도 systemd
설정이 필요하다. Windows에서도 수동 실행만 하면 재부팅 뒤 자동 시작하지 않는다.

## Windows PowerShell: 백그라운드와 작업 스케줄러

Windows에서 새 가상환경에 `.[api,ui]` 의존성을 설치하고 `.env`와 DB 연결을
설정한 뒤 PowerShell에서 실행한다. `poc` 함수가 등록되어 있다면 첫 줄을 `poc`으로
대체할 수 있다. 단일 호스트 Docker 구성의 API/UI가 이미 시작되어 있다면
같은 포트에서 호스트 `api`·`ui`를 추가로 시작하지 않는다.
이미 프롬프트에 `(venv)`처럼 활성화된 가상환경 이름이 표시된다면 아래 활성화
명령은 생략한다. 이 프로젝트의 가상환경 폴더가 `venv`인지 `.venv`인지
`Test-Path .\venv\Scripts\Activate.ps1`과 `Test-Path .\.venv\Scripts\Activate.ps1`로
확인하고 해당 경로만 실행한다.

```powershell
Set-Location 'C:\path\to\actual\project'
. .\venv\Scripts\Activate.ps1  # venv 폴더일 때; 이미 (venv)가 표시된다면 생략
# . .\.venv\Scripts\Activate.ps1  # .venv 폴더일 때만 이 줄을 대신 실행
python -m progcons.cli db-info
python -m progcons.cli background start pipeline --no-analyze --limit 5
python -m progcons.cli background start api --host 0.0.0.0 --root-path /api
python -m progcons.cli background start ui --server.address=0.0.0.0 --server.headless=true
python -m progcons.cli background status all
python -m progcons.cli background logs pipeline
python -m progcons.cli background restart ui
python -m progcons.cli background stop api
```

`logs` 화면의 `Ctrl+C`는 작업을 중지하지 않는다. Windows의 `stop`은 해당
프로세스와 자식 프로세스를 `taskkill /T /F`로 종료한다. `manager`·`schedule`은 실제 종료 확인 뒤 해당 Manager·미완료 Agent를 DB에 `interrupted/stopped`로 기록하고 성공한 READY 게시를 유지한다. `/admin`은 실행 중 상태를 5초마다 확인한다. DB 접속 실패 시 경고와 로그를 확인한다. `restart`는 API/UI만 가능하고
기존 옵션을 유지한다. PowerShell 창을 닫아도 시작한 작업은 백그라운드에서
계속 실행되지만 Windows 로그아웃/절전/재부팅 중에는 실행을 기대할 수 없다.

위의 **일일 예약 시각**은 Windows에서도 기존 APScheduler의 `CronTrigger`와
`FEED_TIMEZONE`을 따른다. 따라서 Windows 작업 스케줄러에는 3시간 예약 주기
분석을 각각 중복 등록하지 않는다. 다음 명령은 현재 사용자의 **다음 로그인 시**
`background start schedule`을 한 번 실행하는 작업을 등록한다. 그 뒤의
3시간 수집·탐지·분석·게시는 Python 스케줄러가 수행한다.

```powershell
python -m progcons.cli windows-task install
python -m progcons.cli windows-task status
python -m progcons.cli background start schedule   # 지금 바로 시작할 경우; 로그인 시 중복 시작 방지
python -m progcons.cli background status schedule
python -m progcons.cli background logs schedule
python -m progcons.cli windows-task remove           # 이후 로그인 자동 시작 해제
python -m progcons.cli background stop schedule      # 현재 실행 중인 작업은 별도로 중지
```

등록 이름은 프로젝트 경로별 `ProgCons-Scheduler-<해시>`이며 작업의 Python 경로와
시작 폴더는 등록 시의 가상환경·프로젝트 경로로 고정된다. 폴더나 가상환경을 옮겼다면
기존 위치에서 `windows-task remove` 후 새 위치에서 `install`을 실행한다.
다른 내용으로 이미 등록된 동일 이름의 작업은 덮어쓰거나 삭제하지 않는다.
로그인된 계정에서 실행하도록 등록하므로 PC가 켜져 있고 해당 계정에 로그인되어
있어야 한다. 예약 실행의 성공 여부는 `windows-task status`의 마지막 작업 결과뿐
아니라 `background status schedule`과 `background logs schedule`로 확인한다.

작업을 시작했는데 곧바로 `status`에 보이지 않으면 해당 작업의 로그를 확인한다.
가상환경 설치 상태, `.env`, `DATABASE_URL`, API 키를 확인하고
`python -m progcons.cli db-info`로 연결 대상을 점검한다. 로그 파일이 없다는
메시지는 그 작업을 아직 시작하지 않았다는 뜻일 수 있다.
