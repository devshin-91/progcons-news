# Batch 단계별 독립 요청 등록

기존 코드는 토픽의 첫 기사에서 `BatchPending`이 발생하면 바로 종료했습니다. 결과를 회수한 뒤 두 번째 기사를 요청하면서 다시 Batch를 기다리는 방식이었습니다. 기사 프레임 판정과 댓글 묶음에서도 같은 일이 생겼습니다.

이 변경은 중립 기사 분석, 기사별 프레임 판정, 댓글 묶음의 독립 요청을 단계 안에서 모아 등록합니다. `BatchPending`만 보류하고 다음 입력을 준비합니다. 실제 오류나 안전 중단은 기존 정책대로 처리합니다. 완료된 결과는 즉시 기존 분석 캐시에 저장하고, 재개 시 동일 요청 키와 캐시를 재사용합니다. 종합·검증·댓글 문맥처럼 앞 단계 결과가 필요한 작업은 선행 결과를 기다립니다.

## 진행 중인 Oracle 작업에 적용

누적 패키지 `progcons-oracle-batch-fanout-fix.zip`은 업로드 원본과 이전 `progcons-oracle-pipeline-fix.zip` 적용 상태를 모두 인식합니다. 원본 파일이 따로 변경됐다면 덮어쓰지 않습니다. 적용기는 파일과 SQLite를 백업하고 기존 요청·Batch 식별자를 유지합니다.

```bash
cd /home/ubuntu
python3 -m zipfile -e progcons-oracle-batch-fanout-fix.zip .
cd /home/ubuntu/progcons-news-cloud
venv/bin/python ../progcons-oracle-batch-fanout-fix/apply.py --root "$PWD" --apply
venv/bin/python deploy/scripts/cloud_worker.py llm-batch-tick --prefetch
venv/bin/python deploy/scripts/monitor_cloud_pipeline.py
```

`--prefetch`는 이미 Batch 대기 중인 토픽도 한 번 재개해, 독립적인 나머지 기사/프레임/댓글 묶음을 대기열에 등록합니다. 기존 원격 요청은 재전송하거나 취소하지 않습니다. 새 등록 요청의 원격 제출은 기존 회수 타이머의 다음 tick에서 수행합니다. 출력이 `resume_status: busy`이면 다른 수집·분석 실행이 끝난 뒤 `--prefetch` 명령을 다시 실행합니다. 이 명령은 새 Manager 수집 회차를 시작하지 않습니다.

따라서 패치 직후 `queued` 요청 수가 늘어날 수 있습니다. 이는 기존 설정의 분석 대상 중 나중에 하나씩 요청하던 입력을 미리 등록한 것입니다. 모니터의 토픽별 단계·기사 ID로 어느 입력이 준비됐는지 확인할 수 있습니다. 전체 원격 요청은 설정된 Batch 크기에 따라 여러 묶음으로 나뉠 수 있습니다.

작업 시간 예산이 끝나면 이미 등록한 대표 대기 요청을 보존하고 미착수 입력은 다음 재개로 넘깁니다. 결과 회수 후 `queued`로 전환한 릴리스는 SQLite의 `routing_state.batch_resume_releases`에 보존하므로, 재개 시간 한도가 끝나도 다음 tick에서 계속 처리합니다. 이 키는 라우터 내부의 재개 목록이며 운영자가 직접 편집할 필요가 없습니다.

## 모니터

모니터는 토픽마다 스키마별 `completed / queued / submitted` 집계와 각 기사 ID의 요청 상태를 표시합니다. Batch 원격 조회 시각·건수와 공급자 설정도 함께 표시합니다. 이미 입력을 삭제한 오래된 요청의 기사 ID는 복구하지 않습니다. 새 요청과 아직 입력이 남은 기존 요청에는 기사 ID를 기록합니다.

로그의 `batch_stage_waiting`에는 단계, 전체 입력 수, 완료·대기·미착수·안전 제외 묶음 수가 남습니다. 진행 중인 토픽은 `AnalysisJob`과 요청 메타데이터로 조회하며, Agent 실행 당시 보고서를 덮어쓰지 않습니다. `/admin`의 원격 Batch 통합과 외부 접근 경로는 이번 변경에 포함하지 않습니다.

## 무료 공급자 설정

모니터의 `free_providers`는 키 존재 여부와 무료 계정 확인 값을 표시합니다. 현재 로그의 `free_tier_not_confirmed`는 Groq·Gemini 무료 모델을 소진한 것이 아니라 무료 자격 확인 설정 때문에 사용하지 않았다는 뜻입니다.

Groq의 키가 실제 Free Plan 계정용이고 Gemini 키가 결제 연결 없는 무료 프로젝트용임을 확인한 경우에만 `.env.worker`에서 다음 값을 사용합니다.

```dotenv
GROQ_FREE_PLAN_CONFIRMED=true
GEMINI_UNBILLED_PROJECT_CONFIRMED=true
```

이 패치는 계정의 과금 상태를 확인할 수 없으므로 확인 값과 키를 자동 변경하지 않습니다. Gemini 유료 비상 백업의 `GEMINI_PAID_API_KEY` 설정과 무료 프로젝트 확인은 별개입니다.

## 검증과 범위

실제 `OpinionAnalysisWorkflow`, 요청 상태 파일, `LunaBatchWorker` 제출·회수 코드를 연결한 회귀 검증에서 기사 3개와 댓글 25개를 처리했습니다. 원격 응답은 테스트 대역을 사용했습니다. 중립 기사 3개, 프레임 3개, 댓글 묶음 3개가 각 단계 안에서 함께 등록되고, 12개 요청이 중복 없이 6개 의존 단계로 처리된 뒤 전체 토픽 분석이 완료됐습니다. 기존 방식은 이 입력에서 기사·프레임·댓글 묶음마다 다음 등록을 기다려 더 많은 대기 구간을 만들었습니다.

이미 제출된 요청 보존, 일부 결과의 즉시 체크포인트 저장, 재개 예산 초과 복구, 댓글 대기 후 안전 중단도 검증합니다. 무료 우선과 Luna Batch 정책은 유지합니다. 외부 Batch의 대기 시간이나 정시 게시를 보장하는 변경은 아닙니다. 실제 Oracle 서버의 적용은 운영자가 위 명령으로 수행합니다.
