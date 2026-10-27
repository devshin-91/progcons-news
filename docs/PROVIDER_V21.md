# Oracle v21 — grace 이후 추론 보류·주요 분야 우선 처리

v20 적용 환경용 누적 패치. 실제 Oracle 서버의 실행·완료는 이 파일을 만든 환경에서 확인하지 않았다.

## 화면에서 확인한 문제

2026-10-23 08:43 KST, #5의 grace 종료는 08:30이었지만 스케줄러 PID 1111676이 active였다. 2초마다 찍히던 로그는 즉시 실행 요청 확인용 빈 폴링도 포함했다. 로그 반복만으로 새 분석이 수행됐다고 단정할 수는 없다. 다만 기존 복구·Batch 제출·유료 백업 경로가 회차 grace를 검사하지 않았으므로 실제로 새 추론을 계속 시작할 수 있었다.

## 먼저 중지

```bash
cd /home/ubuntu/progcons-news-cloud
source venv/bin/activate
python -m progcons.cli control stop
python -m progcons.cli control status --cycle 5
```

스케줄 서비스 inactive, PID 0, 로컬 워커 0개를 확인한다. API와 게시 결과는 유지한다. 이미 외부 제공자에게 접수된 Batch는 로컬 서비스 중지로 취소되지 않는다.

## 적용 및 스케줄러 재시작

다운로드한 ZIP을 /home/ubuntu에 두었다고 가정한다. 기존 디렉터리에 수동으로 덮어쓰지 말고 적용기를 사용한다.

```bash
cd /home/ubuntu/progcons-news-cloud
source venv/bin/activate
unzip /home/ubuntu/progcons-provider-fix-v21.zip -d /home/ubuntu/progcons-provider-fix-v21
python /home/ubuntu/progcons-provider-fix-v21/deploy/scripts/apply_provider_v21.py --cycle 5 --apply --restart
python -m progcons.cli control status --cycle 5
python -m progcons.cli control logs --lines 100 --follow
```

적용기는 워커 중지 확인, 라우팅 SQLite 백업, 소스 체크섬 검사·파일 백업·설치, worker 설정 백업·변경, 요청 메타데이터 연결, 컴파일, 상태 갱신을 수행한다. --restart는 성공한 뒤에만 API와 스케줄러를 다시 시작한다. --cycle은 관찰할 회차를 나타내며 해당 회차를 자동으로 재시도하지 않는다. 새 수집 즉시 실행 요청도 만들지 않는다. 다음 정규 회차는 기존 03·09·15·21시 스케줄을 따른다.

기존 v20 소스와 다른 파일이 발견되면 base_source_mismatch로 중단한다. 파일 백업 위치는 logs/provider-patch/.../install.json에 기록한다. 자동으로 검증되지 않은 서버 수정본을 덮어쓰지 않는다. 설정 백업은 logs/provider-v21 및 기존 grace 설정 백업 디렉터리에 보관한다. 설치 실패 시 워커는 중지 상태로 두고 apply-report.json의 error_type과 마지막 단계를 확인한다.

## 바뀐 동작

