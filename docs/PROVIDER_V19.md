# Oracle Provider v19: 3시간 목표와 grace

v18 누적 패치에 회차 grace와 전체 처리 시간 계측을 추가한 버전이다. 실제 Oracle 적용이나 유료 API 호출은 이 파일을 만든 검증 환경에서 수행하지 않았다.

## 기본 동작

- 수집 회차 간격: 기존 6시간. 정규 시작 03·09·15·21시 유지.
- 처리 목표: 회차 Manager 시작부터 180분.
- grace: 추가 150분. 기본 전경 작업 예산 합계 330분(5시간 30분).
- 다음 정규 회차 전 30분은 전경 작업 예산에서 제외한다. 프로세스 종료·편집 정리에는 기존의 짧은 추가 정리 시간이 필요할 수 있다.
- 예: 21:00 시작 → 00:00 목표/정시 공개 → 02:30까지 grace → 03:00 다음 정규 회차.
- 00:00에 전체 처리가 끝나지 않아도 작업을 종료하지 않는다. 완료된 게시물부터 기존 공개 정책대로 반영하고 나머지 분석·편집은 이어간다.
- grace를 초과하면 Manager의 전경 소유권을 종료하고, 기존 분석 체크포인트와 요청 키를 보존해 복구 작업으로 이월한다. Batch/복구 스케줄러 자체를 중지하거나 이미 완료한 결과를 삭제하지 않는다.
- 이월 작업은 기존 짧은 복구 실행 단위와 잠금을 사용한다. 다음 정규 Manager와 분석 복구가 동시에 같은 작업을 실행하지 않는다. 이미 시작된 복구 실행이나 외부 요청 때문에 다음 회차가 지연될 가능성은 남는다.

**grace는 Batch 한 건의 대기 상한과 별개다.** `LLM_BATCH_MAX_WAIT_SECONDS=7200` 정책은 유지한다. 지연된 Batch를 취소한 후 원격 종료와 부분 결과를 확인하고, 남은 요청만 유료 백업으로 전환한다. 회차 grace 만료만을 이유로 원격 요청을 취소하거나 유료 요청을 중복 발행하지 않는다. 5시간 30분 안의 전체 결과 완성을 보장하는 기능은 아니다.

## 설정

적용 스크립트는 `.env.worker`의 아래 세 항목만 원본 백업 후 원자적으로 바꾼다. 다른 자격 증명이나 설정 값을 출력하지 않는다.

```dotenv
CATEGORY_AGENT_TIMEOUT_MINUTES=180
MANAGER_CYCLE_GRACE_MINUTES=150
MANAGER_CYCLE_RESERVE_MINUTES=30
```

기존 `CATEGORY_AGENT_TIMEOUT_MINUTES`는 기본 처리 목표로 사용하고, 실제 Manager 제한에는 grace를 합산한다. 최종 전경 예산은 `min(목표+grace, 회차 간격-여유)`로 제한한다. 2·3시간 간격 환경에서도 다음 회차를 넘어서는 전경 예산을 주지 않는다.

늦게 시작하거나 수동 실행하는 경우에는 다음 정규 구간 끝에서 여유 시간을 뺀 시각까지로 예산을 추가 축소한다. 예를 들어 21시 회차를 23시에 시작하면 02:30까지 210분을 부여한다. 스케줄러 재시작·복구가 기존 회차에 새로운 330분을 덧붙이지 않는다.

`--grace-minutes 0`으로 추가 grace를 끌 수 있다. 목표·grace·여유는 적용 명령의 옵션으로 변경할 수 있다.

## 적용과 #4 재개

ZIP은 전체 저장소가 아니라 v17·v18 변경을 포함한 누적 패치다. 기존 Oracle 프로젝트가 필요하다. 실행기록 #4의 수집을 다시 시작하는 명령이 아니다.

```bash
unzip progcons-provider-fix-v19.zip \
  -d /home/ubuntu/progcons-provider-fix-v19

python3 /home/ubuntu/progcons-provider-fix-v19/deploy/scripts/apply_provider_v19.py \
  --root /home/ubuntu/progcons-news-cloud \
  --cycle 4 --apply --restart
```

