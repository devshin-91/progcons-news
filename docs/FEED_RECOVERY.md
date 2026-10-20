# 게시 분석 점검과 복구: 먼저 할 일

0.16.45의 사회 171번 API 호출 전 잠금 보완·복구는 [제어 DB 잠금 안내](API_STATE_SQLITE_LOCK_RECOVERY.md)를 따른다. 기존 설정·READY 4건을 보존한다.

현재 168번은 READY 7건·failed 7980의 댓글 응답 거절로 확인됐다. 0.16.44의 [거절 처리와 복구](COMMENT_REFUSAL_RECOVERY.md)를 먼저 따른다. `prepare-feed`로 새 릴리스를 만들 필요가 없다.

0.16.43은 `inspect-feed <ID> --brief --check-inputs`로 GPT 없이 미완료 입력 일치 여부를 조회한다. 일반 retry는 변경된 failed 입력을 다시 queued로 만들기 전에 중단하고 `--refresh-inputs`를 안내한다. [168번 점검·Windows 테스트 수정](WINDOWS_TEST_FIX_0_16_43.md)을 따른다.

0.16.41의 빈 기사 비교란·본문 보완·날짜별 복구는 [기사 관점 보완](ARTICLE_FRAMING_RECOVERY.md)에 정리했습니다.

0.16.40의 입력 변경·댓글 ID·정책 거부와 `retry-feed --refresh-inputs`, `inspect-feed --brief`, `prompt-audit`는 [프롬프트 검토·복구](PROMPT_REVIEW_AND_RETRY.md)에 정리했습니다.
> `.env.example`의 `RIGHTS_PROFILE=research`는 기존 비공개 수집·분석을 실행합니다. 외부 공개 전에는 [출처별 이용 조건](PORTFOLIO_RIGHTS.md)과 [임시 데이터 보관 정책](DATA_RETENTION.md)을 확인하세요. 가상 데모는 `RIGHTS_PROFILE=portfolio`입니다.


기존 DB에서 `prepare-feed`가 끝났는데 화면에 오늘 게시물이 없을 때 사용하는 순서입니다.
아래 명령은 프로젝트 루트에서 가상환경을 활성화한 뒤 실행합니다. 예시의 `32`, `2689`,
`2674`는 실제 출력에 나온 `release_id`, 실패한 `topic_id`, 제외된 `topic_id`로 바꿉니다.

## 전날 게시 1건이 화면에 안 보일 때

Streamlit은 `Asia/Seoul`의 **오늘 날짜**를 기본 선택합니다. 예를 들어 9월 30일에
열면 상단은 9월 30일 READY 릴리스만 보여 줍니다. 9월 29일 게시물은 날짜 선택기에서
29일을 고르면 그 날짜의 상단과 분야별 목록에서 찾습니다. 선택한 날짜의 상단이 비어 있으면
최근 게시일로 이동하는 버튼도 표시됩니다.

Windows PowerShell에서 DB를 바꾸지 않고 다음을 확인하세요. 릴리스 ID를 기억하지
못한다면 첫 명령에서 9월 29일에 **생성 또는 게시**된 릴리스 ID를 찾습니다.

```powershell
python -m progcons.cli db-info
python -m progcons.cli list-feeds --briefing-date 2026-09-29
# 결과의 release_id를 확인한 뒤, 예를 들어 32라면:
python -m progcons.cli inspect-feed 32
$feed = python -m progcons.cli show-home --briefing-date 2026-09-29 | ConvertFrom-Json
$feed.feed_date
$feed.top_issues | Select-Object topic_id,label,published_at
$feed.categories.PSObject.Properties | ForEach-Object { $_.Value | Select-Object topic_id,label,published_at }
```

`inspect-feed`의 `status=ready`, `publication_count=1`, `published_topic_ids`에
해당 이슈가 있으면 실제 게시 연결이 남아 있습니다. `status=empty`이고
`publication_count=0`인데 `jobs`에 `ready`가 있다면, 분석 후 **중복 family 정리**가
게시 연결을 제거했을 수 있습니다. `prepare-feed` 출력의
`published_dedup_after.removed_publications`와
`published_dedup_after.retained_publications`를 대조하세요. 새 버전의 출력은
`published_before_dedup`와 최종 `published`, `final_release_status`,
`retained_topic_ids`를 따로 보여 줍니다.

CLI의 29일 Top에는 있지만 Streamlit에서 29일을 선택해도 없으면 화면의
`RIGHTS_PROFILE=portfolio` 또는 `PROGCONS_UI_DEMO_MODE=true` 여부와
`PROGCONS_API_URL`·`PROGCONS_UI_FORCE_API` 설정을 확인하세요. API 방식이라면
`/api/home?briefing_date=2026-09-29` 응답도 비교하고 API·UI 프로세스를 재시작합니다.
Compose의 웹 컨테이너는 컨테이너 내부 DB 주소를 사용하므로 `db-info`의 호스트 DB와
실제로 **같은 DB**인지 확인해야 합니다. `.env` 전체나 비밀번호를 공유하지 마세요.
ZIP 배포본에는 `.env`가 포함되지 않으므로 기존 `.env`가 자동으로 변경되지 않습니다.
확인 전에는 `init-db`, `prepare-feed --force`, 볼륨 삭제를 실행하지 마세요.

