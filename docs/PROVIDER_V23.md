# Oracle v23 — 화면은 중단인데 DB는 running인 회차 복구

v21/v22용 누적 패치다. 서버에 직접 접속해 적용한 상태는 아니다.

## 이번 증거에서 확인한 사실

두 cycle-7 ZIP의 Manager/Agent 저장 내용은 같다. 시각은 KST다.

| 사건 | 시각/내용 |
|---|---|
| #7 시작 | 2026-10-23 15:00:00 |
| 마지막 정치 진행 | 15:07:19, 댓글 대상 기사 165/1000 확인 |
| 마지막 사회 진행 | 15:07:17, 댓글 대상 기사 396/997 확인 |
| systemd 정지 및 재시작 | 15:07:20, 기존 서비스 Deactivated successfully / Stopped 기록 후 시작 |
| 두 번째 서비스 재시작 | 19:40:50 정지, 19:40:55 시작 |
| 두 번째 증거 수집 | 19:41:57, #7 보고서는 여전히 15:07 상태 |
| 원래 #7 작업 상한 | 20:30, 다음 정규 회차 21:00 |

#7의 시작부터 서비스 정지까지는 약 7분 20초다. 19:41:57까지의 벽시계 경과 4시간 41분 57초를 실제 작업 시간으로 볼 수 없다. 재시작 뒤 새 스케줄러는 다음 회차를 대기했다. 두 ZIP의 보고서에는 수집 복구 이력과 release_id가 없고, 다섯 분야는 collection 대기 상태다. 분석이 계속 돌아간 흔적은 없다.

journal에는 서비스 정지 시 leaked semaphore 경고와 해당 서비스 실행 기간의 메모리 최고 1.6G 기록이 있다. 이 메모리 수치는 #7만의 사용량이 아니다. 증거의 kernel 필터 결과는 비어 있다. 서비스 정지를 누가 요청했는지, OOM이 전혀 없었는지까지 확정하지 않는다.

## 복구가 막힌 코드 결함

화면과 control status는 사라진 소유 PID를 확인해 중단으로 표시한다. 이 처리는 읽기 전용이므로 DB의 원래 status=running은 남는다. v22의 복구 접수 검증은 원래 DB 상태만 확인해 only_interrupted_preanalysis_cycles_can_resume_collection로 거절할 수 있었다. 이번 ZIP에서 이 불일치를 확인했고, 같은 상태를 로컬에서 재현했다. 실제 사용자의 적용 명령이 이 사유로 끝났는지는 기존 ZIP에 적용 보고서/복구 접수증이 없어 직접 확인하지 못했다.

v23은 접수 시 기존 Manager의 프로세스 내부 잠금과 PostgreSQL advisory 잠금을 함께 획득한다. DB가 running인 경우 기록된 소유 PID의 종료를 추가 확인하고, 대기/실행 상태인 자식 PID가 살아 있으면 거절한다. 소유 PID가 없으면 임의로 종료됐다고 판단하지 않는다. 접수 단계에서 DB 상태를 덮어쓰지 않고, 실제 Manager가 같은 잠금 안에서 상태를 정리한 뒤 같은 cycle_id로 재개한다.

이미 완료된 회차, 다른 시간 구간, 만료된 grace, 분석 작업이나 게시물이 존재하는 회차는 계속 거절한다. 원래 시작 시각과 요청/응답·입력 해시·완료 결과·모델 제외 기록을 유지한다. 기존 수집 성공 단계와 댓글 TTL을 사용한다. 동일한 살아 있는 복구 요청은 기존 요청 ID를 반환한다.

## 적용

ZIP을 /home/ubuntu에 올린다. 기존 프로젝트에 직접 압축을 풀어 덮어쓰지 않는다.

```bash
cd /home/ubuntu/progcons-news-cloud
source venv/bin/activate
unzip /home/ubuntu/progcons-provider-fix-v23.zip -d /home/ubuntu/progcons-provider-fix-v23
python /home/ubuntu/progcons-provider-fix-v23/deploy/scripts/apply_provider_v23.py --cycle 7 --apply --restart
```

