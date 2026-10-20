# 0.16.29 Manager·Agent 운영 오류 수정

> 이전 패치의 변경 원인과 당시 적용·검증 기록이다. 최신 운영·화면·교체 절차는 [문서 안내](README.md)를 먼저 참고한다.

현재 0.16.39의 수집 병렬·분석 순차·3시간 예약과 시간초과 수정은 [12회차 분석](CYCLE12_TIMEOUT_ANALYSIS.md)을 따른다. 기존 구조화 응답·SQLite 공유 상태·Windows 수정은 [10회차 기록](AGENT_EXECUTION_AND_API_RECOVERY.md)에 있다. 아래 7개 분야 병렬 설명은 0.16.29 당시 동작이다.

2026-10-02. 사용자가 전달한 로그의 429는 `gpt-6-luna`의 분당 토큰 한도(TPM) 200000 초과다. 요청 수 한도와 별개이며 7개 Agent의 탐색이 겹치면서 발생할 수 있다. 판정 저장의 UniqueViolation과 DeadlockDetected는 별도의 DB 동시 쓰기 문제다.

## 수정한 동작

- Manager는 Agent의 단계 전환·후보 보고·완료·오류·시간초과를 표시한다. 소스별 수집, 기사별 댓글·분석 세부 진행은 해당 Agent 로그에 저장한다. Manager가 Agent의 보고서 이벤트를 덮어쓰지 않는다.
- `/admin` 자동 갱신은 60초다. 열린 보고서와 보고서 내부·페이지 스크롤을 유지하고 수동 갱신과 자동 갱신 해제를 제공한다.
- 개별 DB 보고서는 `manager-report`, `agent-report`로 읽고 `--output`으로 UTF-8 JSON 파일에 저장한다.
- 7개 분야 수집은 병렬로 진행한다. API 호출은 기본 동시 1개, 공통 FIFO 대기열과 모델별 60초 토큰 예산을 적용한다. 대기열은 같은 호스트·로그 경로·API 키를 공유하는 Manager·Agent·수동 분석·연구 작업이 함께 사용한다. 프로세스 종료 시 OS 파일 잠금을 해제하고 죽은 프로세스의 요청 슬롯을 회수한다.
- 구조화 분석과 검색 모두 연결 오류·시간초과·일시적 429·503을 최대 3회 시도한다. SDK 내부 재시도는 끈다. `Retry-After`·밀리초 헤더·한도 reset·오류 메시지의 대기 시간보다 일찍 재시도하지 않고 공통 cooldown에 반영한다. 남은 요청 시간 예산보다 긴 대기는 해당 호출을 실패로 보고한다. 결제·quota 오류는 재시도하지 않는다. Manager의 최종 브리핑은 기존 짧은 시간 예산과 단일 시도를 유지한다.
- `issue_decisions`는 동일 유일키에 `INSERT ... ON CONFLICT DO UPDATE`를 실행하고 `hit_count`를 원자적으로 증가시킨다. 기사 플랫폼 참조도 유일키 충돌 시 기존 연결을 유지한다. 기사 수집은 항목별로 커밋하고 PostgreSQL 교착(`40P01`)·직렬화 실패(`40001`)는 해당 항목만 최대 3회 시도한다. 앞서 저장한 항목은 보존하고 실패 보고에도 실제 조회·저장 수를 남긴다.
- 분야 목록은 완료 즉시 게시하되 실제 게시 완료 시간대에만 최신순으로 표시한다. 11:59 완료는 아침, 12:00 완료는 오후다. 같은 날짜·시간대의 동일 family는 최신 한 건을 유지하며 다른 시간대의 기록은 유지한다. 주요 이슈의 경계 공개와 순위는 유지한다.

## 로그와 보고서 명령

프로젝트 폴더에서 가상환경을 활성화하고 실행한다. Windows PowerShell과 Ubuntu의 Python 명령은 같다.

```bash
python -m progcons.cli manager-logs --follow
python -m progcons.cli agent-logs international --follow
python -m progcons.cli agent-logs tech_science --cycle-id 12 --lines 200
python -m progcons.cli manager-report --cycle-id 12
python -m progcons.cli agent-report international --cycle-id 12
python -m progcons.cli agent-report international --cycle-id 12 --output data/international-cycle-12.json
```

