# Oracle v18 — 실행 기록 #4 오류 처리와 기존 작업 재개

## 제공된 증거에서 확인한 상태

입력: `cycle4-evidence-20261022-163601.zip`, 관측 시각 2026-10-23 01:36:01 한국시간.

* v17의 `stop_workers → ensure_idle → install_files → migrate_context → compile → refresh_status`는 모두 완료됐습니다. 적용 결과는 `installed`, `workers_restarted=false`입니다. 서비스 중지는 설치 절차의 결과입니다.
* Manager #4는 `completed_with_errors`, 7개 Agent는 모두 `completed`입니다. 별도 분석 작업은 릴리스 18~24의 **31개 전부 waiting_batch**입니다. 이 31개를 실패로 간주해 새 분석을 시작하면 안 됩니다.
* Manager 오류 6개는 경제·사회·문화·IT과학·스포츠 브리핑 5개와 주요 이슈 편집 1개가 `BatchPending`을 일반 실패로 기록한 경우입니다.
* 현재 LLM 집계에서 `EditionBriefing`은 완료 11개, `MainSelection`은 완료 3개입니다. 해당 유형에 대기/실패 집계가 없습니다. 따라서 #4에서 대기로 기록했던 결과가 도착한 뒤 편집 저장 단계가 이어지지 않았을 가능성이 있습니다. 각 요청의 정확한 상태와 입력 일치는 적용 시 서버의 로컬 요청 행으로 확인합니다.
* 전역 집계의 완료 1,487개·실패 7개·제출 73개·free_retry 2개는 여러 회차를 합친 수치입니다. 실패 7개를 전부 #4 실패로 재시도하지 않습니다. 당시 유료 백업 시도 장부는 비어 있었습니다.

| 분야 | 릴리스 | #4 분석 작업 |
| --- | ---: | ---: |
| 정치 | 18 | Batch 대기 1 |
| 국제 | 19 | Batch 대기 2 |
| 사회 | 20 | Batch 대기 3 |
| 경제 | 21 | Batch 대기 1 |
| 문화 | 22 | Batch 대기 8 |
| 스포츠 | 23 | Batch 대기 8 |
| IT·과학 | 24 | Batch 대기 8 |

## 수정 내용

1. 분야 브리핑·메인 편집은 `BatchPending`과 로컬 시간 예산 종료를 `waiting/queued`로 보존합니다. 정상 대기를 오류 목록에 추가하지 않습니다.
2. 편집 요청 전에 정확한 호출 인자와 대상 fingerprint를 로컬 영속 대기열에 기록합니다. 분석 재개 작업과 CLI의 Batch 재개 경로가 완료 응답을 소비하고, 이미 게시한 새 분석에 대한 편집도 이어갑니다. Agent 대신 Manager 역할이 처리합니다.
3. 완료 응답은 로컬에서 검증·저장합니다. 기존 fingerprint의 브리핑을 덮어쓰지 않고, 메인은 별도 `MainEditionSnapshot`에 반영합니다. Manager의 원래 실행 보고·오류 이력은 변경하지 않습니다.
4. 더 최신 Manager가 소유한 편성, 더 최신 게시물이 반영된 입력, 더 최신 편집을 오래된 응답으로 덮어쓰지 않습니다. 이전 결과는 `superseded`로 남깁니다. 공개 예정 시각 이전에 메인 결과를 공개하지 않습니다.
5. #4의 과거 오류를 복구할 때는 당시 시각의 저장된 게시 자료로 요청을 재구성합니다. 설치된 GPT 파서가 만든 요청 키가 원래 키와 정확히 일치해야 기존 응답을 사용합니다. 완료 시 options가 지워진 v16 요청도 이렇게 검증할 수 있습니다. 일치하지 않으면 재호출하지 않고 `skipped`로 남깁니다.
6. #4에 속한 릴리스만 복구 대상으로 선택합니다. `running`만 `queued`로 전환하고, 대기 작업의 원래 요청 키·완료 결과·다른 회차의 실패 작업은 보존합니다. 재개 의도를 먼저 기록해 중간 종료 후에도 이어받을 수 있습니다.
7. 운영 진단 화면의 단계 집계는 release/cycle을 구분하며, 선택 복구의 실패 원본은 `historical_llm_stages`로 분리합니다. 편집 큐 상태는 `llm.editorial`, 회차별 `editorial_counts`로 확인할 수 있습니다.

v17의 모델 영구 제외, 무료 모델 재시도, 선택 실패 복구, Batch 대기 상한 7,200초와 종료 확인 후 유료 백업 전환을 모두 포함하는 누적 패치입니다.

## 적용과 #4 자동 재개

ZIP을 운영 checkout 위에 직접 풀지 마세요. ZIP이 있는 디렉터리에서:

```bash
unzip progcons-provider-fix-v18.zip -d /home/ubuntu/progcons-provider-fix-v18

python3 /home/ubuntu/progcons-provider-fix-v18/deploy/scripts/apply_provider_v18.py \
  --root /home/ubuntu/progcons-news-cloud --cycle 4
```

위 명령은 실행할 단계를 보여 줍니다. 적용과 재시작까지 진행하려면:

```bash
python3 /home/ubuntu/progcons-provider-fix-v18/deploy/scripts/apply_provider_v18.py \
  --root /home/ubuntu/progcons-news-cloud --cycle 4 --apply --restart
```

실행 순서:

