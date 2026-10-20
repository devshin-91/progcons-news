# 0.16.39: 12회차 시간초과 원인과 복구

이 문서는 **0.16.39 당시** 분석·기본값의 기록이다. 현재 0.16.42의 두 분야 병렬 분석과 공유 TPM/RPM은 [15·16회차 수정](CYCLE15_16_PARALLEL_ANALYSIS.md)을 따른다.

분석 기준: 2026-10-03 KST, 사용자가 첨부한 12회차 분야 Agent JSONL 로그 7개. 실행 버전은 0.16.38, Windows, OpenAI SDK 3.20.0이었다. 이번 첨부에는 Manager 자체 로그가 없어 Manager의 정확한 시작 시각과 최초 준비 소요시간은 확정하지 않는다. Agent 로그의 `agent_stopped(actor=manager)`와 해당 버전의 Manager 코드를 대조했다. 원본 로그는 수정하지 않았다.

## 게시를 막은 원인

0.16.38은 `CATEGORY_AGENT_TIMEOUT_MINUTES=165`를 **각 Agent의 165분**으로 적용하지 않았다. 전체 회차의 잔여 예산과 구간 종료 2분 전 중 짧은 값을 취한 뒤, 지속 분야에 가중치 2·나머지에 1을 배정했다. 늦게 시작한 21–00시 회차에서는 정치에 약 18.8분만 배정됐다. 기사·댓글 수집과 family 등록을 끝내고 실제 분석에 들어갈 때는 약 3.5분만 남았다. 스포츠는 분석 진입 약 0.166초 뒤 종료됐다. Manager가 직접 프로세스를 종료했으며, OpenAI의 계정 차단으로 설명되는 로그가 아니다.

| 분야 | Agent 시작 | 분석 진입 | Manager 종료 | 전체 실행 | 분석에 남은 시간 |
| --- | --- | --- | --- | ---: | ---: |
| 정치 | 22:14:19 | 22:29:35 | 22:33:07 | 약 18.8분 | 약 3분 32초 |
| 국제 | 22:33:12 | 22:44:17 | 22:52:00 | 약 18.8분 | 약 7분 43초 |
| 사회 | 22:52:11 | 23:06:27 | 23:10:52 | 약 18.7분 | 약 4분 25초 |
| 경제 | 23:10:58 | 23:19:25 | 23:29:44 | 약 18.8분 | 약 10분 19초 |
| 문화 | 23:29:50 | 23:37:12 | 23:39:10 | 약 9.3분 | 약 1분 58초 |
| 스포츠 | 23:39:24 | 23:48:41.209 | 23:48:41.375 | 약 9.3분 | 약 0.166초 |
| IT·과학 | 23:48:53 | 23:55:16 | 23:58:00 | 약 9.1분 | 약 2분 44초 |

정치·국제·사회의 첫 이슈는 분석 도중 종료됐고, 경제는 세 이슈가 댓글 출력 실패로 반려된 뒤 네 번째 분석 중 종료됐다. 문화 7767과 IT·과학 7787은 READY까지 도달했다. 댓글 최소 50개 기준 때문에 선택되지 않은 후보와, 선택됐지만 중간에 종료된 작업은 구분해야 한다. 이 회차의 정치 4개·국제 2개·사회 7개·경제 4개는 이미 댓글 조건을 통과해 분석 큐에 들어간 작업이다.

## API 대기와 출력 오류

7개 로그에서 API 정상 구조화 응답은 164개다. 기록된 API 오류 8개는 국제 2개·경제 6개의 `CommentBatchAnalysisOutput / max_output_tokens`다. 출력이 7,750토큰 상한에서 중단됐고 reasoning 사용은 0이었다. 이 로그에는 API 429·403·인증 실패·`APITimeoutError`가 없다. 승인 대기는 대체로 0초대, 관측 최대 약 7.8초였다. 이 로그만으로 계정의 다른 시간대 사용량까지 판단하지는 않는다.

0.16.38은 논리 댓글 30개를 15개씩 나누면서 출력 상한을 12,000에서 7,750으로 축소했다. 두 하위 요청이 최대 3호출을 공유해서, 앞 배치에서 재시도하면 뒤 배치의 복구 여유가 줄었다. 이미 나눈 15개가 잘린 경우 동일 크기를 다시 요청해 실패를 반복했다. 첫 하위 요청의 성공 결과도 논리 30개가 모두 끝나기 전까지 저장하지 않았다.

