# ProgCons v20: 통합 실행 컨트롤러

시작·중지·재시작을 `progcons.cli control`에 통합했다. 개별 파일도 동일한 구현을 호출한다. v17~v19 수정과 grace 설정을 포함한 누적 패치이며 추가 pip 패키지는 필요하지 않다. 실제 Oracle 서비스 제어와 실제 공급자 요청은 이 배포본을 만든 환경에서 실행하지 않았다.

## 설치

기존 프로젝트의 가상환경을 활성화한 상태에서 ZIP이 있는 폴더에서 실행한다.

```bash
unzip progcons-provider-fix-v20.zip -d /home/ubuntu/progcons-provider-fix-v20
python /home/ubuntu/progcons-provider-fix-v20/deploy/scripts/apply_provider_v20.py --cycle 4 --apply
```

기본 프로젝트 경로는 `/home/ubuntu/progcons-news-cloud`다. 다른 경로는 적용 명령에 `--root 경로`를 지정한다. 적용 중 로컬 작업 서비스를 정지하고 파일·라우팅 상태·설정을 백업한다. 오류가 나면 단계별 적용 보고서를 남기고 중단한다. 이 예시는 설치 후 자동으로 새 수집을 시작하지 않는다. 아래 컨트롤러로 시작한다.

`--cycle 4`는 기존 #4 복구 대상을 지정하는 옵션이다. 새 Manager 회차 번호를 강제로 4로 만드는 옵션이 아니다. 이전 완료 결과와 대기 중 요청을 보존한다. 설치 스크립트와 컨트롤러는 활성화된 가상환경의 Python을 사용한다. 다른 체크아웃의 Python으로 설치하려 하면 서비스 중지 전에 거절한다.

## 기본 명령

프로젝트 폴더에서 실행한다.

```bash
python -m progcons.cli control start
python -m progcons.cli control start --run-now
python -m progcons.cli control stop
python -m progcons.cli control restart
python -m progcons.cli control restart --run-now
python -m progcons.cli control status
python -m progcons.cli control status --cycle 4 --json
python -m progcons.cli control logs --lines 100 --follow
```

| 명령 | 동작 |
|---|---|
| `start` | 정규 예약과 Batch 회수를 수행하는 백그라운드 systemd 서비스 시작. 이미 켜져 있으면 유지 |
| `start --run-now` | 같은 서비스에 현재 시간 구간의 즉시 실행 요청 추가. 별도 스케줄러를 만들지 않음 |
| `stop` | 서비스·타이머·식별 가능한 수동 CLI 워커와 Agent 자식 종료 확인 |
| `restart` | 중지 성공 확인 후 시작. 중지에 실패하면 시작하지 않음 |
| `restart --run-now` | 재시작 후 현재 구간의 즉시 실행 요청 추가 |
| `status` | 실제 서비스 PID, 식별한 로컬 워커, 최근 제어 요청, 회차별 분석·편집 상태 조회 |
| `logs --follow` | 스케줄러 서비스 로그 실시간 조회. 로그 조회를 중단해도 워커는 계속 실행 |

`--run-now`도 이미 등록된 같은 구간을 강제로 다시 수집하지 않는다. 중복 요청은 기존 Manager 구간 식별자와 잠금으로 차단한다. 과거 회차의 실패 작업을 전부 재시도하는 명령도 아니다.

예를 들어 03시 회차가 이미 등록돼 있으면 요청 결과가 `skipped`일 수 있다. 이때 기존 분석은 Batch 복구 스케줄러가 계속 이어간다. 현재 회차가 없으면 정상적으로 새 Manager를 등록한다. 03·09·15·21시 정규 예약은 유지한다.

## 옵션

```bash
python -m progcons.cli control --help
python -m progcons.cli control start --help
python -m progcons.cli control stop --help
```

- `--root 경로`: 다른 프로젝트 경로. 활성 Python이 그 프로젝트를 가리키는지도 확인한다.
- `--run-now`: `start`, `restart`에서 현재 시간 구간 실행 요청.
- `--wait-seconds 60`: `stop`, `restart`의 로컬 워커 종료 대기. 1~60초.
- `--cycle 번호`: `status`에서 해당 회차만 조회. 최근 세 회차 범위 밖이면 조회 기록 없음으로 표시한다.
- `--json`: 시작·중지·재시작·상태 결과를 JSON으로 출력. 하위 명령의 상세 출력은 별도 로그로 보존해 JSON과 섞이지 않게 한다.
- `--lines 100`, `--follow` 또는 `-f`: 서비스 로그 조회 옵션.

## 파일 실행 방식

아래 파일들은 `progcons.pipeline_control`의 공통 구현을 호출하는 얇은 진입점이다.

```bash
python deploy/scripts/start.py --run-now
python deploy/scripts/stop.py
python deploy/scripts/restart.py --run-now
python deploy/scripts/controller.py status --cycle 4 --json
python deploy/scripts/controller.py restart --run-now
```

