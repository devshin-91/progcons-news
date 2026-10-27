# Oracle v22 — 중단된 수집 회차 복구

v21 적용 환경용 누적 패치. 실제 Oracle 서버에 직접 접속하거나 서비스를 변경하지 않았다.

## 받은 로그에서 확인한 사실

2026-10-23 19:07 KST 무렵의 상태:

- 스케줄 서비스 active, PID 1370600. 서비스가 멈춘 상태는 아니다.
- #7은 grace 안이지만 Manager interrupted, 분석 작업은 전 상태 합계 0건이다.
- #6도 interrupted인데 분석 작업 0건을 전체 처리 완료로 표시했다.
- 이전 회차의 추론 대기 요청 157건은 cycle_grace_expired로 보류되어 있다. v21 호출 제한은 적용됐다.
- 최근 200줄은 18:53 이후의 정기 폴링이다. 15:07 전후의 실제 중단 원인은 이 자료로 확정할 수 없다. OOM·운영자 중지·프로세스 오류를 단정하지 않는다.

기존 start는 스케줄러와 등록된 분석 작업을 재개할 수 있었지만, 수집 중 중단되어 분석 작업이 없는 회차는 다시 열지 못했다. 같은 시간 구간을 재실행하면 이미 실행한 구간으로 건너뛰었다. v21 resume-cycle도 추론 허용 시간만 부여하므로 이 문제를 해결하지 못했다.

## 적용: #7 수집부터 최대 30분 복구

ZIP을 /home/ubuntu에 업로드한 뒤 실행한다. 기존 프로젝트에 수동 덮어쓰지 않는다.

```bash
cd /home/ubuntu/progcons-news-cloud
source venv/bin/activate
unzip /home/ubuntu/progcons-provider-fix-v22.zip -d /home/ubuntu/progcons-provider-fix-v22
python /home/ubuntu/progcons-provider-fix-v22/deploy/scripts/apply_provider_v22.py --cycle 7 --apply --restart --resume-collection --resume-minutes 30
python -m progcons.cli control status --cycle 7
python -m progcons.cli control logs --lines 100 --follow
```

적용 순서: 중단 전 증거 저장 → 워커 중지·정지 확인 → 라우팅 DB 백업 → 파일 검증·백업·설치 → 기존 worker 설정 유지/설정 → 컴파일·상태 갱신 → API·스케줄러 시작 → 선택 회차의 수집 복구 요청 등록.

마지막 단계는 요청 접수이며 작업 완료를 뜻하지 않는다. 제어 요청 상태 running, Manager running/분야 진행, 분석 작업 등록 등을 순서대로 확인한다. 서비스 PID 하나가 active라는 사실만으로 수집·분석 진행을 판단하지 않는다. Ctrl+C는 로그 보기만 종료한다.

#7 복구는 요청 시점에도 해당 회차가 현재 시간 구간이고 원래 grace가 남아 있어야 한다. #7의 원래 종료 상한은 20:30 KST이며, 이 시각을 연장하지 않는다. 요청 후 30분과 원래 grace 종료 중 이른 시각부터 새 추론을 보류한다. 요청이 5분 안에 소비되지 않거나 대기 중 시간 구간이 바뀌면 실행하지 않는다.

20:30 이후나 다음 시간 구간에 적용한다면 위 적용 명령에서 --resume-collection --resume-minutes 30을 빼고 설치·재시작만 한다. 이후 정규 회차를 따른다. 이미 만료된 #6을 새 시간 구간으로 바꿔 다시 실행하지 않는다.

## 적용 후 별도로 복구 요청

서비스가 active인 상태에서:

```bash
cd /home/ubuntu/progcons-news-cloud
source venv/bin/activate
python -m progcons.cli control resume-cycle 7 --collection --minutes 30
python -m progcons.cli control status --cycle 7
```

같은 회차의 살아 있는 복구 요청을 반복 접수하면 같은 요청 ID를 반환한다. 복구 시간을 자동으로 늘리거나 새 작업을 복제하지 않는다. 서비스가 inactive라면 control start를 먼저 실행한다.

기존 명령 `control resume-cycle 7 --minutes 30`은 v21과 동일하게 기존 분석 요청의 호출 허용만 설정한다. 수집부터 재개하려면 반드시 --collection을 사용한다.

## 보존과 제한

