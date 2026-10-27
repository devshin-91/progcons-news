# Streamlit 화면 사용과 실행

현재 코드 기준: **0.16.38 / 2026-10-03**. 이 문서는 독자 화면의 동작과 연결 방법을 설명한다. 시간표는 [브리핑 시간대](LIVE_BRIEFING_UPDATE.md), 운영 상태는 [Manager·Agent 로그와 보고서](MANAGER_AGENT_LOGS.md)를 참고한다.

## 설치와 화면 검토

프로젝트 루트의 가상환경에서 실행한다. 기본 UI는 DB를 직접 읽으므로 FastAPI 설치가 필수는 아니다.

```powershell
python -m pip install -e ".[ui]"
python -m streamlit run streamlit_app.py
```

브라우저 주소는 `http://localhost:8501`이다. 화면만 검토하려면 실행 전에 `.env`의 `PROGCONS_UI_DEMO_MODE=true`를 설정한다. 주장·기사·댓글 수는 가상 데이터다. 실제 DB로 돌아가려면 `false`로 되돌리고 UI를 재시작한다. `RIGHTS_PROFILE=portfolio`의 가상 데모와 비공개 `research` 입력은 구분한다.

## 날짜·시간대·메뉴 선택

| 화면 요소 | 동작 |
| --- | --- |
| 상단 로고 | 현재 날짜의 주요 화면으로 이동 |
| 주요 이슈 메뉴 | Manager가 확정한 시간대별 최대 5개를 중요도순으로 표시 |
| 7개 분야 메뉴 | 정치 → 국제 → 사회 → 경제 → 문화 → 스포츠 → IT·과학 순서 고정. 선택 날짜 전체의 해당 분야 READY 글을 최신순으로 누적 표시. 시간대 버튼 없이 실시간 브리핑 |
| 날짜 선택 | 해당 한국시간 날짜의 게시 기록 조회. 미래 날짜 선택은 제한 |
| 주요 메뉴 시간대 버튼 | ✦ 새벽 00–06 → ☀ 아침 06–12 → ◷ 오후 12–18 → ☾ 저녁 18–00 |
| 해·달 버튼 | 기본 라이트 모드에서 다크 모드로 전환. 메뉴·상세 이동에도 선택 유지 |
| 관점 보기 | 목록의 날짜·메뉴·시간대 선택을 보존하여 별도 상세 화면으로 이동 |

주요 메뉴에서 시간대를 지정하지 않으면 게시물이 있는 최신 시간대를 선택한다. 게시물이 없는 새 날짜도 자정 직후 새벽을 기본 선택한다. 직접 지정한 `slot`은 주요 메뉴에서 유지하고 미래 버튼은 비활성이다. 분야 메뉴에는 시간대 아이콘이 없으며 날짜만 선택한다.

주요 이슈는 항상 첫 메뉴다. 분야 메뉴의 위치는 게시 수·날짜·시간대·Agent 완료 순서에 따라 바뀌지 않으며 게시물이 없는 분야도 같은 위치에 남는다.

주요 목록에는 순위를 표시한다. 분야 목록에는 순위 대신 실제 게시 시각을 표시하며 해당 날짜의 아침·오후·저녁·새벽 글을 최신순으로 모은다. 이전 날짜는 날짜를 바꿔 읽는다. Agent의 READY 확정 직후 글을 공개하고 Manager가 해당 분야 완료 후 최신 8개 기준 실시간 브리핑을 갱신한다. 주요 결과는 Manager 확정과 경계 공개 규칙을 따른다. 기본 홈 재조회 주기는 `HOME_AUTO_REFRESH_SECONDS=60`이다.

하단의 `마지막 확인`은 자동 조회가 끝난 시각이며 새 게시가 없어도 바뀐다. `최근 갱신`은 실제 저장된 게시 시각이므로 그대로일 수 있다. 홈 캐시는 같은 조회 주기 안에서만 재사용한다. 정치·국제·사회·경제의 댓글 누적에 따른 재분석과 적용은 [자동 갱신·지속 이슈 안내](CONTINUING_ISSUES_AND_REFRESH.md)를 참고한다.

브리핑은 주요 화제와 쟁점을 연결한 서술형 문단이다. 카드에는 짧게 다시 쓴 이슈 제목, 사건·배경·서로 다른 평가, 댓글 분포 배지와 `관점 보기` 링크가 나온다. 근거 출처와 관련 기사 원문 링크는 상세 화면에서 확인한다.

## 상세 화면과 저장된 분석

상세에는 확인된 사실, 진보·보수 주장과 분류 이유, 댓글 관점 분포, 워드클라우드·Knowledge Graph, 기사 출처가 나온다. 홈과 상세를 조회할 때 새 GPT 분석을 실행하지 않는다. 원문·댓글 본문은 독자에게 재게시하지 않는다.

기사의 가치·정책 관점과 댓글 작성자의 한국 정치 맥락은 별도로 판정한다. 진영 간 대립 자체는 이슈 게시 조건이 아니다. 배지의 분포는 분석한 댓글 표본의 결과이며 전체 여론을 의미하지 않는다. 댓글이 없으면 분포를 임의로 생성하지 않는다. 원문 캐시가 만료되어도 저장된 게시 분석·워드클라우드·관계 그래프는 계속 읽을 수 있다.

## 실제 DB 연결

개발 SQLite는 `.env`의 `DATABASE_URL`이 실제 DB 파일을 가리키는지, 운영 PostgreSQL은 서버·포트·DB명이 맞는지 확인한다.

```dotenv
PROGCONS_UI_DEMO_MODE=false
PROGCONS_UI_FORCE_API=false
```