`--cycle-id`를 생략하면 로그는 누적 파일, 보고서는 최신 실행을 읽는다. `--follow`의 Ctrl+C는 조회만 종료한다. 상세 파일은 `logs/agents/<분야>.log`, 회차별 상세는 `logs/agents/<분야>/cycle-<ID>.log`다. Manager 자체 파일은 `logs/manager/events.log`와 `logs/manager/cycle-<ID>.log`다. 이전 회차의 DB 보고서에 이미 저장된 오류는 새 코드 적용 후에도 남는다.

백그라운드 한 번 실행과 정기 실행은 기존 명령을 사용한다.

```bash
# 현재 2시간 회차 한 번 실행 후 종료
python -m progcons.cli background start manager

# 현재 회차 실행 후 2시간 정기 예약을 계속 수행
python -m progcons.cli background start schedule --run-now
```

같은 회차를 이미 처리했다면 추가 실행은 건너뛴다. [전체 명령과 경로](MANAGER_AGENT_LOGS.md)를 참고한다.

## 기존 환경 적용

현재 회차가 끝난 뒤 schedule·API·UI를 중지하고 새 코드로 교체한다. `.env`, DB/볼륨, 백업, 기존 `logs/`, `data/`, 사용자 지정 소스 설정은 보존한다. DB 스키마 변경은 없다.

새 API 옵션은 미설정이면 아래 기본값을 사용한다. 기존 `.env`에 검색 제한 60초가 있으면 120초로 바꿀 수 있다. 기존 `.env`를 `.env.example`로 덮어쓰지 않는다.

```dotenv
AGENT_SEARCH_TIMEOUT_SECONDS=120
OPENAI_MAX_CONCURRENT_REQUESTS=1
OPENAI_TOKENS_PER_MINUTE=180000
OPENAI_REQUEST_TIMEOUT_SECONDS=120
OPENAI_REQUEST_WAIT_SECONDS=600
OPENAI_MAX_OUTPUT_TOKENS=12000
```

`OPENAI_TOKENS_PER_MINUTE`는 입력 바이트와 생성 상한·실제 응답 사용량으로 잡는 보수적인 **호스트 내 추정 예산**이다. 운영 계정의 실제 모델별 한도보다 낮게 설정한다. 다른 앱·서버의 사용량이나 검색 내부 토큰은 전부 예측할 수 없으므로 실제 429는 계속 발생할 수 있으며 그때 서버 대기 시간을 따른다. 동시 호출 수를 올리면 TPM 여유가 있는지 운영 로그로 확인한다. 모든 프로세스가 같은 `MANAGER_AGENT_LOG_DIR`를 써야 대기열을 공유한다.

```bash
python -m pip install -e ".[api,ui]"
python -m progcons.cli background start api
python -m progcons.cli background start ui
python -m progcons.cli background start schedule
```

기존 배포 방식이 서비스·Compose라면 그 방식으로 재시작한다. 이미 이전 버전의 공개 중복 정리에서 제거한 게시 연결은 자동 재생성하지 않는다. 남아 있는 READY 기록부터 시간대별로 표시한다.

## 검증과 범위

[회귀 검증 기록](CATEGORY_AGENTS_VALIDATION.md)에 결과를 남겼다. API 한도·재시도는 대역과 실제 다중 프로세스 대기열로 검사했다. PostgreSQL upsert SQL 생성과 교착 오류를 주입한 재시도를 확인했으며 운영 PostgreSQL·Windows 실기기·실제 유료 OpenAI 호출은 이 환경에서 실행하지 않았다. 대시보드 스크립트는 Node DOM 대역으로 열린 보고서·스크롤·자동/수동 갱신을 확인했고 분야 화면은 실제 Streamlit AppTest로 확인했다.

참고: [OpenAI API rate limits](https://developers.openai.com/api/docs/guides/rate-limits), [PostgreSQL INSERT/ON CONFLICT](https://www.postgresql.org/docs/current/sql-insert.html), [PostgreSQL locking and deadlocks](https://www.postgresql.org/docs/current/explicit-locking.html).
