> v18 및 실행 기록 #4 복구는 [PROVIDER_V18.md](PROVIDER_V18.md)를 우선 참고하세요.

> v17 사용 시 적용·선택 복구는 [PROVIDER_V17.md](PROVIDER_V17.md)를 먼저 참고하세요. v17 적용 명령은 `apply_provider_v17.py`입니다.

# Oracle 관리자 설정과 통합 스케줄

대상은 AMD 8GB Ubuntu 호스트, `/home/ubuntu/progcons-news-cloud`, Docker 데이터 서비스,
API Unix 소켓 `/run/progcons-api/api.sock`이다. 토픽 61의 댓글 분석 182개와 실제 게시,
상세 API·홈 피드 반영은 v9 운영 보고서로 확인됐다. 전체 자동 회차 검증은 별도다.

## v12: 진행 가시성·정시 공개·사용자 화면 수정

확인된 코드 원인은 다음과 같다. v11의 하나의 Batch tick은 원격 제출·조회와 긴 분석
재개를 함께 실행했다. 회차 락을 잡은 분석 재개와 21시 예약이 겹치면 예약 수집이 건너뛰어질
수도 있었다. 정시 공개 작업은 캐시만 갱신했고, Manager가 끝난 시점에 만든 주요 이슈 목록에
늦게 게시된 결과를 추가하지 않았다. 스크린샷의 실패 2건은 메시지가 없어 원인 미확정이다.

ZIP을 `/home/ubuntu/progcons-provider-fix-v12.zip`으로 올린 뒤, Ubuntu의 일반 운영자 계정에서:

```bash
python3 -m zipfile -e /home/ubuntu/progcons-provider-fix-v12.zip /home/ubuntu/progcons-provider-fix-v12
cd /home/ubuntu/progcons-news-cloud
venv/bin/python /home/ubuntu/progcons-provider-fix-v12/deploy/scripts/apply_cloud_pipeline_update.py --apply
```

`--apply`를 생략하면 단계 이름만 출력한다. 실행점은 수동 heredoc 없이 다음 파일들을 연결한다.

| 단계 파일 | 역할 |
|---|---|
| `apply_cloud_pipeline_update.py` | 중지 → 사전 보고서 → 설치 → 전용 테이블 준비 → 중단 작업 재개 준비 → 완료 결과 공개 → 상태 저장 → API·스케줄 재시작 |
| `cloud_pipeline_report.py` | 원격 호출 없이 현재 실패 요청·작업·게시 지연·회차 누락 증거 저장 |
| `install_provider_patch.py` | 정지 확인, 파일 체크섬과 백업, 허용 경로만 설치 |
| `upgrade_main_publication.py` | `main_edition_snapshots` 테이블 하나 추가, 기존 API DB 계정에 이 테이블의 SELECT만 부여 |
| `recover_stopped_analysis.py` | 모든 로컬 워커와 두 운영 락이 비어 있을 때만 중단된 running을 queued로, 기존 queued의 재개 의도 저장 |
| `publish_due_main.py` | 이미 공개 시각이 지난 주요 이슈에 준비된 게시 결과만 반영하고 캐시 갱신 |
| `start_cloud_schedule.py` | 관리자 인증 확인 후 통합 스케줄 시작 |

기존 DB 행을 삭제·초기화하지 않는다. 기존 키·모델·무료 확인 플래그·권한 프로필·운영
시각은 변경하지 않는다. 기존 실패 작업은 자동 재시도하지 않고 오류를 보존한다. 진행 중인
원격 Batch를 취소하거나 같은 요청을 유료 직접 호출로 중복 전송하지 않는다.

적용 보고서 `logs/batch-verification/<시각>-apply-cloud-pipeline-update/report.json`에는
설치 전 `before_diagnostics`를 포함한다. 실패 응답이 남아 있으면 원문을 내보내지 않고
현재 스키마로 로컬 검증하여 실패 코드·필드 경로·토큰 사용량을 저장한다. 관련 요청 이벤트와
유료 백업 시도도 함께 기록한다. 이 검증은 공급자를 호출하지 않는다.
단계별 출력은 같은 폴더의 `단계명.log`에 저장한다.
`PASS`는 적용 절차 성공이며 전체 운영 회차 성공을 뜻하지 않는다. 실패 시 후속 단계와
스케줄 재시작은 실행하지 않는다. 파일 복원용 백업은 `logs/provider-patch/<시각>/`이다.
스키마 추가는 재실행 가능하며 파일 복원 시에도 이 테이블과 데이터는 삭제하지 않는다.