- 시작 당시 기록한 target+grace 예산과 다음 회차 시작 전 reserve 중 이른 시각을 사용한다. 재시작하거나 설정을 바꿔도 지난 회차의 원래 종료 시각이 새로 시작되지 않는다. #5처럼 늦게 시작한 경우에도 다음 09시 전 08:30 제한이 유지된다.
- 종료 이후 해당 회차의 새 무료 추론, 새 Batch 제출, 분석 재개, 편집용 새 추론, 유료 백업을 보류한다. 기존 대기 요청의 키·입력·완료 결과는 변경하지 않는다.
- 진행 중인 HTTP 요청을 시간 경계에서 강제 종료하지 않는다. 이미 접수된 원격 Batch의 상태 조회와 결과 회수는 계속하며 기존 Batch 대기 상한 정책도 유지한다. 따라서 grace는 새로운 추론 시작의 상한이지 서버 프로세스 전체 종료 시각은 아니다.
- 주요 분야(정치·국제·사회·경제)를 Batch·복구·유료 백업 대기열에서 우선 선택한다. 종료된 옛 요청을 걸러낸 뒤 처리 상한을 적용하므로 오래된 보류 요청이 새 회차를 막지 않는다. 이미 제출한 혼합 Batch 내부의 실행 순서는 바꾸지 못한다.
- 문화·스포츠·IT과학은 실제 연결 기사에서 URL·동일 content hash·정규화 제목 중복을 제거한 기사 5건, 언론사 3곳을 요구한다. 선택 상한은 회차의 분야별 2개다. 주요 네 분야의 기존 댓글 조건은 유지한다. 이는 초기 운영값이며 22일 전체 DB로 최적 임계치를 추정한 결과가 아니다.
- 기존 부가 분야 미완료 작업도 새 호출 전 같은 기준으로 재선별한다. READY 결과는 상한을 넘어도 유지한다. 미달 후보는 삭제하지 않으며 보도가 늘면 다시 평가한다. 이미 보류된 과거 회차는 아래 명시적 재개도 필요하다.
- 빈 pipeline-control 폴링의 시작·완료 로그는 숨긴다. 오류와 실제 회차 로그는 유지한다.
- control status에 회차별 새 호출 허용/보류 사유와 추론 대기 요청의 사유별 집계를 추가한다. queued/waiting_batch는 저장 상태이고, 실제 호출 허용 여부는 dispatch 사유로 구분한다.

worker 설정에만 다음 값을 명시적으로 적용한다. API 환경 파일과 DB 스키마는 변경하지 않는다.

| 설정 | 값 |
|---|---|
| ANALYSIS_DISPATCH_CUTOFF_ENABLED | true |
| SECONDARY_ANALYSIS_GATE_ENABLED | true |
| SECONDARY_MIN_ARTICLES | 5 |
| SECONDARY_MIN_PUBLISHERS | 3 |
| SECONDARY_TOPICS_PER_CYCLE | 2 |

## 만료 회차를 선택해서 30분만 재개

자동 재개가 아니다. 아래 명령은 #5만 추가 추론을 30분간 허용한다. 서비스가 중지 상태라면 start도 실행한다. --run-now는 사용하지 않는다. 요청·분석을 복제하거나 완료 작업을 다시 실행하지 않는다. 부가 분야의 기사 기준과 상한은 유지되며, 설정된 유료 백업 정책에 따라 유료 호출도 가능하다.

```bash
cd /home/ubuntu/progcons-news-cloud
source venv/bin/activate
python -m progcons.cli control resume-cycle 5 --minutes 30
python -m progcons.cli control start
python -m progcons.cli control status --cycle 5
```

허용 시간은 명령 실행 시점부터 계산하므로 스케줄러가 준비된 뒤 부여하는 것이 좋다. 최대 60분이며 프로세스 재시작 후에도 원래 만료 시각을 유지한다. 새 주요 분야가 우선하지만 같은 주요 분야끼리의 자원 공유는 생길 수 있다.

## 이번 패치에 포함하지 않은 것

Jevlike 모델 학습·도입, 댓글 묶음의 적응형 분할, 기존 max_output_tokens 실패의 일괄 복구는 수행하지 않는다. 기존 거절 모델 제외 및 선택 복구 기능은 누적 패치에 유지한다. 현재 서버의 opinion_service.py 원본을 확보하지 않았으므로 이전 참고본으로 그 파일을 덮어쓰지 않는다. 전체 대기열의 완료 시간이나 Batch 제공자의 완료 시각은 보장하지 않는다.

## 검증

최종 검증 수치와 아티팩트 설치·복원 결과는 docs/validation/provider-v21/VALIDATION.json을 참고한다. 외부 모델을 호출하지 않는 테스트로 경계 시각, 종료 후 무호출, 완료 응답 재사용, 결과 회수, 회차별 제한 재개, 주요 분야 우선, 중복 기사 제거와 작업 보존을 검증한다. 실제 Ubuntu systemd 및 실서비스 한 회차 실행 검증은 사용자의 적용 후 확인 대상이다.