```powershell
python -m progcons.cli db-info
python -m streamlit run streamlit_app.py
```

이 경로는 `Settings`와 SQLAlchemy 서비스 계층으로 DB를 직접 읽는다. 0.16.38부터 명시적 `false`는 남아 있는 API 주소보다 우선하며 FastAPI 서버를 실행할 필요가 없다. `.env`는 프로젝트 루트에서 찾으며 OS 환경변수가 우선한다. 연결 설정을 바꾼 뒤 UI 프로세스를 재시작한다. 화면에 연결 설정 패널은 없다. 기존 DB가 비어 보일 때는 먼저 연결 대상과 선택 날짜를 확인한다. 주요 메뉴는 시간대도 확인한다. [DB·Redis 조회](DATA_INSPECTION.md), [분야 게시 누락 점검](CATEGORY_VISIBILITY_FIX.md)을 참고한다.

조회 실패 시에도 상단 메뉴·선택 날짜·테마를 유지한다. `다시 불러오기`를 누르거나 기본 60초 자동 조회로 재시도할 수 있다. 오류의 상세 traceback은 Streamlit 서버 로그에 기록한다. 백그라운드 UI는 `python -m progcons.cli background logs ui`로 읽는다. [연결 오류 수정과 재시작](UI_CONNECTION_FIX.md)을 참고한다.

## 운영자가 데이터를 준비할 때

정기 운영은 Manager와 7개 Agent가 분석을 미리 끝내 READY 결과를 저장한다.

```powershell
python -m progcons.cli background start schedule --run-now
python -m progcons.cli manager-status
```

이미 탐지한 snapshot만 분석·게시하려면 `python -m progcons.cli prepare-feed`를 사용한다. 수집만 하는 수동 `pipeline`의 기본값은 `AUTO_ANALYZE_TOPICS=false`다. 단일 `analyze-opinions`는 진단용 결과 저장이며 피드를 게시하지 않는다. 수동 분석과 정기 작업의 중복 실행을 피하는 방법은 [백그라운드 운영](BACKGROUND_JOBS.md)에 있다.

게시 후보는 분야별 댓글 최소값과 기사 근거·이슈 가치를 검사한다. 기본값은 정치·국제·경제·사회 50개, 문화·스포츠·IT·과학 0개이며 `REQUIRE_BOTH_PERSPECTIVES=false`다. 한쪽 주장·중립적 사실만 있어도 근거와 이슈 가치가 있으면 게시할 수 있다. 운영 설정과 연구 코호트 기준은 [Agent 판정 안내](CATEGORY_AGENTS_UPGRADE.md#댓글-기준과-지속-이슈)를 따른다. 저장된 READY 분석은 이후 기준 변경만으로 숨기지 않는다.

현행 댓글 하한은 연결 기사 하나에 실제 적재된 댓글 수다. 기사 수집이 성공해도 하한 미달로 게시에서 제외될 수 있다. 이슈 게시와 댓글 표본 조건을 모든 분야에서 분리하는 방향은 [미적용 공통 정책 검토안](COMMENT_PUBLICATION_POLICY.md)에 정리했다.

## 선택 사항: FastAPI 연결과 운영자 페이지

API 조회 또는 `/admin` 대시보드를 사용하려면 API를 추가한다.

```powershell
python -m pip install -e ".[api,ui]"
python -m progcons.cli background start api
```

```dotenv
PROGCONS_API_URL=http://127.0.0.1:8000
PROGCONS_UI_FORCE_API=true
```

설정을 바꾼 뒤 UI를 재시작한다. `PROGCONS_API_URL`은 Streamlit 서버에서 API 서버로 접속하는 주소다. 다른 서버의 API는 실제 사설 주소를 지정한다. OS 환경변수가 `.env`보다 우선한다.

운영자 페이지는 API 직접 접속 시 `/admin`, Nginx 사용 시 `http://사이트IP/admin`이다. 사용자명은 `admin`, 암호는 `.env`의 `ADMIN_PASSWORD`다. [비밀번호 설정 명령과 API 재시작](CATEGORY_AGENTS_UPGRADE.md#운영자-비밀번호-설정)을 따른다. Streamlit의 DB 직접 연결과 별개로 운영자 페이지에는 API 서버가 필요하다. 실행 중 상태는 5초, 전체 보고서는 60초 자동 갱신하며 열린 보고서·스크롤 유지, 자동 갱신 해제·수동 갱신을 지원한다. 개별 보고서는 CLI의 `manager-report`·`agent-report`로도 읽는다. 세부 로그와 실행 명령은 [운영 조회 안내](MANAGER_AGENT_LOGS.md)를 참고한다.

**Oracle 배포 예외:** 공개 Nginx의 관리자 경로는 차단한다. [관리자 비밀번호·SSH 터널·Batch 통합 절차](ORACLE_OPERATIONS.md)를 따른다. `ADMIN_PASSWORD_FILE`로 비공개 파일의 암호를 읽을 수도 있다. 원본 LLM 상태 DB를 API 계정에 공개하지 않고 워커가 정리한 상태만 대시보드에 공유한다.

운영자 탭 복귀·네트워크 복구 시에는 바로 조회한다. 20초 조회 시간초과는 다음 자동 조회에서 재시도하며 기존 보고서를 유지한다. 코드 교체·API 재시작 뒤에는 운영자 페이지를 한 번 새로고침해 새 스크립트를 받는다.

Nginx·다른 서버 연결과 재시작은 [API 가이드](API_USAGE.md), [배포 구성](DEPLOYMENT_TOPOLOGIES.md), [백그라운드 API·UI](BACKGROUND_JOBS.md#api와-ui-실행)를 따른다.