0.16.39에서는 실제 공개 분석 배치를 최대 15개로 저장·체크포인트한다. 실패한 배치만 재귀적으로 더 작게 나누고, 각 하위 요청의 재시도 횟수는 별도로 계산한다. 모든 분할·대기·호출은 원래 요청의 600초 예산을 공유하며 총 호출 수도 댓글 수 × 재시도 상한으로 제한한다. 성공한 이전 배치와 기사 분석은 재시도 때 재사용한다. 출력 상한은 설정값(기본 12,000)을 유지하고 모든 댓글 ID·기사 맥락·출처 검증은 계속 요구한다. 거절·콘텐츠 필터·잘못된 반환 ID를 성공으로 간주하지 않는다.

| 제한 | 기본값 | 0.16.39 적용 범위 |
| --- | ---: | --- |
| `CATEGORY_AGENT_TIMEOUT_MINUTES` | 165분 | 실제 Manager 시작부터 탐색·공통 준비·수집·등록·분석의 **전체 회차**. 분야별 배분·구간 끝 조기 종료 없음 |
| `AGENT_SEARCH_TIMEOUT_SECONDS` | 120초 | Agent의 사전 탐색 한 번. Manager 사전 탐색은 전 분야 공통 120초. 실패해도 config 검색어로 수집 |
| `OPENAI_REQUEST_TIMEOUT_SECONDS` | 120초 | 일반 API HTTP I/O timeout. 요청 전체 예산의 잔여시간보다 길게 설정하지 않음 |
| `OPENAI_REQUEST_WAIT_SECONDS` | 600초 | 구조화 요청의 승인 대기·HTTP·재시도·하위 댓글 분할 합계. 회차 잔여시간이 더 짧으면 그 시간까지 |
| Agent 종료 정리 | 15초 | 회차 예산 종료 후 체크포인트·완료 보고를 기다리는 유예. 이후 실제 프로세스 종료 |
| Manager 분야 브리핑 | 최대 60초 | 해당 분야 종료 직후, 회차 잔여 예산 안에서 작성. 이전 숨은 15초 제한 제거 |
| Manager 마지막 주요 편집 | 회차 예산 종료 후 최대 120초 | 종료 정리·마지막 편집의 제한된 여유. 실패해도 완료 게시물 유지 |
| 뉴스 제공처 공통 대기 | 최대 120초/요청 | HTTP 요청 간격·429/503 Retry-After 대기. OpenAI 대기와 별도 오류로 기록 |

`api_wait_seconds=600`을 늘려야만 게시가 되는 상태는 아니다. 이 회차에서는 그 예산을 소진한 증거가 없다. 출력 실패를 반복하지 않고, Manager의 조기 종료를 제거하는 수정이 우선이다. HTTP timeout은 SDK의 I/O 제한이므로 정확한 전체 경과시간 제한과 다를 수 있으며 최종 회차 종료는 부모 프로세스가 보장한다. 3시간 내 모든 이슈 분석 완료를 보장하는 설정은 아니다.

## 수집 병렬·분석 순차

기본값은 `CATEGORY_COLLECTION_WORKERS=2`, `CATEGORY_AGENT_EXECUTION_MODE=sequential`, `OPENAI_MAX_CONCURRENT_REQUESTS=1`이다. 탐색·기사·댓글·군집 단계는 최대 두 분야까지 함께 진행한다. 사전 웹 탐색의 GPT 요청도 기존 공통 API 동시 1개·TPM 예약을 따른다. 전 분야 수집이 끝난 뒤 Manager가 family를 한 번 등록한다. 이후 **정치 → 국제 → 사회 → 경제 → 문화 → 스포츠 → IT·과학** 분석·완료 보고를 차례로 진행한다. 현재 분석 단계가 끝나고 Manager의 분야 브리핑 갱신과 프로세스 종료 확인이 끝나야 다음 분석을 재개한다.

수집 종료를 기다리는 이유는 분석 큐의 입력 해시를 확정하기 위해서다. 분석 도중 다른 분야 수집이 같은 기사·댓글을 변경하면 입력 변경 검증 실패가 생길 수 있다. `CATEGORY_COLLECTION_WORKERS=0`은 탐색·수집부터 분야 전체를 차례로 실행하는 옵션이다. 이 옵션도 조기 종료·가중 배분은 사용하지 않는다.

기사·댓글 HTTP 수집 자체는 OpenAI TPM을 소비하지 않지만 제공처 요청 한도는 별개다. 같은 호스트·로그 경로의 모든 분야가 NAVER/Daum/Google별 요청 시작 간격을 공유한다. 기본 간격은 0.25초이며 429/503의 `Retry-After`도 공유한다. 짧은 SQLite 트랜잭션만 사용하고 네트워크 대기 동안 DB 잠금을 유지하지 않는다. API 일일 한도와 다른 앱·다른 호스트의 사용량까지 통제하는 장치는 아니다. Google RSS의 보장된 요청량을 가정하지 않는다.