통합 스케줄은 다음 작업을 각각 하나씩 등록한다. 단독 Batch 타이머는 계속 꺼둔다.

| 작업 | 기본 간격 | 다른 작업과의 관계 |
|---|---|---|
| Batch 제출·회수 | 60초 | 분석·유료 추론과 분리, 원격 API 자체의 지연은 발생 가능 |
| 분석 재개 | 60초 | 회차 락 사용, 릴리스 순환으로 오래된 분야의 독점 방지 |
| 유료 비상 백업 | 60초 | 기존 장애 조건·모델·일일 한도 유지, 별도 프로세스 간 잠금 |
| 관리자 상태 저장 | 15초 | 분석 대기 중에도 관측값 저장 시도 |
| 완료 결과의 주요 이슈 반영 | 60초 | 수집·분석 락 없이 준비된 게시물만 읽음 |
| 주요 이슈 정시 공개 | 00·06·12·18시 | 고정 6시간 모드, 완료된 결과부터 공개 |

정시 공개 기록을 Manager 실행 기록과 분리했다. Manager가 진행 중이거나 해당 회차
기록이 누락된 경우에도 실제 게시된 분석만으로 최대 5개를 구성한다. 새 추론은 하지 않고
저장된 설명 문장으로 브리핑을 구성한다. 다음 분에 완료된 결과를 추가 반영한다. 준비된
결과가 하나도 없으면 게시물을 만들어내지 않는다. 이후 완료된 Manager의 더 최신 편집은
독자 화면에서 유지하며, 그 뒤 새 게시물이 생기면 다시 업데이트한다.

**무료 우선 + Batch는 전체 작업의 3시간 완료를 보장하지 않는다.** OpenAI Batch의 처리
창은 24시간이며 종합·검증·댓글 같은 의존 단계마다 새 Batch가 필요할 수 있다. 기존 유료
비상 백업은 장애 시 동작하며 단순 지연만으로 자동 전환하지 않는다. 3시간 안의 전체
완료가 필수라면 실제 호출 검증을 거친 유료 경로와 마감·비용 정책을 별도로 결정해야 한다.
공식 근거: <https://developers.openai.com/api/docs/guides/batch>.

대시보드는 최신 회차의 분야별 Agent와 5단계 요청 흐름을 먼저 보여준다. 지난 회차는
펼쳐볼 수 있다. 긴 Batch 카드 목록을 표로 바꾸고, 이력의 요청 건수와 현재 작업을 구분한다.
실패 요청의 원인·토픽·단계를 펼쳐 확인할 수 있다. 전체 상태는 15초, Manager/Agent
실행 기록은 5초 주기로 갱신하며 기존 보고서의 펼침·스크롤 상태를 보존한다.

독자 화면은 `Prog & Cons News`로 통일하고 상단 부제·저장된 분석 배지·사이드바 설명·
하단 중복 브랜드를 제거했다. 컴파일된 `frontend/dist-runtime`도 포함하므로 서버에서
Node나 npm으로 다시 빌드할 필요가 없다. 정적 파일을 교체하며 공개 ingress는 바꾸지 않는다.
브라우저의 강력 새로고침 후 관리자와 독자 화면을 확인한다.

자동 테스트와 TypeScript 빌드로 검증한다. 이 작업 환경에서는 브라우저의 로컬 파일 URL
보안 정책으로 실제 시각 렌더링 검증이 막혀 있다. `build_ui_preview.py`는 실제 화면 코드와
명시적인 가상 데이터로 로컬 검증 HTML을 만들며, 운영 상태를 나타내지 않는다.

## v11: Batch 대기 전환의 진행 로그 오류 수정