이 명령은 작업 서비스 정지와 독점 실행 확인 → 파일·라우팅 SQLite 백업 → 체크섬을 검증한 패치 설치 → worker 설정 백업/변경 → 기존 요청 문맥 연결 → #4 선택 복구 → 컴파일/운영 상태 갱신 → API·스케줄러 재시작 순으로 수행한다. 어느 단계든 실패하면 재시작 전에 중단하고 보고서를 남긴다. 적용 중에는 서비스가 일시 중지된다.

사용자 지정 예:

```bash
python3 /home/ubuntu/progcons-provider-fix-v19/deploy/scripts/apply_provider_v19.py \
  --root /home/ubuntu/progcons-news-cloud --cycle 4 \
  --target-minutes 180 --grace-minutes 120 --reserve-minutes 30 \
  --apply --restart
```

`--apply`를 빼면 실행 계획만 출력한다. 새 전체 회차를 강제로 수집하지 않는다. 이미 지나간 #4는 현재 grace 창 밖일 수 있으므로, 예전 요청을 기존 복구 스케줄러가 이어받는다. 이전 완료 결과와 제출된 Batch는 다시 발행하지 않는다.

보고서:

- `logs/provider-v19/<시각>/apply-report.json`: 단계별 적용 결과.
- `logs/provider-v19/<시각>/worker-before.env`: 설정 변경 전 원본. 비공개 파일이며 키가 들어 있을 수 있으므로 업로드하지 않는다.
- `logs/provider-v19/<시각>/routing-before.sqlite3`: 설치 전 라우팅 상태 백업.
- `logs/provider-patch/<시각>/install.json`: 설치/복원 파일 목록.
- `logs/batch-verification/<시각>-recover-cycle-4/report.json`: #4 복구 결과.

코드 복원은 기존 `install_provider_patch.py --help`의 `--restore`로 지원한다. worker 설정을 되돌리려면 작업 서비스를 정지한 상태에서 해당 `worker-before.env`를 `.env.worker`로 복원하고 권한 600을 유지한다. 코드 복원만으로 worker 설정이나 DB를 자동으로 과거로 되돌리지는 않는다.

## 시간 측정과 화면

운영자 페이지와 파이프라인 보고서에 다음이 추가된다.

- Manager 실행 시간과 전체 분석·편집 경과 시간의 구분.
- 기본 목표, grace, 실제 grace 종료 시각, 남은 분석/편집 작업 수.
- `within_target`: 목표 시간 안.
- `grace`: 목표를 지났지만 전경 예산 안.
- `carry_over`: 전경 예산을 넘겨 남은 작업 이월.
- `completed`: 현재 분석·편집 작업이 모두 종료.
- `terminal_with_errors`: 작업은 종료됐지만 오류 또는 실패 기록이 있어 확인 필요.

전체 경과는 서비스 중단 시간을 포함한 벽시계 시간이다. 현재 자료만으로 CPU/LLM 순수 처리 시간과 서비스 정지 시간을 정확히 분리하지 않는다. 최종 분석/편집이 끝난 뒤에는 마지막 종료 시각에서 경과 시간을 고정한다. 정시 게시를 기다리는 시간은 분석 자체의 처리 시간과 구분해서 기존 공개 상태 영역에 표시한다.

회차 시작에 기록한 정책을 사용하므로 이후 grace 설정을 바꿔도 이전 회차의 마감을 새로 늘리지 않는다. v18 이전 회차에는 기록된 정책이 없어 현재 설정에 따른 참고 마감을 표시하며 `policy_source=current_settings_for_legacy_cycle`로 구분한다. 조회 시 작업을 재실행하거나 과거 보고서를 덮어쓰지 않는다.

운영자 API의 LLM 메타데이터도 `(회차, 릴리스, 토픽)`으로 연결해 같은 토픽의 다른 회차 요청이 섞이지 않도록 했다. 상세 진단은 기존 `watch_cloud_recovery.py` 또는 `cloud_pipeline_report.py`로 조회할 수 있다.

## 검증 범위

새 grace 경계·지연 시작·시간 고정·worker 설정 백업·실제 Manager grace 유지 테스트와, 기존 재시도·중복 호출 방지·결과 보존·선택 복구 회귀 검증을 수행했다. 정확한 결과와 알려진 기준 소스 한계는 `docs/validation/provider-v19/VALIDATION.json`에 기록한다. v18의 기존 검증 근거도 ZIP에 포함한다.