## 1. 같은 DB와 릴리스를 확인

```bash
python -m progcons.cli db-info
python -m progcons.cli inspect-feed 32
```

0.16.35 이후 성공한 게시 연결이 있으면 Agent 종료 또는 시간 초과 정리 때 `status=ready`로 확정합니다. 실패 작업이 남아 있어도 성공한 결과는 읽을 수 있고 `partial`과 작업별 상태로 구분합니다. 성공이 없고 실패·대기 작업이 남으면 `building`입니다. 이전 버전에서 `status=building`, `ready_count=2`, `failed=1`처럼 저장된 경우 복구 명령으로 실패 건을 처리한 뒤 READY로 확정하고 두 성공 결과를 재사용합니다. 피드는 READY 릴리스만 읽습니다. [부분 게시·API 복구](AGENT_EXECUTION_AND_API_RECOVERY.md)를 참고하세요.

`running`이 남았다면 먼저 `background status all`로 기존 worker가 실행 중인지
확인합니다. 실행 중인 작업은 종료를 기다립니다. 작업이 중단됐고
`ANALYSIS_JOB_TIMEOUT_MINUTES`(기본 120분)가 지났다면 같은 릴리스를 재개합니다.

```powershell
python -m progcons.cli inspect-feed 72
python -m progcons.cli resume-feed 72
python -m progcons.cli inspect-feed 72
```

`resume-feed`는 제한 시간 내에 시작한 `running` 작업을 건드리지 않고, 만료된
`running` 작업만 큐로 돌립니다. 기존 `ready`·`excluded` 작업과 게시 연결을
재사용하며, 재개된 분석에는 OpenAI 호출이 발생할 수 있습니다. 대기 중 원문 정리나
설정 변경으로 입력 해시가 달라졌다면 작업이 `failed`가 되고 오류 사유가 남습니다.
아직 공개되지 않은 Topic은 재개로 완성된 실제 시각에 게시합니다. 이미 공개된 Topic의 게시 시각과 최초 릴리스 공개 시각은 유지합니다. 새 Topic의 완료가 자정을 넘겼다면 새 게시 날짜는 **재개 완료일**입니다.
29일에 생성된 릴리스를 30일에 완료해도 `published_at`을 소급해서 기록하지 않습니다.

## 2. 실패 작업만 재시도

동일한 릴리스의 완료 작업을 건드리지 않고 `failed`만 다시 큐에 넣습니다. `building`과 실패가 남은 `ready` 릴리스 모두 대상입니다. 활동 중인 Agent·worker의 종료부터 확인합니다.

```bash
python -m progcons.cli retry-feed 32 --progress
python -m progcons.cli inspect-feed 32
python -m progcons.cli show-home
```

`retry-feed`는 GPT를 호출할 수 있습니다. 이전에 저장된 기사·토픽·댓글 분석은 재사용합니다.
작업이 다시 실패했다면 `inspect-feed`의 `reason`을 먼저 확인합니다. 대기 중 기사·댓글 또는
설정이 바뀌었다는 오류라면 기존 릴리스의 입력을 그대로 재시도할 수 없습니다. 이 경우
최신 snapshot을 새로 선별하는 `python -m progcons.cli prepare-feed --progress`를 사용합니다.
`--force`는 이미 성공한 분석까지 다시 호출하므로 이 복구 순서에는 사용하지 않습니다.

## 3. 제외된 토픽 중 검토할 후보 찾기

다음 명령은 모두 DB 조회만 하며 GPT를 호출하지 않습니다.

```bash
python -m progcons.cli inspect-topic 2674
python -m progcons.cli show-opinions 2674
python -m progcons.cli show-analysis 2674
```

`inspect-topic`의 실제 제외 사유와 `evidence_ids`가 기사 내용에 대응하는지 `show-opinions`로 살펴봅니다. 현재 기본 `REQUIRE_BOTH_PERSPECTIVES=false`에서는 근거와 이슈 가치가 있는 중립·한쪽 이슈도 게시할 수 있습니다. 이 설정이 true인 환경에서 한쪽 주장이 없다고 제외됐다면 댓글의 반대 의견으로 기사 근거를 대신하지 않습니다. 뉴스 가치 부족·기사 근거 누락·댓글 하한 제외는 각각의 사유로 확인합니다. 실패 중인 토픽은 최종 관점 결과가 없을 수 있지만 중립 결과는
`show-analysis <topic_id>`로 확인할 수 있습니다.

## 4. 코드 검증은 운영 복구와 별도로

```bash
python -m pytest -q
python -m ruff check src tests scripts_run_demo.py streamlit_app.py
python -m pip check
```

각 명령은 다른 검사를 합니다. 하나가 통과해도 다른 명령의 실패 원인을 알 수는 없습니다.
실패하면 **실행한 명령 전체, 첫 번째 오류의 앞뒤 출력, 운영체제와 활성화한 가상환경**을
함께 기록합니다. 테스트 결과를 확인하려고 `init-db`, `prepare-feed --force`,
`analyze-opinions --force`를 실행할 필요는 없습니다.