- 기존 cycle_id, window_key, 최초 started_at을 유지한다. 기존 이슈·기사·댓글·완료 응답·모델 제외 기록을 삭제하거나 요청 키를 새로 만들지 않는다.
- 중단된 현재 회차 중 분석 작업/게시가 아직 없는 경우만 수집 복구를 허용한다. 이미 queued/running/waiting_batch/ready/failed 분석 작업이나 게시물이 있으면 analysis_inputs_already_frozen_use_analysis_resume로 거부하여 입력 변조와 중복 호출을 막는다. 기존 분석은 기존 복구 경로로 처리한다.
- 저장된 Manager/Agent 탐색 결과, 성공한 기사 수집 단계, 오류 없이 끝난 댓글 단계, 이미 발견한 토픽을 재사용한다. 미완료 댓글 처리는 기존 TTL을 사용하며 모든 기존 기사를 강제 갱신하지 않는다. 미완료 기사 수집을 다시 수행할 때는 기존 수집기의 URL·내용·제목 중복 방지를 사용한다.
- 재개 이력과 이전 오류를 남긴다. 정상 완료된 회차나 다른 구간은 이 명령으로 열지 않는다.
- 회차를 여는 검사를 실제 Manager 잠금 안에서 다시 수행한다. 서비스 안의 단일 요청 소비·스케줄 잠금과 기존 Manager 잠금을 사용한다.
- 수집이 다시 중단된 뒤 이미 분석 작업이 생성됐다면 --collection 재실행을 거부한다. 해당 작업의 상태와 오류를 확인하고 기존 분석 복구 명령을 사용한다.
- 이미 외부 제공자에게 접수된 원격 Batch는 이 명령이나 로컬 중지로 즉시 취소되지 않는다. 저장된 결과 회수와 기존 Batch 대기 상한은 유지한다.

## 로그와 화면

- 변화 없는 Batch·복구·백업·스냅샷 폴링의 예약/완료 로그를 숨긴다. 오류와 실제 제출·완료·게시 변화는 표시한다.
- 분야별 댓글 처리 등의 진행 수치를 최대 약 5초 간격으로 Manager 로그에도 전달한다.
- 중단 회차를 전체 처리 완료로 표시하지 않는다. 분석 작업이 없는 중단 분야에는 중단 상태를 표시한다.
- control status에서 작업 종료 여부와 분석 완료 여부를 구분한다. 요청을 거부하면 안전한 사유 코드를 기록한다.
- 대시보드에 현재 수집 복구·추론 상한을 표시한다. 원래 grace와 별개의 더 짧은 복구 한도다.

## 중단 원인 증거 ZIP

적용 전에 현재 서비스 상태를 변경하지 않고 다음 자료를 저장한다:

- 선택 회차의 Manager/Agent 보고서와 마지막 단계
- 시작 2분 전부터 중단 5분 후까지의 서비스 journal, 최대 5,000줄
- 선택된 systemd 실행 결과·재시작 수·메모리 상태
- 같은 구간의 커널 OOM/프로세스 종료 관련 로그. 접근 권한이 없거나 로그가 보존되지 않았다면 그 상태를 기록한다.
- 기존 회차별 Manager/Agent 작업 로그

설정된 자격 증명을 가린 뒤 권한 600의 ZIP으로 묶는다. 적용 시 출력되는 `/home/ubuntu/progcons-news-cloud/logs/cycle-evidence/...-cycle-7.zip`이 진단 자료다. 이 ZIP을 전달하면 실제 중단 원인을 더 확인할 수 있다. 이 패치는 OOM이나 외부 종료 원인을 해결했다고 주장하지 않는다.

별도 수집도 가능하다:

```bash
cd /home/ubuntu/progcons-news-cloud
source venv/bin/activate
python deploy/scripts/capture_cycle_evidence.py --cycle 7
```

## 설치·복원 및 검증

v21 소스와 다르면 base_source_mismatch로 설치를 중단한다. 파일 백업과 설치 기록은 logs/provider-patch/.../install.json, 적용 기록은 logs/provider-v22/.../apply-report.json에 남긴다. 설치 실패 시 자동으로 모든 서비스를 다시 시작하지 않는다. 파일 복원은 설치 백업을 사용하며 설정은 별도 worker 환경 백업으로 복원한다.

회귀 테스트와 실제 7개 자식 프로세스를 이용한 동일 회차 복구, 수집 체크포인트 재사용, 입력이 확정된 작업의 재수집 거부, 요청 중복·만료, grace 유지, 증거 저장·자격 증명 가리기, 대시보드 DOM을 검증했다. 정확한 범위와 수치는 docs/validation/provider-v22/VALIDATION.json에 있다. 전체 저장소 테스트와 실제 Oracle systemd·외부 모델을 사용한 전체 운영 회차 검증을 수행한 것은 아니다.

댓글 출력 초과의 적응형 분할과 Jevlike 도입은 이번 수정에 포함하지 않는다.
