[0.16.65 Claude·Gemini 유료 비상 백업](PAID_LLM_BACKUP.md) 설정이 추가되었습니다.

# 현재 추가 기능: 무료 LLM 순환

[0.16.64 무료 LLM·Luna Batch 적용](FREE_FIRST_LUNA_BATCH.md)을 먼저 확인한다.

# 문서 안내

**0.16.63 성능 검증·설정 통합판**

- [전체 시나리오·통신·도구·최적화 종합 기록](PERFORMANCE_END_TO_END_20261017.md)
- [지금 32GB에 적용할 절차](OPTIMIZATION_APPLY_0_16_63.md): 기존 .env 보존·검증 설정 병합·API/UI 재시작. 16GB runner 2026-10-17.3은 유지합니다.
- 공유 스냅샷·직접 읽기·지연 초기화에 더해 `.env.example`과 업데이트 도구가 `PROGCONS_UI_SESSION_NAVIGATION=true`를 설정하고 실험 trace를 끕니다.
- 탐색 ABBA의 메뉴 평균 57.02%·상세 40.46% 감소, B2 TTL 예외와 표본 한계를 함께 기록했습니다. 과거 측정 명령을 다시 실행할 필요는 없습니다.



> 현재 기준: 2026-10-17 / 패키지 0.16.63. 기본은 KST 03·09·15·21시 작업과 06·12·18·익일00시 주요 이슈 공개입니다. [일정·적용](FIXED_BRIEFING_SCHEDULE.md), [확정 사항과 확장 검토](OPTIMIZATION_DECISIONS_20261007.md)를 먼저 확인하세요. 코호트 별도판의 시간별 수집 예약과 연구·보관 설정은 변경하지 않습니다.

기존 문서의 00·06·12·18 시작 또는 2·3시간 일정은 당시 이력 또는 명시적으로 선택한 호환 모드입니다. 최신 사용량·복구는 [사용량 개선](USAGE_AND_HISTORY_FIXES.md), SQLite 잠금은 [제어 DB 복구](API_STATE_SQLITE_LOCK_RECOVERY.md)를 참고하세요.

## 먼저 확인할 현재 동작