운영 로그에서 정상적인 `BatchPending` 처리 후 `topic_done` 출력이 `KeyError: 'index'`로
실패했다. 대기 상태는 DB에 저장됐지만 출력 예외로 해당 tick의 나머지 릴리스 처리가
중단됐다. 기존 테스트는 실제 CLI 출력 콜백 없이 실행해 이 연결 오류를 놓쳤다.

v11은 대기·성공·실패에 같은 진행 이벤트 필드를 전달한다. Batch 대기 시간은 완료 ETA로
계산하지 않고 `완료 시각 미정`으로 표시한다. 출력 함수는 이전의 간소화된 대기 이벤트도
처리한다. 다중 토픽의 대기 저장, 완료 결과 재개, 여러 Batch 단계를 거친 게시 테스트에
실제 CLI 출력 함수를 연결했다. 설치기는 통합 스케줄 서비스의 중지도 확인한다.

v10이 적용된 서버에서 ZIP을 `/home/ubuntu/`로 올린 후:

```bash
sudo systemctl stop progcons-cloud-schedule.service
python3 -m zipfile -e /home/ubuntu/progcons-provider-fix-v11.zip /home/ubuntu/progcons-provider-fix-v11
python3 /home/ubuntu/progcons-provider-fix-v11/deploy/scripts/install_provider_patch.py
cd /home/ubuntu/progcons-news-cloud
sudo venv/bin/python deploy/scripts/start_cloud_schedule.py
sudo journalctl -u progcons-cloud-schedule.service --since "2 minutes ago" -f
```

관리자 비밀번호 설정은 다시 하지 않는다. 설치는 파일 백업·체크섬 검사 후 소스 파일만
변경하며, `.env`, 키, DB, 기존 원격 Batch를 변경하거나 취소하지 않는다. 재시작한 스케줄이
기존 정책에 따라 대기 작업을 재개한다. 중지 순간 처리 중이던 작업은 `running`으로
남을 수 있으므로 관리자 화면에서 확인하고, 원인 확인 없이 강제로 초기화하지 않는다.
파일 백업과 설치 결과는 `logs/provider-patch/<시각>/install.json`에 남는다.

`maximum number of running instances reached (1)`은 앞 tick이 실행 중일 때 중복 tick을
막는 메시지다. 이 수정은 동시 실행 수나 Batch 간격을 늘리지 않는다. 서비스의 `active`는
프로세스 상태이고, 전체 파이프라인 성공은 이후 작업 결과·게시 상태로 별도 확인한다.

## 배포 절차

git clone → venv/의존성 → 전용 DB/API 계정 → 데이터 서비스 → API/HTTPS →
실제 키·모델 호출 검증 → 관리자 비밀번호·접속·상태 표시 → 단일 게시 → 통합 스케줄
순서로 진행한다. 키 존재나 모델 목록만으로 실제 호출 가능을 확정하지 않는다.
`configure_cloud_env.py`의 빈 ADMIN_PASSWORD는 설정 전 접근을 비활성화하기 위한
초기값이다. 관리자 설정까지 완료해야 배포가 끝난다.

## v10 적용 후 관리자 비밀번호 설정

WinSCP로 ZIP을 `/home/ubuntu/`에 올린 뒤:

```bash
python3 -m zipfile -e /home/ubuntu/progcons-provider-fix-v10.zip /home/ubuntu/progcons-provider-fix-v10
python3 /home/ubuntu/progcons-provider-fix-v10/deploy/scripts/install_provider_patch.py
cd /home/ubuntu/progcons-news-cloud
sudo venv/bin/python deploy/scripts/configure_cloud_admin.py --apply
```

새 비밀번호를 12자 이상으로 숨김 입력하고 확인 입력한다. 사용자명은 **admin**이다.
명령행 인자로 비밀번호를 받거나 로그에 출력하지 않는다. 터미널이 없으면 중단한다.
문자 그대로 저장하는 비공개 파일을 사용하므로 `${...}`, 따옴표와 유니코드를 보존한다.