분석 두 분야 동시 실행은 기본으로 켜지 않았다. Agent 두 개와 HTTP GPT 두 개는 서로 다른 설정이다. Agent 병렬 모드에서도 `OPENAI_MAX_CONCURRENT_REQUESTS=1`이면 실제 API 호출은 한 번씩 승인된다. 이를 2로 늘리는 것은 이번 조기 종료·출력 오류의 해결책이 아니며 추가 부하 측정이 필요하다.

## 이전 단일 파이프라인과 비교

보관된 `progcons-news-poc-v0.16.24-github-ready.zip`의 실제 코드와 0.16.38을 비교했다. 버전명과 `src/progcons/__init__.py`를 확인했고, 단일 파이프라인·GPT 클라이언트·게시·설정을 대조했다.

| 부분 | 0.16.24 단일 파이프라인 | 0.16.38에서 생긴 차이 | 0.16.39 |
| --- | --- | --- | --- |
| 실행 제한 | Agent 부모의 분야별 강제 종료 없음 | 구간 경계 제한과 분야별 가중 예산으로 중도 종료 | 실제 시작부터 공통 165분, 소프트 체크포인트·최종 부모 종료 |
| family 정리 | 해당 수집 결과 등록 때 한 번 | 분야별 등록 때 전체 역사 family 정리 반복 | 병렬 수집 후 한 번. 등록 소요시간도 자체 이벤트로 기록 |
| 구조화 호출 | SDK `responses.parse`, 명시 출력 상한 없음 | 엄격한 완료 상태 검증, 작은 댓글 출력 상한·공유 3호출 | 완료 검증 유지, 실패 배치 축소·독립 재시도·공통 시간 예산 |
| 댓글 캐시 | 논리 배치 완료 뒤 저장 | 논리 30개 전체를 기다려 저장 | 실제 최대 15개 배치 완료마다 저장 |
| 공개 확정 | 릴리스 작업 끝의 최종 상태 확인 | 중도 종료 전 READY 글의 공개 확정 지연 가능 | 아티팩트·작업 READY·릴리스 공개를 한 트랜잭션에 확정, 각 완료 글 직후 캐시 갱신 |

기사 사실 추출·근거 검증·기사 관점·이슈 종합·댓글 분석이라는 기존 단계가 빠져서 게시가 안 된 것은 아니다. 운영 제한과 응답 처리의 회귀다. family 등록 대기는 이 회차에서 분야당 약 100–150초였으며 GPT 호출 대기가 아니다. 한 번으로 줄여 반복 소요를 없앴지만 역사 데이터 전체 정리 자체의 비용은 남는다. API 이벤트의 `budget_scope=request/cycle`은 요청 예산과 회차 예산 중 적용된 범위를 구분한다.

## 조회할 ID 전부

회차 ID는 **12**다. 스포츠 릴리스 ID는 첨부 로그에 없다. IT·과학의 실제 릴리스는 **150**이며 이를 스포츠 ID로 추측하면 안 된다. 시작된 이슈 외의 선택된 전체 목록과 job ID는 DB `inspect-feed`로 확인한다. 후보 70개 전부를 아래 범위로 조회할 수 있다.

| 분야 | 확인된 release_id | 발견된 topic_id 전체 | 분석 시작이 확인된 ID | READY 확인 |
| --- | ---: | --- | --- | --- |
| 정치 | 145 | 7727–7736 | 7728 | 없음 |
| 국제 | 146 | 7737–7746 | 7741 | 없음 |
| 사회 | 147 | 7747–7756 | 7747 | 없음 |
| 경제 | 148 | 7757–7766 | 7757, 7759, 7760, 7765 | 없음 |
| 문화 | 149 | 7767–7776 | 7767, 7768 | 7767 |
| 스포츠 | 로그에 없음 | 7777–7786 | 시작 이벤트 없음 | 없음 |
| IT·과학 | 150 | 7787–7796 | 7787, 7788 | 7787 |

```powershell
python -m progcons.cli manager-report --cycle-id 12
$categories = @('politics','international','society','economy','culture','sports','tech_science')
foreach ($category in $categories) {
    python -m progcons.cli agent-report $category --cycle-id 12
}
145..150 | ForEach-Object { python -m progcons.cli inspect-feed $_ }
7727..7796 | ForEach-Object { python -m progcons.cli inspect-topic $_ }
python -m progcons.cli list-feeds --limit 100 --briefing-date 2026-10-03
```

