# Oracle Provider v17 적용·선택 복구 안내

기준: 첨부한 `progcons-provider-fix-v16.zip`의 누적 패치. v17은 **이미 v16이 적용된 Oracle checkout에 설치하는 누적 패치**이며, 독립 실행용 전체 소스가 아닙니다. `.env.worker`, 키, PostgreSQL 데이터, 게시 완료 결과를 초기화하지 않습니다.

## 바뀐 동작

| 항목 | v17 동작 |
| --- | --- |
| 명시적 거절 | 응답의 refusal/content_filter/정책 차단 신호가 확인되면 공급자·모델 ID를 SQLite에 영구 제외하고 다음 가용 모델을 시도합니다. |
| 제외 유지 | 재시작·카탈로그 갱신·키 교체로 해제되지 않습니다. Gemini 무료/유료의 동일 모델 ID는 제외를 공유합니다. 다른 공급자의 비슷한 모델 이름까지 추측해 제외하지 않습니다. |
| 일시 오류 | 429·5xx·타임아웃·출력 길이 제한·JSON 오류는 기존 쿨다운/회복 경로를 사용합니다. `invalid_prompt`만으로 모델을 영구 제외하지 않습니다. |
| 요청 구분 | 입력 해시에 게시 release_id를 결합합니다. release가 없는 Manager 호출은 cycle_id, 연구 호출은 research_run_id를 사용합니다. 회차 정보가 없는 독립 호출은 v16 키를 유지합니다. |
| 이어받기 | 같은 release가 다음 Manager 회차에서 재개되어도 같은 요청·결과를 사용합니다. 각 요청의 최초 메타데이터를 백그라운드 작업이 다른 회차로 덮어쓰지 않습니다. |
| v16 이력 연결 | 작업 오류의 요청 키 또는 유일한 cycle/topic→release 증거로 기존 행을 연결합니다. 모호한 연결은 건너뛰고 보고합니다. 기존 거절 이벤트/유료 시도에서 확인된 모델도 제외합니다. |
| 선택 복구 | 명시한 job_id와 request_key의 연결을 검증합니다. 실패 원본과 유료 호출 장부는 보존하고 새 복구 요청을 연결합니다. 선택하지 않은 실패·ready 작업은 바꾸지 않습니다. |
| 완료 결과 | 첫 저장 결과가 유지됩니다. 늦은 성공·실패·enqueue·backup·반복 harvest가 완료 결과를 덮어쓰지 않습니다. 완료 결과/키를 자동 보관기간 정리로 삭제하지 않습니다. |
| Batch 검증 | HTTP 200이어도 완료 상태, 거절, JSON/schema, 댓글 ID를 검증합니다. 잘못된 응답은 실패 증거로 보존하며 완료로 인정하지 않습니다. |
| 유료 백업 | Haiku→Flash-Lite 순서를 유지합니다. 거절한 백업 모델도 제외하고 다음 가용 모델로 진행합니다. 일일 호출 제한과 running/unknown 차단을 유지합니다. |

## Batch 대기 상한

새 설정은 `LLM_BATCH_MAX_WAIT_SECONDS=7200`(기본 2시간, 범위 60~86400초)입니다. 기존 설정 파일에 항목이 없어도 기본값이 적용됩니다. 바꾸려면 운영자가 기존 `.env.worker`의 해당 항목을 편집한 뒤 워커를 재시작하세요. 적용 스크립트는 설정 파일을 변경하지 않습니다.