설정 도구는 `.env`, `.env.worker`, 기존 암호 파일을 먼저 백업한다. `.admin-password`를
운영자 소유·progcons-web 그룹·0640으로 만들고 ADMIN_PASSWORD_FILE로 지정한다.
기존 ADMIN_PASSWORD 직접 설정도 호환되지만 이 도구는 빈 값으로 바꾸고 파일을 쓴다.
API 환경 파일은 0640, 워커 환경 파일은 0600을 유지한다. DB URL·LLM 키·모델·권리 설정과
기존 실행 주기는 보존한다. Category Agent 설정 도구로 비밀번호만 설정하려 하지 않는다.
그 도구는 동시성·주기도 함께 변경한다.

워커가 `/run/progcons-status/pipeline.json`에 정리한 상태만 API에 읽기 전용으로 공유한다.
API 계정에는 원본 LLM SQLite나 `.env.worker` 접근 권한을 주지 않는다. 재부팅용 tmpfiles
설정도 설치한다. 기존 SSH 운영자 계정을 progcons-web 보조 그룹에 추가해 새 SSH 연결에서
API 소켓에 접근하게 한다. API 서비스 계정의 그룹 구성은 바꾸지 않는다.

API만 재시작하고 실제 서비스 계정으로 무인증 401, 틀린 비밀번호 401, 정상 비밀번호의
페이지·상태 API 200을 검사한다. 통합 스케줄 서비스는 설치만 하고 시작하지 않는다.
결과와 비공개 백업은 `logs/batch-verification/<시각>-configure-admin/`에 남는다.
실패 시 `configuration_applied`, `error.reason`, `error.child_reason`을 확인한다.
설정 변경 후 검증이 실패할 수도 있으므로 필요하면 API 로그를 확인한다.

```bash
sudo journalctl -u progcons-api.service -n 50 --no-pager
```

## Windows에서 관리자 접속

공개 Nginx의 `/admin`, `/api/admin`은 계속 403이다. 새 포트·공개 관리자 리스너를 열지
않는다. PowerShell에서 개인키 경로를 기존 `.key` 경로로 바꿔 **새 SSH 연결**을 연다.

```powershell
ssh -i "개인키_경로.key" -N -o ExitOnForwardFailure=yes -L 127.0.0.1:18080:/run/progcons-api/api.sock ubuntu@161.33.221.57
```

이 SSH 창을 열어둔 채 `http://127.0.0.1:18080/admin`에 접속하고 admin으로 로그인한다.
원격 구간은 SSH로 암호화되며 로컬 포트는 127.0.0.1에만 바인딩한다. 창을 닫으면 터널도
끝난다. 공식 문법은 <https://man.openbsd.org/ssh.1>의 `-L [bind_address:]port:remote_socket`이다.

대시보드는 현재 DB 작업 상태와 저장된 LLM 상태를 구분한다. Manager가 종료돼도
waiting_batch·원격 Batch는 남아 있을 수 있다. 전체·단계별 요청, Batch 성공/실패 수,
마지막 원격 조회, 공급자 이벤트, 토픽별 단계·오류를 확인할 수 있다. ETA는 추정하지 않는다.
실행 기록은 5초, v12 전체 보고서·Batch 표시는 15초마다 갱신한다. 상태 파일 저장 시각과
원격 조회 시각을 따로 표시하고, 오래된 파일에는 경고를 붙인다. 화면 조회는 공급자를
호출하거나 새 분석을 실행하지 않는다.

## 통합 스케줄

schedule에는 원래 llm-batch-tick interval 작업이 있다. v12에서는 원격 처리와 분석 재개를
독립된 예약 작업으로 나눈다. 단독 CLI는 기존 전체 처리 동작을 유지한다.

| 구성 | 담당 |
|---|---|
| Manager/분야 Agent 주기 | 수집·탐지·무료 우선 분석, 부족한 요청 Batch 대기 |
| 내부 Batch tick | 제출·회수와 기존 유료 비상 백업 정책 처리 |
| 공통 스케줄 락 | 수집·분석 중이면 분석 재개를 다음 tick으로 미룸 |
| 완료 결과 재개 | 기존 결과·캐시 재사용, 후속 분석과 게시 |
| 관리자 상태 저장 | tick 성공·실패·재개 지연 후에도 상태 저장 시도 |