| 항목 | 현재 기준 | 상세 문서 |
| --- | --- | --- |
| 주요 메뉴 시간대 버튼 | ✦ 새벽 00–06 → ☀ 아침 06–12 → ◷ 오후 12–18 → ☾ 저녁 18–00, 한국시간 | [시간표와 게시 규칙](LIVE_BRIEFING_UPDATE.md) |
| 메뉴 순서 | 주요 이슈 → 정치 → 국제 → 사회 → 경제 → 문화 → 스포츠 → IT·과학. 게시 수와 무관하게 고정 | [화면 설계](UI_UX_BRIEFING.md) |
| 주요 이슈 | Manager가 전 분야 최대 5개를 중요도순으로 확정. 03·09·15·21시 준비 후 06·12·18·익일00시부터 공개 | [시간표와 게시 규칙](LIVE_BRIEFING_UPDATE.md) |
| 분야 메뉴 | Agent의 READY 확정 직후 공개. 선택 날짜 전체 최신순 누적·실시간 브리핑. 시간대 버튼 없음, 브리핑은 Manager가 갱신 | [화면 사용법](UI_USAGE.md) |
| 지속 이슈·조회 갱신 | 네 분야는 최근 24시간 기사의 댓글을 회차별 갱신해 입력 변화 시 재분석. 홈 조회·캐시는 기본 60초 | [자동 갱신·지속 이슈](CONTINUING_ISSUES_AND_REFRESH.md) |
| 정기 작업 | 03·09·15·21시 예약, 주요 이슈 공개는 별도. 기본 수집 최대 두 분야, 수집 종료 후 분석 최대 두 분야를 유지하며 완료 시 다음 분야 투입. 공통 OpenAI 호출 최대 2·TPM/RPM 공유 | [작업 구조와 적용](CATEGORY_AGENTS_UPGRADE.md) |
| 모델 | 공개 분석·Agent 탐색 Luna, Manager Sol, 연구 judge 기본 Luna, 기존 .env의 모델은 유지 | [환경변수](ENVIRONMENT.md), [모델 설정](MODEL_EVALUATION.md) |
| 게시 기준 | 양측 관점 필수 기본값 false. 한 기사에 실제 적재된 댓글 최소 50, 문화·스포츠·IT·과학은 0 예외. 공통 정책 검토안은 미적용 | [댓글 게시 기준](COMMENT_PUBLICATION_POLICY.md), [이슈·댓글 판정](CATEGORY_AGENTS_UPGRADE.md#댓글-기준과-지속-이슈) |
| 운영 점검 | Manager와 Agent 자체 로그·개별 DB 보고서 조회. `/admin`은 실행 중 상태 5초·전체 보고서 60초 갱신·열린 보고서 유지 | [로그·보고서 명령](MANAGER_AGENT_LOGS.md), [운영자 비밀번호 설정](CATEGORY_AGENTS_UPGRADE.md#운영자-비밀번호-설정) |

새 날짜에 게시물이 없더라도 자정 직후에는 새벽이 기본 선택된다. 시간대를 직접 지정한 URL은 해당 선택을 유지한다. 날짜 선택은 조회 범위이고, 공개 여부는 실제 현재 시각으로 판단한다.

0.16.37은 `.env`·OS 환경변수의 2·3시간 값을 숫자로 변환해 Settings 초기화 실패를 수정한다. [API 시작 설정 오류](API_STARTUP_CONFIG_FIX.md)를 참고한다.

0.16.38은 명시적 DB 직접 연결을 API 주소보다 우선하고 조회 오류에도 메뉴·재시도·자동 조회를 유지한다. [UI 연결 오류](UI_CONNECTION_FIX.md)를 참고한다.

## 목적별로 읽기

| 목적 | 읽을 문서 |
| --- | --- |
| ProgCons 문제 정의·사회과학 근거·효용 가설 | [문제 동기와 효용 측정](PROBLEM_MOTIVATION_AND_UTILITY.md) |
| 기사별 도입 전후 사용자 효용 실험 | [효용 평가 v2 프로토콜 초안](UTILITY_EVALUATION_V2_PROTOCOL_DRAFT.md) |
| Ubuntu·WSL 첫 설치 | [OS·Docker 권한부터 실행까지](UBUNTU_SETUP.md) |
| 초기화 후 백업 복원 실패 | [외래키 충돌·새 DB 복원·교체·되돌리기](LOCAL_POSTGRES_BACKUP.md#7-init-db-이후-복원-충돌-해결-ubuntu-bash) |
| 처음 설치 | [프로젝트 README](../README_OPERATIONS.md#한-서버에서-시작하기) → [환경변수](ENVIRONMENT.md) → [상세 설치와 운영](OPERATIONS.md) |
| 기존 환경 교체 | [누적 데이터 보존](UPGRADE_DATA_PRESERVATION.md) → [분야별 Agent 적용](CATEGORY_AGENTS_UPGRADE.md#기존-windowsubuntu-환경에-적용) |
| 예약·백그라운드 운영 | [시간표](LIVE_BRIEFING_UPDATE.md) → [백그라운드 명령](BACKGROUND_JOBS.md) → [로그·보고서](MANAGER_AGENT_LOGS.md) |
| 화면과 API 이해 | [화면 사용법](UI_USAGE.md), [화면 설계](UI_UX_BRIEFING.md), [읽기 API](API_USAGE.md), [비즈니스 아키텍처](BUSINESS_ARCHITECTURE.md) |
| 게시물이 안 보일 때 | [UI 연결 오류](UI_CONNECTION_FIX.md), [분야 게시 조회 수정](CATEGORY_VISIBILITY_FIX.md), [게시 분석 점검·복구](FEED_RECOVERY.md), [DB·Redis 조회](DATA_INSPECTION.md) |
| 댓글 없는 게시·댓글 부족 제외 | [현행 댓글 기준과 공통 정책 검토안](COMMENT_PUBLICATION_POLICY.md) |
| GPT 오류·Agent 실행 순서·부분 게시 | [171 제어 DB 잠금](API_STATE_SQLITE_LOCK_RECOVERY.md), [168 응답 거절·부분 분석](COMMENT_REFUSAL_RECOVERY.md), [Windows 13건·168 입력 검사](WINDOWS_TEST_FIX_0_16_43.md), [15·16회차·두 분야 병렬 적용](CYCLE15_16_PARALLEL_ANALYSIS.md), [12회차 시간초과·전체 ID·복구](CYCLE12_TIMEOUT_ANALYSIS.md), [10회차 기록](AGENT_EXECUTION_AND_API_RECOVERY.md) |
| 자동 조회가 멈추거나 같은 이슈가 빠질 때 | [자동 갱신·지속 이슈 재분석](CONTINUING_ISSUES_AND_REFRESH.md) |
| 서버 배포·이전 | [배포 구성](DEPLOYMENT_TOPOLOGIES.md), [Ubuntu·AWS](UBUNTU_AWS_DEPLOYMENT.md), [DB 이전](POSTGRES_MIGRATION.md), [백업·복원](LOCAL_POSTGRES_BACKUP.md) |
| 수집·중복·캐시 | [파이프라인](PIPELINE.md), [멀티 플랫폼 수집](MULTI_PLATFORM_COLLECTION.md), [수집 범위](CRAWLING_SCOPE.md), [판정 원장](DECISION_LEDGER.md), [피드 캐시](FEED_CACHE.md) |
| 연구 코호트 | [연구 실행·보고](RESEARCH_COHORT.md), [수집부터 누적](COLLECT_FIRST_COHORT_WORKFLOW.md), [지표 정의](DIVISION_SEVERITY_SCORE.md), [연구 SQL](DATA_INSPECTION.md#연구-코호트family지표) |
| 보관·입력 이용 범위 | [임시 데이터 보관](DATA_RETENTION.md), [출처별 검토](PORTFOLIO_RIGHTS.md) |
| 터미널·Windows 성능 | [poc 바로가기](TERMINAL_SHORTCUTS.md), [Windows·WSL 점검](WINDOWS_WSL_PERFORMANCE.md) |

`init-db`는 최초 설치의 누락 테이블 생성 명령이다. 이미 최신 스키마를 쓰는 환경에서 문서나 UI 순서만 교체할 때는 실행할 필요가 없다. 기존 `.env`, DB/볼륨, 백업, 로그와 `data/` 누적 파일은 유지한다. 구버전에서 Agent 운영 테이블이 없다면 적용 안내의 `upgrade-schema` 절차를 따른다.

## 변경 이유와 검증 기록

| 기록 | 용도 |
| --- | --- |
| [개발 이력](DEVELOPMENT_HISTORY.md) | 초기 원형부터 현재까지의 변경 순서. 과거의 하루 전체 누적·이전 시간대·예약 설명은 당시 동작 |
| [검증 기록](CATEGORY_AGENTS_VALIDATION.md) | 0.16.38 실제 DB UI·오류 복구, 0.16.37 환경변수·API 시작과 이전 순차·3시간·Manager 편집·중단 검증 |
| [0.16.29 운영 오류 수정](MANAGER_RUNTIME_FIXES.md) | API 429·DB 동시 쓰기·보고서 갱신·시간대 목록 수정 이유 |
| [0.16.30 Windows 로그 수정](WINDOWS_LOG_FOLLOW_FIX.md) | WinError 32의 원인과 파일 공유 수정 |
| [0.16.31 분야 조회 수정](CATEGORY_VISIBILITY_FIX.md) | 날짜 선택·오후/저녁 누락·Agent 완료 직후 캐시 갱신 수정 |
| [0.16.27 Windows 경로 수정](WINDOWS_FIX_0_16_27.md) | 이전 설치 오류의 원인과 회귀 검사 |

패치 기록에 적힌 테스트 수·적용 명령은 해당 버전의 기록이다. 실제 설치와 운영에는 위의 현재 안내를 먼저 사용한다. 문서 정리만 적용할 때는 작업 실행·DB 변경·서비스 재시작이 필요하지 않다.

- [연구 호출별 사용량 기록](RESEARCH_USAGE_LOGGING.md): cohort 및 운영 환경의 실제 API 호출·토큰 로그와 집계 방법.

- [2026-10-06 테스트 오류 수정](TEST_REPAIR_20261006.md): 전체 pytest 및 Ruff 검증 결과.

## 2026-10-07 수집 성능 개선

[지연 요인·성능 측정·적용 방법](SCHEDULE_PERFORMANCE_20261007.md): 제목 중복 검사, 경량 기사 조회, 한 사이클의 family 집계 재사용, 소스별 수집 계측.

- **[조회 경로 A/B 실측 결과](API_DB_READ_PATH_AB_RESULTS_20261017.md)**: A1r2/B1/B2/A2 완료, 통신 복구·같은 시각 자원 대조·결론과 한계.
- **[첫 직접 조회 초기화 최적화](PERFORMANCE_LOCAL_READER_INIT.md)**: 0.16.56 선택 지연 초기화, 구간별 계측, 32GB 적용·16GB 실행·OFF/ON 비교. 실제 노트북 ABBA 검증 완료. 현재 적용은 0.16.63 안내를 사용한다.
- **[UI API/직접 호출 A/B](PERFORMANCE_UI_TRANSPORT_AB.md)**: 기존 공통 캐시/전환 확인, 0.16.55 선택 계측·전체 응답 비교·양쪽 실행·개선율 판정. 실제 노트북 4회 측정 완료.
- **[두 노트북 성능 실험 케이스 스터디](PERFORMANCE_CASE_STUDY_20261016.md)**: 설치·통신 해결·양쪽 절차·3단계 행동·Locust/nGrinder·오류 해결·최적화 전후·추가 진단과 한계의 통합 기록.
- [Locust·nGrinder 설치와 실행](PERFORMANCE_LOAD_TOOLS.md): 실제 Windows 경로·PowerShell 서명 오류·Agent tar·웹 Script와 본 시험·로그 수집.
- [실행별 실측 결과](PERFORMANCE_RESULTS_20261016.md): 원본 대조·구간 지연·CPU/RSS/Redis·SHA-256.
- [부하 시뮬레이션·모니터링](PERFORMANCE_SIMULATION.md): tmux 구성, CSV·구간별 API 기준값, 읽기 전용 Playwright와 Gemini 예제 수정 이유.

- [홈 공통 스냅샷 최적화](PERFORMANCE_HOME_CACHE_OPTIMIZATION.md): 32GB 적용·16GB 동일 계획 비교·설정으로 이전 캐시 방식 복귀.
- [회복 지연 구간 진단](PERFORMANCE_LATENCY_DIAGNOSTICS.md): Docker Nginx 시간 로그 추가·같은 nGrinder 계획 재현·수집·진단 설정 제거.


Claude Code 인계는 [현재 상태](claude_handoff/START_HERE_KO.md), [Ubuntu 설치·자격증명 연결](claude_handoff/UBUNTU_CLAUDE_SETUP_KO.md), [문서 색인](claude_handoff/DOCUMENT_MAP_KO.md), [첫 세션 문구](claude_handoff/SESSION_START_KO.txt)에서 시작한다.
