# 분야별 오후·저녁 게시 조회 수정 — 0.16.31

> 이전 패치의 변경 원인과 당시 적용·검증 기록이다. 최신 운영·화면·교체 절차는 [문서 안내](README.md)를 먼저 참고한다.

## 원인

Streamlit은 오늘을 표시할 때도 `briefing_date`를 보낸다. 이전 캐시 조회 코드는 그 날짜의 정오를 `now`로 전달했다. DB에는 오후·저녁의 READY 게시 연결이 있어도 분야 브리핑 구성은 정오 이후 글을 미래 게시물로 판단해 숨겼다. 주요 이슈 Manager 스냅샷은 실제 현재 시각을 사용해 같은 저녁 화면에서 주요 이슈만 보였다. 과거 날짜의 오후·저녁 글도 영향을 받았다.

Agent는 `generate_overviews=False`로 게시를 실행한다. 이전 코드는 이때 캐시 갱신까지 생략해서, 분야가 완료되어도 이전 캐시가 Manager 전체 완료까지 남을 수 있었다.

## 수정한 동작

- 선택 날짜는 DB 조회 범위를 정하고 실제 현재 시각은 공개 여부를 정한다. API·로컬 DB 화면·`show-home`이 같은 규칙을 사용한다.
- 분야별 글은 READY 게시 완료 시각이 속한 6시간 시간대에 최신순으로 표시한다. 20–22시 작업이 저녁에 완료됐다면 해당 분야의 저녁 목록에 표시된다.
- 주요 이슈는 기존 Manager 순위와 경계 공개 규칙을 따른다. 분야별 글은 Manager 전체 완료를 기다리지 않는다.
- 각 Agent의 READY 확정 직후 캐시를 갱신한다. 통합 브리핑 작성은 Manager가 담당한다.
- 캐시 버전을 변경해 기존 잘못된 정오 응답을 재사용하지 않는다. 이전 날짜와 오늘의 캐시는 분리한다.

## 기존 환경 적용

진행 중인 회차가 있다면 완료 후 해당 작업을 중지하고 새 ZIP의 코드를 같은 프로젝트 경로에 덮어쓴다. 기존 `.env`, `data/`, `logs/`, 백업과 DB를 보존한다. DB 스키마·의존성·필수 환경변수 변경은 없다. 이미 저장된 READY 게시 연결은 재분석·재수집 없이 다시 조회한다.

API·UI를 기존 실행 방법으로 재시작한다. `background`로 등록한 서비스라면 다음을 사용한다.

```bash
python -m progcons.cli background restart api
python -m progcons.cli background restart ui
```

직접 실행한 터미널이나 시스템 서비스로 운영 중이라면 그 실행 방법으로 재시작한다. 정기 schedule은 새 코드로 다시 실행한다.

프로젝트 폴더의 활성 가상환경에서 확인한다. Python 명령은 PowerShell과 Bash에서 같다.

```bash
python -c "import progcons; print(progcons.__version__)"
python -m progcons.cli warm-feed-cache
python -m progcons.cli show-home --briefing-date 2026-10-02 --category-limit 100
```

버전은 `0.16.31`이다. `show-home`의 `briefings.evening.categories`에서 해당 날짜 저녁의 분야별 글을 확인한다. `warm-feed-cache`의 `disabled`는 Redis 없이 DB에서 조회한다는 뜻이다. 이 두 명령은 GPT 분석이나 DB 스키마 초기화를 실행하지 않는다. 화면에서 날짜·저녁 시간대를 선택하고 새로고침한다.

## 게시 자체가 완료되지 않은 경우

이 수정은 저장된 READY 글의 조회를 고친다. READY 기록이 없으면 분야 보고서와 릴리스 상태를 확인한다.

```bash
python -m progcons.cli list-feeds --briefing-date 2026-10-02
python -m progcons.cli agent-report politics
python -m progcons.cli agent-logs politics --lines 100
```

`politics`를 확인할 분야로 바꾼다. `agent-report`의 `release_id`, `publishing.published`, `selection`, `errors`를 보고 `python -m progcons.cli inspect-feed <release_id>`로 상세 상태를 조회한다. 과거 중복 정리로 이미 제거된 공개 연결이나 실패한 분석을 이 패치가 자동으로 재생성하지는 않는다.

## 검증

현재 날짜·과거 날짜와 Redis 사용·미사용·연결 장애에서 7개 분야의 네 시간대를 확인했다. API와 CLI, 실제 SQLite를 연결한 Streamlit AppTest, Manager가 아직 실행 중일 때 한 Agent의 READY 확정과 캐시 갱신을 검사했다. 미래 시간대의 글과 Manager 스냅샷은 계속 숨긴다. 새 회귀 검사는 10개다.

```bash
python -m pytest -q tests/test_category_date_visibility.py
python -m pytest -q
```

전체 결과와 검증 환경은 [검증 기록](CATEGORY_AGENTS_VALIDATION.md)에 있다. 이 환경에서는 운영 DB나 실제 유료 API를 호출하지 않았다.
