# Prog & Cons News

브랜드: **Prog & Cons** · 저장소/배포 폴더: `progcons-news` · [이름 변경 및 운영 이전 안내](docs/PROJECT_RENAME_20261020.md)
수집한 기사·댓글을 바탕으로 이슈의 사실과 관점을 비교하는 연구용 프로젝트입니다. 저장된 분석을 조회하며 독자 방문마다 LLM 분석을 실행하지 않습니다.

이 통합본의 소스 기준은 Python 백엔드 **0.16.65**, 기존 Streamlit 화면, React 프론트 **0.3.0**, 재현 가능한 성능 실험 코드를 함께 관리합니다. 각 앱은 별도로 실행됩니다. 기존 서버에 프론트 확장만 적용하면 백엔드 버전은 유지되며 실험 기록에는 실제 버전을 사용합니다.

## 무엇을 검증했나

| 항목 | 상태 |
|---|---|
| 공유 홈 스냅샷·조회 경로·지연 초기화·Streamlit 세션 탐색 | 기존 두 노트북 실측 완료. 당시 버전/표본/예외는 원문 기록 유지 |
| 무료 우선 라우터·유료 백업 | 코드 추가. 실제 공급자 호출 검증 상태는 각 문서에 구분 |
| React 통합·공통 A/B 도구 | 두 노트북 A/B 스모크 및 ABBA 실측 완료. 네 실행 모두 실패·생략 0 |
| Streamlit ↔ React 개선율 | 비교 게이트 통과. 홈 평균 65.1%, 전체 상세 82.4%, 6단계 누적 행동 지연 69.0% 감소 |
| React 기본 운영 모드 | 상태 기반 기동·모드 전환·LAN 진단 구현 및 자동 검사 완료. 사용자 환경의 실제 전환·새 운영 빌드 기능 QA는 적용 후 확인 |

기존 Streamlit 내부 개선율을 React 도입의 성과로 합산하지 않습니다.

이번 React 비교는 총 48방문, 실제 최대 동시 3의 작은 표본입니다. 통계적 유의성·최대 수용량·운영비 절감액을 주장하지 않습니다. [조건·전체 지표·한계·재현](docs/performance/FRONTEND_AB_20261018.md)과 [검증 결과 JSON](docs/performance/frontend-ab-20261018.json)을 함께 제공합니다.

## 구조와 실행

기존 서버의 기본 화면을 React로 운영하려면 venv가 활성화된 Linux/WSL 프로젝트 루트에서 다음 명령을 사용합니다.

```bash
python scripts/run_app.py start --mode react
python scripts/run_app.py doctor
```

재부팅 후에는 `python scripts/run_app.py start`로 마지막 성공 모드를 기동합니다. [기존 환경 적용·Streamlit 전환·Windows LAN·기능 QA](docs/REACT_RUNTIME.md)를 먼저 확인하세요. 수집·분석 스케줄은 별도입니다.

| 위치 | 역할 |
|---|---|
| `src/progcons/` | 수집·분석·API·공통 조회·캐시 |
| `streamlit_app.py` | 기존 독자 화면, A/B의 A |
| `frontend/` | React 화면, A/B의 B |
| `scripts/` | 운영·관측·부하·비교 도구 |
| `docs/` | 설계·적용 절차·실측 근거 |
| `compose.yaml` | 기존 PostgreSQL·Redis·Nginx |
| `compose.frontend-ab.yaml` | 선택적인 React 8081 제공 설정 |
| `compose.runtime-react.yaml`, `compose.runtime-streamlit.yaml` | 기본 80번 화면을 선택하는 운영 구성 |
| `scripts/run_app.py` | 재부팅 후 상태 기반 기동·모드 선택·health 진단 |

가상 프론트만 확인하려면 Node 22.12 이상에서:

```bash
cd frontend
npm ci
npm run dev
```

기본은 가상 데이터입니다. 실제 API 연결/전체 화면 A/B 빌드와 두 노트북 절차는 [프론트 통합과 A/B 실행](docs/FRONTEND_INTEGRATION_AB.md)을 따릅니다. 기존 서버의 `.env`를 예제로 덮어쓰지 않습니다.

## 설계와 근거

- [ProgCons 문제 정의·사회과학 근거·효용 가설](docs/PROBLEM_MOTIVATION_AND_UTILITY.md)
- [기사별 도입 전후 효용 평가 v2 초안](docs/UTILITY_EVALUATION_V2_PROTOCOL_DRAFT.md)
- [두 노트북 기존 검증·최적화 기록](docs/PERFORMANCE_END_TO_END_20261017.md)
- [Streamlit 세션 탐색 ABBA 결과](docs/NAVIGATION_ABBA_FINAL_RESULTS_20261017.md)
- [React 통합과 비교 실험](docs/FRONTEND_INTEGRATION_AB.md)
- [기존 설치·운영 상세](README_OPERATIONS.md)
- [무료 우선 라우터](docs/FREE_FIRST_LUNA_BATCH.md) · [유료 백업](docs/PAID_LLM_BACKUP.md)

공개용 재현에는 가상 데이터를 사용합니다. `.env`, DB 백업, 원문·댓글 본문, 개인 정보가 담긴 로그를 저장소에 올리지 않습니다. 이 소스 압축본에는 사용자 운영 DB와 키가 포함되지 않습니다.
