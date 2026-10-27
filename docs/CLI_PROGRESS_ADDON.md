# v15 CLI 수집 진행 표시 추가

이 ZIP은 실행 중인 v15 서버에서 CLI 모니터만 갱신합니다.
`deploy/scripts/watch_cloud_schedule.py`와 새 `src/progcons/schedule_display.py`가 실행 파일입니다.
서비스 재시작·DB 수정·분석 재개·모델 호출은 수행하지 않습니다.
기존 CLI 모니터만 Ctrl+C로 종료한 뒤 파일을 배치하고 다시 실행합니다.
전체 `apply_cloud_pipeline_update.py`는 이 추가 파일에 사용하지 않습니다.

```bash
unzip -o /home/ubuntu/progcons-cli-progress-v15-1.zip -d /home/ubuntu/progcons-news-cloud
cd /home/ubuntu/progcons-news-cloud
venv/bin/python deploy/scripts/watch_cloud_schedule.py --start-at 2026-10-22T09:00:00+09:00 --publish-at 2026-10-22T12:00:00+09:00
```

CLI는 지정한 회차의 7개 분야별 상태·단계·최종 기록 시각, 수집 성공 소스와
수신/신규 저장 합계, 댓글 대상 기사 조회 진행, 무료 탐색 공급자·모델,
댓글 수집 완료 및 토픽 후보 수를 표시합니다. 토픽 후보는 분석 작업 등록 건수와
구별합니다. 수집 합계는 각 소스 보고 수치의 합계이며 고유 기사 수로 간주하지 않습니다.
기록된 최근 단계와 현재 Agent 단계의 시각을 함께 보여줍니다.

대상 회차의 오류는 표시하며 이전 회차의 오류는 가져오지 않습니다. 검색 입력,
원문, 응답 본문, 키는 추가 모니터 보고서에 복사하지 않습니다. 기존 worker 스냅샷의
자격증명 마스킹도 유지합니다.

15초마다 갱신하고 `logs/schedule-watch/<시각>/report.json` 및 `progress.jsonl`에
Agent 진행 내역도 저장합니다. Ctrl+C는 모니터만 종료합니다.
12시 공개의 실제 성공과 전체 분석 완료 여부는 별도 검증이 필요합니다.
