# 기존 분석 작업 복구 모니터

이 명령은 이전 Manager가 등록한 작업의 복구 완료를 확인하는 전용 도구입니다.
`ANALYSIS_COMPLETE`로 종료되면 역할이 끝납니다. 다음 정규 스케줄을 감시하지 않습니다.
v15에서는 별도 `watch_cloud_schedule.py`가 다음 실행과 공개를 계속 관찰합니다.

```bash
venv/bin/python deploy/scripts/watch_cloud_schedule.py --start-at 2026-10-22T09:00:00+09:00 --publish-at 2026-10-22T12:00:00+09:00
```

이 명령은 15초마다 systemd 스케줄 서비스 상태, 지정 회차의 실제 Manager 기록·작업·단계,
지정 공개 시각의 편성 기록을 각각 표시합니다. 09시 이전에는 예약 대기를 정상적으로
표시하며, 09:05 이후 새 실행 기록이 없으면 START_UNCONFIRMED로 표시합니다.
이전 27개가 완료됐다고 새 회차 실행으로 판정하지 않습니다. 게시 기록이 존재하더라도
새 회차 실행이나 전체 분석 완료를 자동 통과로 판정하지 않습니다.
새 모델 호출·분석 재개·서비스 변경을 수행하지 않으며 Ctrl+C까지 계속 관찰합니다.
화면을 닫아도 스케줄 서비스 자체의 자동 작업은 계속됩니다.
결과는 `logs/schedule-watch/<시각>/report.json`, 관찰 이력은 `progress.jsonl`에 저장됩니다.
원격 세션을 닫은 뒤에도 모니터를 유지하려면 다음처럼 실행할 수 있습니다.

```bash
nohup venv/bin/python deploy/scripts/watch_cloud_schedule.py --start-at 2026-10-22T09:00:00+09:00 --publish-at 2026-10-22T12:00:00+09:00 > logs/cloud-schedule-watch.log 2>&1 &
```

`tail -f logs/cloud-schedule-watch.log`는 표시만 종료할 수 있고 서버 모니터는 남습니다.
중복 모니터가 필요하지 않으면 foreground와 background 중 하나만 선택하세요.

v14가 설치된 Oracle 체크아웃용 모니터 추가 파일입니다. 배포 패치의 버전을 바꾸지
않으며 기존 소스를 덮어쓰거나 서비스를 재시작하지 않습니다.

## 설치 및 실행

ZIP을 `/home/ubuntu/progcons-recovery-monitor.zip`으로 업로드한 후:

```bash
unzip -o /home/ubuntu/progcons-recovery-monitor.zip -d /home/ubuntu/progcons-news-cloud
cd /home/ubuntu/progcons-news-cloud
venv/bin/python deploy/scripts/watch_cloud_recovery.py --cycle 1
```

15초마다 읽기 전용 스냅샷을 조회합니다. 이미 등록이 끝난 Manager #1의 작업을
처음 조회 시 고정합니다. 현재 대상은 기존 27개 작업이며 이후 새 사이클과 섞지
않습니다. 이 모니터 자체는 모델 호출, Batch 제출·회수, 분석 재개, 게시, DB 변경,
서비스 시작·중지를 수행하지 않습니다. 기존 스케줄이 계속 실제 작업을 처리합니다.

완료된 작업은 집계만 표시하고 미완료 토픽의 상태 및 단계별 저장 요청을 표시합니다.
최대 다섯 개의 최근 전역 호출 이벤트는 참고 정보이며 정체 시계를 갱신하지 않습니다.
과거 Manager/Agent 오류와 완료 Batch 목록은 반복 출력하지 않습니다.

## 자동 종료 및 결과

- `ANALYSIS_COMPLETE` (exit 0): 고정 대상이 모두 ready 또는 명시적 excluded.
  제외 건수도 따로 표시합니다. 새 사이클 성공이나 메인 게시 검증을 뜻하지 않습니다.
- `FAILED` (exit 2): 대상이 모두 종료됐지만 실패한 토픽이 있음.
- `STALLED` (exit 3): 10분 동안 대상의 단계별 완료 건수 또는 종료 작업이 늘지 않음.
  호출 시도·폴링·queued/running 반복으로 정체 시계를 초기화하지 않습니다.
- `OBSERVATION_LIMIT` (exit 4): 최대 30분 관찰에 도달. 완료 예상 시간이나 실패 판정이 아닙니다.
- `MONITOR_ERROR` (exit 1): 조회 실패, 대상 누락 등으로 판정 불가.
- `MONITOR_INTERRUPTED` (exit 130): Ctrl+C로 모니터 종료.

어느 경우에도 서버 작업을 중지하지 않습니다. 현재 진행률만으로 완료 예정 시각을
추측하지 않습니다. CLI의 `--stall-minutes`, `--max-minutes`, `--interval`로 관찰
기준을 변경할 수 있습니다. 새 작업 등록 중인 Manager는 이 복구 모니터에서 거부합니다.

결과는 화면에 표시된 `logs/recovery-watch/<시각>/`에 자동 저장합니다.

- `report.json`: 최신 요약 및 종료 판정.
- `progress.jsonl`: 관찰 이력.
- `latest-snapshot.json`: 마지막 상세 스냅샷.

디렉터리 700, 파일 600 권한으로 생성합니다. 원본 프롬프트·응답·환경 파일은 수집하지
않습니다. 운영 스냅샷의 기존 자격증명 마스킹을 그대로 사용합니다.

테스트용 저장 스냅샷 조회는 `--from-json /절대경로/상태.json`이며 한 번 조회하고
종료합니다. 실시간 관찰을 검증한 것으로 간주하지 않습니다.
