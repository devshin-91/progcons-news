# 0.16.36: 10회차 로그 분석과 API 복구

현재 0.16.42의 두 분야 병렬 분석·키 전체 TPM/RPM·서버 한도는 [15·16회차 수정](CYCLE15_16_PARALLEL_ANALYSIS.md)을 따른다. 아래 이전 버전 원인과 검증 기록은 유지한다.

> 아래는 10회차·0.16.36 당시 진단과 구현 기록이다. 가중 시간 배분·댓글 7750 상한·전체 작업 순차 설명은 현재 동작이 아니다. 현재 제한·수집 병렬·댓글 재시도는 [0.16.39 수정](CYCLE12_TIMEOUT_ANALYSIS.md)을 따른다.

분석 자료: 2026-10-03의 Manager 및 정치·국제·사회·경제·문화·스포츠·IT·과학 10회차 JSONL 로그 8개와 운영자 화면. 시각은 KST다. 현재 적용·순서·시간표는 [Agent 안내](CATEGORY_AGENTS_UPGRADE.md), [3시간 시간표](LIVE_BRIEFING_UPDATE.md)를 따른다.

## 로그로 확인한 사실

Manager는 16:02:41에 시작했고 16:09:09.073–16:09:09.920 사이에 7개 Agent를 모두 생성했다. 순차 실행이 아니다. 모든 분야 분석도 16:31:53경 함께 재개됐다. 정치·사회·스포츠는 17:54:09경 시간초과로 종료됐다.

| 분야 | 관측 API 호출 | 요청 승인 대기 합계 | 가장 긴 승인 대기 |
| --- | ---: | ---: | ---: |
| 정치 | 92 | 62.89분 | 562.69초 |
| 국제 | 32 | 27.68분 | 119.52초 |
| 사회 | 92 | 67.19분 | 564.34초 |
| 경제 | 38 | 35.81분 | 114.02초 |
| 문화 | 81 | 64.53분 | 310.12초 |
| 스포츠 | 91 | 75.45분 | 567.48초 |
| IT·과학 | 62 | 63.42분 | 572.75초 |

대기는 같은 Agent의 `api_queued`부터 이어지는 `api_request`까지 측정했다. 문화의 재시도 1건은 새 queued가 없어 대기 표본 80건이다. 실패해 호출을 시작하지 못한 대기와 기록되지 않은 구간은 포함하지 않는다. Agent 사이 시간이 겹치므로 합계를 전체 벽시계 시간으로 더하면 안 된다. HTTP 응답 완료 이벤트가 없어 정확한 호출 처리 시간은 분리할 수 없다.

Manager Sol 검색은 최종 사용 397,110 + 요청 113,311로 500,000 TPM을 넘었고 총 3번 시도했다. 문화 Luna 검색에도 429 재시도가 있었다. 승인 대기 병목과 실제 TPM 오류는 확인했지만, 이전 로그만으로 각 대기가 요청 슬롯·TPM 예약·cooldown·상태 잠금 중 어느 원인인지 모두 구분할 수 없다. 새 `api_waiting.reason`과 `api_state_wait`로 이를 구분한다.

사회 topic 7714는 `CommentBatchAnalysisOutput`의 JSON이 닫히기 전에 끝나는 EOF 검증 오류였다. 나머지 일반 파싱 오류는 기존 문자열만으로 출력 상한·최종 출력 누락·스키마 위반을 특정할 수 없다. 경제·문화·스포츠·IT·과학의 WinError 5는 `logs/openai-state/*.tmp`를 공유 JSON으로 교체하는 곳에서 발생했다. 어떤 프로그램이 Windows 파일을 잠갔는지는 로그만으로 확정할 수 없다.

로그에는 0.16.35의 `execution_stage_start`, `api_response` 진단 이벤트가 없고, READY 일부가 있는 릴리스도 `published=false`였다. 해당 실행의 정확한 코드 버전·설정은 기록되지 않았으므로 확정할 수 없다. 현재 버전은 `runtime-info`와 Manager `runtime_info` 이벤트에 버전·모듈/Python 경로·SDK·순서·주기·API 제한을 기록한다.

## 0.16.36 당시 처리