이전 `start_news_now.py`로 실행한 수동 스케줄러가 남아 있으면 `start`는 조용히 추가 실행하지 않고 거절한다. `restart`는 기존 수동 스케줄러도 종료한 뒤 관리 서비스로 전환한다. 임의의 Python stdin으로 실행한 복구 루프는 CLI 토큰으로 식별할 수 없으므로 해당 터미널에서 Ctrl+C로 먼저 종료해야 한다.

컨트롤러 명령 자체에 sudo를 붙일 필요는 없다. 서비스 제어 단계에서 필요한 명령만 sudo로 실행한다. 백그라운드 서비스이므로 시작 명령이 반환된 뒤 터미널을 닫아도 계속 실행된다. API·웹·DB·Redis·인증서 서비스는 중지 대상에 포함하지 않는다.

## 즉시 실행 요청과 상태 해석

`start --run-now`는 즉시 수집 완료를 뜻하지 않는다. 요청을 저장한 뒤 관리 스케줄러가 약 2초 간격으로 확인한다.

- `queued`: 요청을 받음.
- `running`: 관리 스케줄러가 요청을 처리 중.
- `manager_finished`: Manager 실행 단계 종료. 전체 분석 완료와 별도.
- `skipped`: 같은 구간이 이미 등록됐거나 실행 조건에 의해 시작하지 않음.
- `expired`: 5분 요청 유효기간 또는 대상 구간을 지나 실행하지 않음.
- `failed`: 실행 중 예외 발생. 예외 종류만 저장하고 무조건 재실행하지 않음.
- `cancelled_by_stop`: 중지 과정에서 실행되지 않은 로컬 제어 요청을 닫음.

같은 구간에 아직 처리 중인 요청이 있으면 그 요청 ID를 재사용한다. 스케줄러는 요청 파일을 원자적으로 가져가 한 번만 소비한다. 작업 잠금을 기다린 뒤에도 구간과 유효기간을 다시 확인하므로 늦어진 요청이 다음 구간의 새 작업을 뜻하지 않게 한다. 불명확하게 중단된 요청을 자동 재발행하지 않는다.

`status`는 Manager의 과거 `completed` 표시만 보고 전체 완료라고 판정하지 않는다. 분석 준비/대기/실패, 편집 작업 수, 전체 경과, 전체 종료 여부를 따로 출력한다. `--cycle 4`와 새 회차 번호를 각각 조회해 서로 구분할 수 있다. 출력의 과거 Manager 오류는 복구 이후에도 역사 기록으로 유지한다.

## 중지·재시작과 결과 보존

- 원격 Batch를 취소하거나 이미 저장한 결과를 삭제하지 않는다.
- 정지 확인 뒤 시작할 때 기존 `recover_stopped_analysis.py`를 사용해 실행 중이던 로컬 분석을 대기 상태로 돌리고 재개 의도를 기록한다.
- 실패 작업 전체를 다시 시도하지 않고, 완료 결과·원격 요청 키·불명확한 유료 호출 결과 보호 정책을 유지한다.
- 복수의 컨트롤러 명령은 프로젝트별 파일 잠금으로 동시에 실행되지 않는다.
- `start`는 기존 활성 서비스를 재시작하지 않는다. 수동 워커가 있으면 `restart`로 전환하도록 안내한다.
- 단순히 과거 Batch가 남았다는 이유로 새 구간을 완전히 격리하는 모드는 아니다. 이전 요청은 보존되고 기존 정책대로 회수·재개된다.

## 보고서와 복원

- `logs/pipeline-control/*.receipt`: 즉시 실행 요청의 상태·회차 결과.
- `logs/pipeline-control/last-operation.log`: 컨트롤러 하위 명령의 상세 출력.
- `logs/worker-pause/<시각>/report.json`: 중지 확인, 남은 워커·유닛 상태.
- `logs/provider-v20/<시각>/apply-report.json`: 설치 단계별 결과와 라우팅 백업.
- `logs/provider-v19/<시각>/worker-before.env`: 공통 grace 설정 스크립트가 저장한 원본. 자격 증명이 있으므로 업로드하지 않는다.
- `logs/provider-patch/<시각>/install.json`: 파일 백업과 복원 목록.

코드 복원은 기존 `install_provider_patch.py --restore`를 사용한다. worker 설정 복원과 DB 복원은 자동 수행하지 않는다. 자세한 grace·#4 복구 원리는 포함된 v18·v19 설명서를 참고한다.

## 검증

컨트롤러 상태 전이, 활성 Python 재사용, 중복 시작/요청 방지, 중지 실패 시 재시작 차단, 요청 소비·기한 검증, CLI 옵션, 공통 래퍼 위임, 스케줄러 및 기존 복구 회귀 검증을 수행한다. 실제 통과 수와 설치·복원 검증은 `docs/validation/provider-v20/VALIDATION.json`에 기록한다. 기존 전체 회귀의 기준 소스 한계와 13개 알려진 실패는 이전 버전의 검증 자료에 보존돼 있으며, v20에서 전체 서비스 무오류를 확인했다는 뜻은 아니다.