Batch 간격은 LLM_BATCH_POLL_SECONDS(기본 60초)다. 수집·주요 이슈 공개 시각은 현재
`.env.worker` 설정 그대로다. 고정 6시간 모드면 03·09·15·21시 시작, 00·06·12·18시 공개다.
현재 2시간·3시간 설정을 이 패치가 6시간으로 변경하지 않는다.

관리자 접속과 상태 표시 확인 후 전체 운영을 재개하려면:

```bash
sudo venv/bin/python deploy/scripts/start_cloud_schedule.py
sudo journalctl -fu progcons-cloud-schedule.service
```

이 명령은 **실제 운영을 시작**한다. 관리자 인증·다른 워커 중지를 확인하고, 단독 Batch
타이머를 비활성화한 뒤 통합 스케줄을 활성화·시작한다. --run-now는 사용하지 않는다.
기존 나머지 대기 토픽도 내부 Batch 주기부터 재개될 수 있다. 비상 유료 백업 설정은
유지한다. 모든 공급자의 실제 모델 호출·운영 한도 검증을 생략하지 않는다.
단독 progcons-cloud-batch.timer를 동시에 다시 활성화하지 않는다.

중지는 기존 pause_cloud_workers.py로 수행한다. API·데이터·인증서 갱신은 유지한다.
자동 테스트는 공통 실행 순서, 락 대기, 상태 저장, 인증, 화면 갱신을 검증한다.
실제 7개 분야 전체 운영 회차와 외부 브라우저 렌더링 확인은 별도로 수행한다.
# v13: output token limit recovery

v13 is cumulative and includes the v12 independent polling, publication snapshots,
admin layout and reader copy changes. Install v13 directly over the paused v11
checkout; installing v12 first is unnecessary.

The 2026-10-22 incident report proved that two retained comment responses stopped
at their output token limits (3,500 and 6,000 tokens). A generic
`invalid_saved_output` label had hidden that reason. Topic 24 had already recovered;
topic 11 was still failed. The patch preserves the successful topic and its results.

For a proven truncated saved response:

1. Preserve the original response and precise `max_output_tokens` failure.
2. Use one deterministic alternate request key and try the existing eligible free
   model catalogs. Their billing confirmations, limits, cooldowns and timeout
   budgets remain in force.
3. If another free model also truncates, return the precise reason to the existing
   comment splitting path. Completed smaller requests are reused on later resumes.
4. If free alternatives are unavailable, queue the request for the existing paid
   backup worker. It uses the configured Haiku and paid Flash-Lite credentials,
   preflight, once-per-provider reservation and daily request limit. No new Luna
   Batch is created for this same alternate request.
5. If paid alternatives also truncate, retain that reason so comment splitting
   remains possible. A refusal or policy block stops the route; ambiguous paid
   outcomes remain pending and never trigger another paid call.

An output cap is request-specific. It does not open the Luna outage circuit, raise
token limits, or cause all topics to switch providers. Waiting for a remote Batch
alone still does not activate paid backups. This change does not promise that an
entire free-first/Batch cycle completes within three hours.

`deploy/scripts/recover_output_failures.py` is a separate recovery module. It
defaults to a plan and requires all workers stopped. With `--apply`, it requeues
only failed analysis jobs whose Batch failure key identifies a retained response
proving `max_output_tokens`. It preserves request rows, completed analyses, ready
jobs, publication artifacts, attempt counts and unrelated failures. It makes no
provider calls. The integrated updater runs it after installing the fix, before
restarting the scheduler, and saves a private `jobs-before.json` report.

Upload `progcons-provider-fix-v13.zip` to `/home/ubuntu/`, then:

```bash
python3 -m zipfile -e /home/ubuntu/progcons-provider-fix-v13.zip /home/ubuntu/progcons-provider-fix-v13
cd /home/ubuntu/progcons-news-cloud
venv/bin/python /home/ubuntu/progcons-provider-fix-v13/deploy/scripts/apply_cloud_pipeline_update.py
```

The command above only prints the update plan. Adding `--apply` installs the
checksummed files, adds the v12 publication table, recovers eligible jobs, publishes
already-ready results, refreshes the API and starts the integrated scheduler. Failed
steps leave later steps unexecuted. Review the private updater report under
`logs/batch-verification/` after execution. Oracle execution remains unverified.