| 경로 | 수정 |
| --- | --- |
| Agent 경쟁 | 기본 7개 전체 순차 완료. 정치 → 국제 → 사회 → 경제 → 문화 → 스포츠 → IT·과학. 앞 프로세스 종료 확인 후 다음 시작 |
| 시간 예산 | 3시간 회차·최대 165분 분야 작업. 네 지속 분야에 2배 가중치로 예산 배정, 빠른 분야의 잔여 시간 이월 |
| 메뉴 편집 | Manager만 주요 이슈와 분야 통합 브리핑 편집. 분야 완료 직후 그 분야만 갱신. Manager 확정이 없는 날에도 Agent 글을 주요 메뉴에 자동 게시하지 않음 |
| 구조화 응답 | 완료 상태·거절·최종 출력·strict 스키마 확인. 상태와 모델·스키마·사용량·대기/호출 시간·검증 유형을 원문 없이 기록 |
| 댓글 출력 | 논리 배치 30개는 API에서 기본 15개씩 선제 분할. Luna reasoning=none일 때 작은 배치의 출력 예약도 줄임. 공유 시간 예산·최대 3호출·댓글 ID·이슈 맥락 유지 |
| 실패 응답 | 구조 불일치·출력 중단에는 제한된 간결 재작성 또는 분할. 거절·필터는 재시도하지 않음. EOF는 `json_truncated`로 구분 |
| Windows 공유 상태 | 교체 JSON 대신 짧은 SQLite 트랜잭션. 상태 DB 잠금도 요청 예산 내 대기. 실제 승인 저장이 실패하면 API를 호출하지 않음 |
| 완료 후 상태 정리 | 종료 점유 표식으로 API 슬롯을 회수. 정리 저장 실패가 정상 응답을 버리지 않도록 처리. 불확실한 토큰 사용은 해당 모델의 한 분 예약으로 보수적으로 유지 |
| 중지 | 실제 프로세스 트리 종료 뒤 DB 상태 정리. 완료·READY는 유지하고 미완료는 중단/실패. 관리자 상태는 5초 확인, 보고서 60초 갱신 |

이전 JSON의 예약·cooldown은 초기 SQLite 저장에 이관하고 원본 파일은 보존한다. 기존 JSON worker가 살아 있으면 이관을 거부하므로 구버전 GPT 작업을 종료한 뒤 새 버전을 시작한다. 상태 폴더를 삭제하거나 파일 권한 검사를 우회하지 않는다.

15개 분할은 긴 출력 실패와 재시도를 줄이는 선택이며 입력 맥락이 두 번 들어가는 비용은 있다. 토큰 절감의 다른 축은 변경 없는 family 분석 생략과 성공 아티팩트·기사/댓글 캐시 재사용이다. 같은 API 계정을 쓰는 외부 호스트·다른 앱까지 이 로컬 대기열이 통제하지는 않으므로 실제 429는 제한된 재시도와 로그로 처리한다.

## 기존 성공 결과와 릴리스 복구

10회차 당시 국제 138은 READY 1건·실패 1건, 문화 141은 READY 6건·실패 2건, IT·과학 144는 READY 6건·실패 1건·게시 제외 1건이었다. 모두 당시 `published=false`였다. 중단된 정치·사회·스포츠와 경제 139는 최신 DB 상태를 확인해야 한다.

```powershell
python -m progcons.cli background status all
python -m progcons.cli inspect-feed 138
python -m progcons.cli inspect-feed 139
python -m progcons.cli inspect-feed 141
python -m progcons.cli inspect-feed 144
```

실행 중인 Agent와 복구 worker를 겹치지 않는다. 종료 확인 뒤 실패 작업은 `retry-feed ID --progress`, 시간 제한을 넘긴 중단 running/queued는 `resume-feed ID --progress`를 사용한다. 최근 running은 재개를 거부한다. 기존 성공 분석은 재사용하고 새로 완료된 글만 추가한다. 이미 저장한 READY는 실패 작업이 남아도 게시할 수 있다. 분석 입력 해시가 달라진 실패 작업은 과거 입력을 강제로 재사용하지 않고 다음 회차의 새 후보로 분석한다.

복구 명령은 필요한 실패 분석과 통합 브리핑에서 API를 사용할 수 있다. 원문 보관 기간이 지난 입력은 새 분석이 불가능할 수 있으나 저장 성공 아티팩트는 유지한다. 과거 오류 보고서는 삭제하지 않는다. [전체 복구 안내](FEED_RECOVERY.md)를 참고한다.

## 검증과 공식 API 참고

실제 spawn·임시 SQLite·Streamlit AppTest·대시보드 DOM·실제 OpenAI SDK의 MockTransport로 검사한다. 유료 OpenAI 호출, Windows 실기기와 운영 PostgreSQL 부하는 이번 환경에서 실행하지 않았다. [검증 기록](CATEGORY_AGENTS_VALIDATION.md)에 결과를 기록한다.

API 동작 참고: [Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs), [Rate limits](https://developers.openai.com/api/docs/guides/rate-limits), [웹 검색](https://developers.openai.com/api/docs/guides/tools-web-search).