* 로컬 대기열: 무료 모델 시도가 끝나 Batch 대기열에 들어간 `queued_at`부터 계산합니다. 상한을 넘은 미제출 요청은 유료 백업 대기열로 전환합니다. 백업이 설정되지 않았으면 실패로 남깁니다.
* 제출된 Batch: 변경되지 않는 `submitted_at`부터 계산합니다. 매번 갱신되는 poll 시각으로 대기시간을 재설정하지 않습니다. v16 행은 기존 요청 생성시각으로 보수적으로 보정합니다.
* 상한 도달: 다음 poll에서 원격 취소 요청 → `cancelled`/`expired`/`failed`/`completed` 확인 → 부분 결과 수확 → 미완료 요청만 백업합니다. `cancelling`은 종료가 아닙니다.
* 취소가 실패하거나 제출 성공 여부를 모르면 원격 상태를 계속 확인합니다. **상한은 취소를 시작하는 기준이며, 원격 종료나 최종 게시 완료 시각을 보장하지 않습니다.** 원격 Batch가 살아 있는 동안 다른 유료 추론을 시작하면 중복 과금이 생길 수 있어 종료 증거를 기다립니다.
* `submission_unknown`과 `backup_unknown`을 시간만 지났다는 이유로 재전송하지 않습니다.
* 유료 백업에는 `LLM_PAID_BACKUP_ENABLED=true`와 기존 Anthropic 또는 Gemini 유료 키가 필요합니다. 무료 Gemini 키를 유료 호출에 전용하지 않습니다.

완료 결과 보존 때문에 로컬 상태 DB가 늘 수 있습니다. v17은 완료 결과를 자동 삭제하지 않습니다. 원문 입력과 분석 결과가 있는 파일이므로 기존 0600 권한과 운영 백업 정책을 유지하세요.

## 1. ZIP 풀기와 적용 계획 확인

다음은 ZIP을 `/home/ubuntu/progcons-provider-fix-v17`에 푼 예입니다. 설치 대상 경로가 다르면 `--root`만 바꾸세요. ZIP을 운영 checkout 위에 직접 풀지 마세요.

```bash
mkdir -p /home/ubuntu/progcons-provider-fix-v17
unzip progcons-provider-fix-v17.zip -d /home/ubuntu/progcons-provider-fix-v17
python3 /home/ubuntu/progcons-provider-fix-v17/deploy/scripts/apply_provider_v17.py \
  --root /home/ubuntu/progcons-news-cloud
```

## 2. 파일 적용과 이전 요청 연결

```bash
python3 /home/ubuntu/progcons-provider-fix-v17/deploy/scripts/apply_provider_v17.py \
  --root /home/ubuntu/progcons-news-cloud --apply
```

이 명령은 기존 pause 스크립트로 로컬 워커·타이머를 중지하고 자동 시작 등록을 해제한 뒤, 실행 중인 다른 워커가 없는지 확인합니다. SQLite online backup, 파일 체크섬 검사·원본 백업, 설치, additive 스키마 변경과 v16 요청 연결, Python 문법 확인, 상태 갱신을 수행합니다. 이미 원격에 제출된 Batch 자체를 설치 중 취소하지 않습니다.

완료 후 워커를 정지 상태로 둡니다. 실패 작업을 모두 되살리는 명령은 실행하지 않습니다. `init-db`, DB 초기화·복원, 재수집, 전체 강제 재분석이 필요하지 않습니다.

파일 백업: `logs/provider-patch/<시각>/install.json` 및 `files/`.
SQLite 백업·적용 보고: `logs/provider-v17/<시각>/routing-before.sqlite3`, `apply-report.json`.
요청 연결 보고는 `migrate_context` 단계의 표준 출력에 표시됩니다.

## 3. 실패 작업을 확인하고 선택 복구

```bash
cd /home/ubuntu/progcons-news-cloud
venv/bin/python deploy/scripts/recover_selected_failures.py --list
```

출력에는 `job_id`, `release_id`, `topic_id`, `request_key`, 실패 원인이 포함됩니다. 목록은 후보이며, 유료 요청의 성공 여부가 불명확하거나 원격 Batch가 진행 중이면 적용 검증에서 차단됩니다.

목록에서 고른 실제 값을 아래에 대입하세요. 먼저 `--apply` 없이 계획을 확인합니다.

```bash
venv/bin/python deploy/scripts/recover_selected_failures.py \
  --job-id JOB_ID --request-key REQUEST_KEY

venv/bin/python deploy/scripts/recover_selected_failures.py \
  --job-id JOB_ID --request-key REQUEST_KEY --apply
```

여러 개는 `--job-id`와 `--request-key`를 각각 반복합니다. 선택한 각 작업과 각 요청 사이에 증거가 있어야 합니다. 하나라도 잘못 선택하면 작업을 부분 적용하지 않습니다. 보고서는 `logs/batch-verification/<시각>-recover-selected-failures/`에 저장됩니다.