출력이 많으면 `inspect-feed`와 `inspect-topic`의 출력을 각 ID별 JSON 파일로 리디렉션할 수 있다. 이 조회에는 GPT 요청이 없다. Manager 자체 로그를 가지고 있다면 `manager-logs --cycle-id 12 --lines 1000`도 확인한다. Agent 상세 로그는 `agent-logs politics --cycle-id 12 --lines 1000`처럼 분야를 바꿔 조회한다.

## 적용과 기존 작업 복구

[데이터 보존 절차](UPGRADE_DATA_PRESERVATION.md)에 따라 기존 `.env`·DB·logs·data·볼륨·백업을 유지한다. 같은 회차를 삭제하거나 다시 만들어 복구하지 않는다. 실행 중인 schedule/manager/research 등 GPT 작업을 종료한 뒤 코드 교체·기존 가상환경 설치를 진행한다. DB 스키마 변경은 없다.

```powershell
python -m progcons.cli background status all
python -m progcons.cli background stop schedule
# 독립 Manager 또는 연구 실행 중이면 해당 작업도 중지
# python -m progcons.cli background stop manager
# python -m progcons.cli background stop research
# 코드 교체 후:
python -m pip install -e ".[api,ui,dev]"
python scripts/configure_category_agents.py --runtime-only --write
python -m progcons.cli runtime-info
```

`runtime-info`에서 version=0.16.39, collection_workers=2, execution_mode=sequential, max_parallel_agents=1, api_concurrency=1, cycle_timeout_minutes=165, timeout_scope=cycle_from_manager_start와 실제 Python·module 경로를 확인한다. OS 환경변수는 `.env`보다 우선한다. 이 설정 스크립트는 모델·API 키·DB·댓글 하한·TPM·HTTP/요청 예산·연구 설정을 보존한다.

기존 12회차 Manager가 실제 종료됐는지 확인하고 각 릴리스를 먼저 inspect한다. `failed`가 있으면 `retry-feed`, `queued`만 있으면 `work-feed`, 종료된 소유자의 시간 제한이 지난 `running` 작업이면 `resume-feed`를 사용한다. READY는 재계산하지 않는다. 입력 변경 오류가 나면 inspect 결과를 확인하고 현재 입력으로 준비해야 하며 강제로 해시 검증을 무시하지 않는다.

```powershell
# 12회차 로그상 실패/Manager 종료 작업. DB 상태 확인 후 하나씩 실행:
python -m progcons.cli retry-feed 145
python -m progcons.cli retry-feed 146
python -m progcons.cli retry-feed 147
python -m progcons.cli retry-feed 148
python -m progcons.cli retry-feed 149
python -m progcons.cli retry-feed 150
# failed 없이 queued만 남아 있는 릴리스의 예:
# python -m progcons.cli work-feed 145
# 실제 종료됐고 오래된 running 작업이 남은 경우에만:
# python -m progcons.cli resume-feed 145
```

수동 복구는 새 수집을 하지 않는다. 성공한 글은 분야 메뉴에 나타나며 주요 이슈 선정은 다음 Manager 회차가 담당한다. 복구가 끝나면 관리 중인 API/UI를 `background restart api`, `background restart ui`로 재시작하고 `background start schedule`로 예약을 재개한다. 독립 Manager와 schedule을 함께 실행하지 않는다.

## 검증 범위

임시 SQLite DB와 실제 spawn 프로세스로 수집 동시 수 2·분석 순서·family 등록 한 번·프로세스 회수를 검증한다. 실제 OpenAI SDK와 MockTransport로 30→15→7/8 분할·하위 요청별 재시도·ID와 맥락 보존·원래 시간 예산을 검증한다. 완료 글이 다음 이슈 분석 중 이미 공개되는지, 댓글 배치 실패 후 성공한 캐시가 재사용되는지도 확인한다. 자정 직전 시작과 예전 분야 할당 시간을 넘긴 정상 Agent가 조기에 종료되지 않는 회귀 검사를 포함한다. 실제 Windows 사용자 DB 및 유료 API를 여기서 실행한 검증은 아니다. 테스트 결과는 [검증 기록](CATEGORY_AGENTS_VALIDATION.md)에 정리한다.

참고한 공식 문서: [OpenAI rate limits](https://developers.openai.com/api/docs/guides/rate-limits), [NAVER 오류 코드](https://developers.naver.com/docs/common/openapiguide/errorcode.md), [Kakao 쿼터](https://developers.kakao.com/docs/ko/getting-started/quota). HTTP 수집의 한도와 OpenAI RPM/TPM은 별개다.