# v14: time slices defer free work before paid routing

The v13 status snapshot at 2026-10-22 05:55 KST showed that local time-budget
expiry skipped all remaining free providers and created new Batch requests.
Expiry alone does not prove that free models or quotas are unavailable.

v14 keeps these requests in local `free_retry` state. Publication jobs return to
`queued`, with durable release wake-up intent recorded before their PostgreSQL
transition. No new remote Batch or paid backup is queued solely because the
current slice expired. The next analysis-recovery tick supplies a fresh bounded
time slice and reuses completed results. Existing remote submissions keep their
original IDs and are never cancelled or duplicated by this change.

The separate `src/progcons/free_budget.py` module persists the provider position
and models already attempted. A resumed request tries an untried model/provider
instead of continually restarting with the same slow OpenRouter model. The
existing maximum number of free attempts per provider also applies across these
slices. If the free routes are actually unavailable within those rules, the
existing Batch fallback remains enabled. Confirmed output limits still follow
v13's alternate-provider and comment-splitting policy. Credential confirmations,
free-price checks, safety stops, paid caps, public routes and ingress remain unchanged.

Existing HTTP timeouts are transport timeouts; a slow read can exceed the planned
slice. This patch prevents that overrun from forcing unrelated free calls into
paid processing. It does not promise a hard wall-clock limit for every HTTP call
or completion of an entire Batch-backed cycle within three hours.

v14 is cumulative. Upload its ZIP to `/home/ubuntu/`, then run:

```bash
python3 -m zipfile -e /home/ubuntu/progcons-provider-fix-v14.zip /home/ubuntu/progcons-provider-fix-v14
cd /home/ubuntu/progcons-news-cloud
venv/bin/python /home/ubuntu/progcons-provider-fix-v14/deploy/scripts/apply_cloud_pipeline_update.py --apply
```

The updater pauses the scheduler, saves before-state diagnostics, installs backed
and checksummed files, recovers eligible interrupted jobs, refreshes publications
and restarts API/scheduler services. Oracle execution remains unverified for v14.

# v15: 다음 스케줄 관찰과 과거 실행 구분

운영자 스크린샷에서 v14 기존 작업 27개 모두 준비 완료 및 06:46:26 무료 모델 성공이
확인됐습니다. 이 결과는 새 09시 회차의 시작·정시 게시·3시간 이내 전체 완료를
검증하지 않습니다. 기존 `watch_cloud_recovery.py --cycle 1`이 ANALYSIS_COMPLETE로
끝나는 것은 정상입니다.

v15는 `/admin` 상단에 읽기 전용 systemd 서비스 ActiveState, PID, 부팅 자동 시작 설정,
설정상 다음 회차 및 공개 시각을 표시합니다. 이 값은 worker가 읽고 기존 제한된
상태 파일로 전달합니다. 웹 계정에 systemctl 실행이나 SQLite 읽기 권한을 추가하지
않습니다. 설정 시각은 작업 완료 예측이나 APScheduler 실제 등록 상태의 보장이 아닙니다.
실제 회차 기록과 게시 기록을 각각 확인해야 합니다.

긴 경과 시간은 일·시간·분으로 표시합니다(1494분 → 1일 54분). 과거 예약 결과는
현재 자동 실행과 구분하며, 복구까지 끝난 이전 회차는 접힌 실행 기록에 보존합니다.
준비 완료된 토픽에 남아 있는 예전 실패 요청은 실패 이력으로 표시하고 현재 실패
작업처럼 붉게 강조하지 않습니다. 완료 Batch 경과는 앱 종료 기록 시점에 고정합니다.

향후 한 회차를 지속해서 관찰하려면 체크아웃에서 다음 파일을 실행합니다.

```bash
venv/bin/python deploy/scripts/watch_cloud_schedule.py --start-at 2026-10-22T09:00:00+09:00 --publish-at 2026-10-22T12:00:00+09:00
```