복구 스크립트 자체는 API를 호출하지 않습니다. 실패 원본과 기존 유료 시도는 그대로 남습니다. 원문 입력이 정리된 v16 실패도 실제 작업 재개 시 원래 입력을 다시 만들면서 새 복구 요청을 채웁니다. 복구 요청은 새 키를 쓰므로 **워커 재개 후 새 API 호출·비용이 발생할 수 있습니다.** running/unknown/completed 유료 시도가 있는 원본은 자동 복구하지 않습니다.

동일한 선택을 다시 적용해도 복구 요청을 추가로 만들지 않습니다. 이전에 복구한 작업이 이미 ready이면 그대로 둡니다. 새 복구 요청도 실패한 경우에는 새 실패 키를 따로 선택해야 다시 복구할 수 있습니다.

이 문서의 선택 복구는 운영 `AnalysisJob` 대상입니다. 연구용 작업이나 Manager 전체 회차를 일괄 초기화하지 않습니다. 과거의 `apply_cloud_pipeline_update.py` 대신 이 문서의 v17 적용 스크립트를 사용하세요.

## 4. 워커 재개

선택 복구와 확인을 마쳤다면:

```bash
cd /home/ubuntu/progcons-news-cloud
sudo systemctl restart progcons-api.service
sudo venv/bin/python deploy/scripts/start_cloud_schedule.py
systemctl is-active progcons-api.service progcons-cloud-schedule.service
```

선택 복구 없이 설치 직후 재시작하려면 적용 명령에 `--restart`를 추가할 수 있습니다. 중간 단계가 실패하면 이후 단계·재시작은 실행하지 않습니다. 원인 확인 후 설치 스크립트를 다시 실행할 수 있습니다.

## 롤백

워커를 다시 멈춘 뒤, 설치 로그에 표시된 실제 파일 백업 경로를 사용합니다.

```bash
sudo python3 /home/ubuntu/progcons-provider-fix-v17/deploy/scripts/pause_cloud_workers.py \
  --root /home/ubuntu/progcons-news-cloud
venv/bin/python /home/ubuntu/progcons-provider-fix-v17/deploy/scripts/install_provider_patch.py \
  --root /home/ubuntu/progcons-news-cloud --restore /실제/파일백업/경로
```

파일 복구기는 설치 후 별도로 수정한 파일을 덮어쓰지 않습니다. SQLite 변경은 열/테이블 추가이므로 기본 롤백은 **파일만** 복구합니다. 설치 이후 완료 결과가 생겼다면 과거 SQLite 백업으로 되돌리지 마세요. 새 완료 결과·복구 연결을 잃을 수 있습니다. PostgreSQL 데이터나 완료 분석을 자동 되돌리지 않습니다.

## 검증 범위

기능·안전성 집중 테스트 **130개 통과**. v16 패키지 회귀 테스트는 **413개 통과, 13개 실패**이며, 이 13개는 동일한 보조 기준 소스에 v16 원본만 적용했을 때도 모두 재현됩니다. 이번 변경으로 추가된 실패는 없습니다. 전체 프로젝트 테스트는 누락된 `progcons.free_discovery` 때문에 수집이 차단됩니다.

정확한 실행 결과와 한계는 `docs/validation/provider-v17/VALIDATION.json` 및 JUnit/로그에 기록합니다. 실제 Oracle 접속, 실제 공급자 호출·청구, 서버 재시작과 운영 전체 회차는 이 환경에서 실행하지 않았습니다.

제공된 v16 ZIP은 일부 수정 파일만 포함합니다. 보조로 확보한 2026-10-20 전체 소스와 합쳐 테스트했으며, 이 기준 소스에는 후속 fanout 구현과 `free_discovery` 모듈이 없습니다. 전체 테스트가 모두 성공했다고 간주하지 않습니다. 기준 v16에서도 재현되는 실패와 이번 변경의 검증 결과를 별도 비교합니다. v17은 없는 기준 파일을 가짜 구현으로 대체하지 않습니다.