1. 로컬 워커·타이머 정지 및 자동 시작 등록 해제, 중복 워커 확인.
2. 로컬 라우팅 SQLite online backup, 파일 체크섬 검증·원본 백업.
3. v18 파일 설치, 추가 SQLite 테이블 초기화와 기존 요청 연결.
4. #4 복구: 기존 요청 유지, 중단 소유 작업만 재등록, 기존 편집 응답의 키 검증·로컬 반영.
5. 문법 확인, 상태 갱신, API 재시작, 통합 스케줄러 재시작.

복구 스크립트 자체는 공급자 API를 호출하지 않습니다. **워커 재시작 이후** 기존 Batch 상태 조회, 대기 상한에 따른 취소/백업, 미완료 분석과 새 게시물의 편집은 기존 비용·호출 제한에 따라 실행됩니다. Manager #4를 다시 시작하거나 기사·댓글을 재수집하지 않습니다. 통합 스케줄러의 이후 정규 회차 예약은 정상적으로 유지됩니다.

설정·키와 PostgreSQL 데이터는 초기화하지 않습니다. `init-db`가 필요하지 않습니다. `--restart`를 생략하면 복구 후 정지 상태로 남습니다. 중간 단계가 실패하면 이후 단계와 재시작은 실행하지 않습니다.

이 누적 ZIP은 설치된 전체 프로젝트용 패치입니다. v16 ZIP에 포함되지 않았던 `reader_briefing_service.py`는 확보한 기준 소스로 작성했으므로, 설치기는 해당 파일의 원본 해시도 확인합니다. 다른 로컬 버전이면 **파일 쓰기 전에** `base_source_mismatch`로 중단합니다. 이 경우 강제 덮어쓰기 대신 해당 파일을 기준으로 병합해야 합니다.

## 결과 확인

```bash
cd /home/ubuntu/progcons-news-cloud
systemctl is-active progcons-api.service progcons-cloud-schedule.service
venv/bin/python deploy/scripts/watch_cloud_recovery.py --cycle 4 --once
venv/bin/python deploy/diagnostics/cloud_pipeline_report.py --root "$PWD"
```

* 적용 보고: `logs/provider-v18/<시각>/apply-report.json`
* #4 복구 보고: `logs/batch-verification/<시각>-recover-cycle-4/report.json`
* 백업: `logs/provider-v18/<시각>/routing-before.sqlite3`, `logs/provider-patch/<시각>/`

복구 보고의 `waiting_batch_preserved`, `running_requeued`, `editorial.targets[].verified/attached/skipped`, `editorial.result_application`을 확인합니다. 입력 재구성이 불가능한 작업은 결과를 잘못 붙이거나 다시 과금하지 않습니다. `superseded`는 더 최신 입력/편성이 있어 오래된 편집을 적용하지 않은 상태입니다.

#4의 원래 `completed_with_errors`와 당시 오류 6개는 실행 이력으로 남습니다. 현재 편집 큐 상태와 분석 작업 상태를 함께 봐야 합니다. 설치 성공이나 Manager 실행 종료를 전체 분석 완료로 판정하지 마세요. Batch 취소 완료·공급자 응답·최종 게시 완료 시각은 보장하지 않습니다.

이미 설치한 v18에서 정지 상태로 #4 복구만 다시 실행하려면:

```bash
venv/bin/python deploy/scripts/recover_cycle.py --cycle 4
venv/bin/python deploy/scripts/recover_cycle.py --cycle 4 --apply
```

반복 실행해도 이미 저장된 브리핑과 완료 분석을 덮어쓰거나 대기 Batch를 다시 제출하지 않습니다. `failed` 작업의 강제 재시도는 이 명령의 대상이 아닙니다. v17의 선택 복구 명령을 필요 대상에만 별도로 사용합니다.

## 검증과 한계

기능·안전성 집중 검사 **157개 통과**, 넓은 회귀 검사 **440개 통과·13개 실패**입니다. 실패 13개는 이전 기준에서도 동일하게 재현되며 추가 실패는 없습니다. 최종 변경 후 대상 검사 90개도 통과했습니다. Ruff와 문법 검사를 통과했습니다.

정확한 테스트 수·JUnit·이전 기준과의 실패 비교는 `docs/validation/provider-v18/VALIDATION.json`에 기록합니다. 합성 데이터로 실제 저장·재개 경로, 복구 반복, 대기·시간 예산·입력 변경·더 최신 편성, 요청 키 검증과 기존 결과 보존을 확인했습니다.

이 환경에서 실제 Oracle 적용·실제 공급자 API·청구·최종 #4 게시 완료는 실행하지 않았습니다. 제공된 v16 ZIP은 전체 소스가 아니므로 보조 기준 소스와 합쳐 검사했습니다. 기존 기준에서도 발생하던 fanout/진단 테스트 실패와 누락된 `free_discovery`로 인한 전체 프로젝트 테스트 수집 한계는 그대로 구분합니다. 기존 실패가 이번 패치에서 해결됐다고 간주하지 않습니다.

## 파일 롤백

워커를 정지하고 실제 파일 백업 경로를 지정합니다.

```bash
sudo python3 /home/ubuntu/progcons-provider-fix-v18/deploy/scripts/pause_cloud_workers.py \
  --root /home/ubuntu/progcons-news-cloud
venv/bin/python /home/ubuntu/progcons-provider-fix-v18/deploy/scripts/install_provider_patch.py \
  --root /home/ubuntu/progcons-news-cloud --restore /실제/파일백업/경로
```

기본 롤백은 파일만 복구합니다. 추가 SQLite 테이블은 이전 코드에 영향을 주지 않습니다. 설치 후 새 완료 결과가 생겼다면 과거 SQLite 백업으로 되돌리지 마세요. 복구 이후 결과·연결을 잃을 수 있습니다.