이 명령은 증거 저장, 워커 정지 확인, 백업, 파일 검증/설치, 기존 grace 설정, API/스케줄러 재시작을 수행한다. 이전 v22의 수집 복구가 접수되지 않았더라도 적용할 수 있다. v21/v22 기준 주요 파일의 체크섬이 다르면 설치를 멈춘다. 이번에는 collection_resume.py도 기준 소스 검증에 포함한다. opinion_service.py는 포함하지 않는다.

**2026-10-23 20:30 KST 전이고 #7의 원래 grace가 남았다면**, 다음 명령으로 #7 복구를 요청한다.

```bash
cd /home/ubuntu/progcons-news-cloud
source venv/bin/activate
python -m progcons.cli control resume-cycle 7 --collection --minutes 30
python -m progcons.cli control status --cycle 7
python -m progcons.cli control logs --lines 100 --follow
```

요청 후 30분과 원래 20:30 중 빠른 시각을 따른다. 원래 grace를 연장하지 않는다. 요청은 접수 후 5분 안에 소비되어야 한다. 20:30 이후에는 #7을 재개하지 않고 설치/재시작만 한 뒤 21:00 정규 회차를 확인한다. 다음 날이나 다른 시간 구간에 #7을 현재 회차로 바꿔 실행하지 않는다.

설치와 복구를 한 번에 할 때만 적용 명령 끝에 --resume-collection --resume-minutes 30을 붙인다. 그 경우에도 만료된 #7은 거절된다. 적용 후 복구 접수 단계에서 실패했더라도 이미 스케줄러가 시작됐다면 workers_restarted=true와 실패 단계가 적용 보고서에 기록된다.

control status의 서비스 active만으로 작업 진행을 판단하지 않는다. 요청 queued → running, Manager resuming_collection/분야별 진행 갱신, 이후 분석 작업 등록을 확인한다. 요청 거절 코드는 아래와 같다.

| 코드 | 뜻 |
|---|---|
| collection_resume_manager_still_running | Manager 잠금이 사용 중 |
| collection_resume_agent_still_running | 기존 자식 작업이 살아 있음 |
| only_interrupted_preanalysis_cycles_can_resume_collection | 정상 완료 또는 살아 있거나 종료 여부를 확인할 수 없는 소유자 |
| collection_resume_budget_expired | 원래 grace/요청 복구 시간이 만료됨 |
| collection_resume_requires_current_window | 현재 시간 구간의 회차가 아님 |
| analysis_inputs_already_frozen_use_analysis_resume | 기존 분석 입력이 확정되어 재수집할 수 없음 |

## 다음 진단

v23 증거 ZIP은 원래 DB 상태와 화면 표시 상태, 소유 PID 생존 여부, 최근 복구 접수증과 v22/v23 적용 보고서를 함께 기록한다. 적용 명령의 사후 실패를 확인하려면 명령이 끝난 뒤 별도 증거를 만든다.

```bash
cd /home/ubuntu/progcons-news-cloud
source venv/bin/activate
python deploy/scripts/capture_cycle_evidence.py --cycle 7
```

출력된 logs/cycle-evidence/...-cycle-7.zip을 전달한다. 이 수집 명령은 서비스를 중지하지 않는다. 설정된 비밀값을 가리고 파일 권한을 제한한다. 적용 보고서는 logs/provider-v23/.../apply-report.json, 파일 복원 기록은 logs/provider-patch/.../install.json에 있다.

## 검증 범위

이번 원시 running/화면 중단 상태, 실제 소유자·자식 실행 중 거절, Manager 잠금 사용 중 거절, 실패 시 잠금 반환, 동일 요청 중복 방지, grace 만료, 확정 분석 입력 보존, 실제 자식 프로세스 7개를 통한 동일 회차 재개, 진단 자료 저장을 검사했다. 관련 이전 회귀 검사를 함께 실행한다. 정확한 결과는 docs/validation/provider-v23/VALIDATION.json에 있다. PostgreSQL 잠금 거절 분기는 모의 테스트이며 실제 Oracle PostgreSQL/systemd/외부 모델 전체 회차 실행은 수행하지 않았다.
