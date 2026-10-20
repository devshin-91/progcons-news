# Prog & Cons React 0.3.0

Python 백엔드 0.16.65와 한 리포지터리에서 관리합니다. 실행과 배포는 독립적입니다. 기존 0.2.0에서 URL·캐시·trace 호환을 유지하고 전체 화면 A/B 모드와 실행 중 run label을 추가했습니다.

## 개발 확인

```powershell
npm ci
Copy-Item .env.example .env.local
npm run dev
```

기본은 가상 데이터이며 `http://127.0.0.1:5173`. API 개발 연결은 `.env.api.example`을 `.env.local`로 복사한 뒤 현재 API target을 맞추고 Vite를 재시작합니다. 이 설정은 기존 백엔드를 변경하지 않습니다.

## A/B 빌드

```powershell
npm run build:ab
```

`dist-ab`에 API 모드·브라우저 캐시 off·전체 상세·60초 갱신·trace on을 고정한 정적 파일과 `build-info.json`을 만듭니다. 비밀 키는 넣지 않습니다. URL의 `ab_run=B1`로 실행별 측정 태그를 구분합니다. 프론트가 run에 따라 데이터나 캐시 정책을 바꾸지는 않습니다.

A/B에서는 상세의 사실·관점·댓글 분포·키워드를 처음부터 함께 렌더링합니다. 키워드 모듈은 정적으로 포함해 코드 지연 로드 비용을 다음 행동으로 미루지 않습니다. 일반 화면은 탭 레이아웃입니다. 실제 그래프 구현과 디자인은 Streamlit과 다르므로 '제품 화면 교체의 총효과'를 비교합니다.

기존 `dist`는 mock 빌드이고 `dist-ab`가 실측용입니다. Vite dev/preview 성능으로 비교하지 않습니다. 저장소에는 소스와 lockfile을 커밋하고, 빌드 결과는 배포/전달물에 포함합니다.

25개 프론트 테스트와 빌드 검사 범위는 [전체 적용·검증 안내](../docs/FRONTEND_INTEGRATION_AB.md)에 있습니다. 기존 A/B 빌드는 두 노트북 스모크·ABBA 실측을 통과했으며 [조건·결과·한계](../docs/performance/FRONTEND_AB_20261018.md)를 함께 기록했습니다.

## 기본 운영 화면

```bash
npm run build:runtime
```

`dist-runtime`은 API/off/full, 60초 갱신, 독자에게 측정 도구를 표시하지 않는 운영용 빌드입니다. 프로젝트 루트의 `python scripts/run_app.py start --mode react`가 소스 해시가 맞는 빌드를 재사용하고 기존 80번에서 제공합니다. [기동·모드 전환·LAN·별도 기능 QA](../docs/REACT_RUNTIME.md)를 참고하세요. 새 운영 빌드의 실제 장비 QA는 기존 A/B 실측과 구분합니다.

브라우저 JSON schema 2와 API trace 연결은 [측정 설명](docs/AB_TEST_PLAN.md), 학습 순서는 [코드 지도](docs/CODE_MAP.md)를 참고하세요.