서비스 활성, 해당 회차의 실제 Manager 및 Agent 작업, 해당 시각 게시를 따로 표시합니다.
09:05까지 회차가 확인되지 않으면 START_UNCONFIRMED, 12시 이후 공개 기록이 없으면
PUBLICATION_UNCONFIRMED입니다. 이전 회차 27개 완료를 새 회차로 오인하지 않으며
메인 편성 존재만으로 전체 분석 성공을 판정하지 않습니다. 조회 실패도 MONITOR_ERROR로
저장합니다. 이 모니터는 Ctrl+C까지 계속 관찰하고 앱 실행을 변경하지 않습니다.
운영 작업은 systemd 서비스가 실행하므로 SSH나 모니터 종료와 독립적입니다.

기존 updater로 적용하며 키·방화벽·권한·분석 모델·스케줄 간격은 변경하지 않습니다.
`docs/RECOVERY_WATCH.md`에 화면 조회와 선택적 background 실행 방법을 함께 기록했습니다.

# v16: 분석 순서 대기 중 작업 누락과 잘못된 예산 종료 오류

운영자 `15-cycle-report.json`(2026-10-22 18:30 KST)에서 15시 회차 #3은
15:00:17 시작, 15:26:38 수집 종료 후 분석 단계 진입, 17:46:45 종료로 확인됐다.
정치 201·209는 실제 모델 거절로 실패했다. 최신 거절 요청 다섯 개의 실제 공급자는
모두 OpenRouter의 dots-studio/dots-3-note-preview:free였다(15시 네 요청,
09시 회차의 88번 요청 한 개). 요청 메타데이터의 gpt-6-luna는 fallback 지정 모델이며
이 거절의 실제 호출 모델은 이벤트로 확인해야 한다. 일부 거절 요청은 전체 토픽 실패로
남지 않았으므로 실패 요청 수와 실패 토픽 수를 동일하게 해석하지 않는다.

IT·과학은 15:08 탐지된 후보 151~160을 저장하고 15:26 이후 분석 순서를 기다리다가
전체 회차 예산이 종료됐다. release_id가 없어 단순 queued 재개로는 복구되지 않았다.
v16은 수집·댓글 쓰기와 family 등록이 끝난 뒤, 슬롯을 열기 전에 모든 분야의 대상
릴리스와 작업을 저장한다. 기존 댓글 하한·중복 판정·분야 상한을 그대로 사용하며
새 LLM 호출은 하지 않는다. 무료 우선 Agent는 `llm_batch_resume_seconds`(기본 120초)
처리 후 다음 복구로 넘겨 한 분야가 나머지 슬롯을 장시간 점유하지 않게 한다.
완료된 단계는 캐시로 재사용한다. 직접 호출 모드의 시간 예산은 유지한다.

queued가 있다는 이유만으로 예산 종료를 errors에 추가하던 코드는 제거했다.
대신 deferred에 실제 전체 예산 종료와 로컬 처리 시간 소진을 구별해 기록한다.
전체 예산으로 Agent를 종료할 때는 그 Agent 소유의 running 작업만 queued로 보존하고
재개 의도를 먼저 저장한다. 다른 worker의 작업과 이미 실패·성공한 작업을 변경하지 않는다.

`recover_unqueued_agents.py`는 전체 회차 예산으로 순서 대기 중 종료됐고,
저장된 후보는 있지만 release_id가 없는 분야만 다룬다. 기본은 계획이고 --apply만
큐를 등록한다. 모든 worker가 멈춰 있고 배타 잠금을 얻은 경우에만 작동한다.
원래 timeout 실행 기록과 후보를 보존하며 동일 게시 기준을 재검증한다.
기존 updater가 중지·사전 진단·설치·복구·게시 반영·재시작 순서로 이를 수행한다.

거절은 이전 동작대로 종료 사유로 유지한다. 새 모델에 자동 재송신하거나 정책 필터를
우회하지 않는다. 향후 거절 이벤트에는 message_refusal/finish_content_filter,
Gemini blockReason/finishReason 같은 코드만 저장하며 거절 본문은 저장하지 않는다.
과거 거절 응답에서 이미 누락된 세부 신호를 소급 복구할 수는 없다.

기존 사전 성공 결과와 거절 실패는 보존한다. v16이 3시간 내 전체 처리를 보장하는 것은
아니며 다음 실제 회차에서 분야별 처리·무료 한도·게시 시각을 검증해야 한다.
