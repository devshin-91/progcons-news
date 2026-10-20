# A/B 통합 안내

현재 버전은 프론트 0.3.0 / 저장소 백엔드 0.16.65다. 실행 절차는 [상위 프로젝트 안내](../../docs/FRONTEND_INTEGRATION_AB.md) 한 곳에서 관리한다.

- A: 최적화된 Streamlit의 로컬 공통 함수/공유 캐시/세션 탐색
- B: React → 기존 API/같은 공유 캐시, 브라우저 메모리 캐시 off
- 기존 Streamlit 전용 runner와 별도로 `scripts/bench_frontend_ab.py`가 단일 방문/이슈 계획을 두 UI 어댑터에 적용
- 스모크 후 ABBA. 데이터·설정·generation·TTL·완료 마커·SQL trace가 맞지 않으면 감소율 미산출
- 프론트가 더 빠르다고 전제하지 않고 회귀도 표시. 실제 측정 결과는 아직 없음

`npm run build:ab`는 API/off/full을 고정하고 키워드 모듈을 초기 JS에 포함한다. 일반 탭 개요와 기존 Streamlit 전체 상세를 섞지 않는다. `/build-info.json`으로 빌드를 확인한다. URL `ab_run`은 계측 태그만 바꾼다.

브라우저 JSON은 schema 2다. `view_ready_ms`의 `action_id=render_id`, `reads[].trace_id`로 API read trace를 연결한다. `trace_sent=true`, `cached=false`인 API 읽기만 서버 행이 존재한다. 브라우저 완료 시간과 Python fragment wall time은 다른 계층이다. 완료 마커는 실제 DOM과 함께 외부 타이머로 확인한다.

`fetch_json_ms`는 body 수신·parse·검증 시간이고 순수 서버 시간이 아니다. `body_bytes`는 압축 해제한 UTF-8 길이이며 전송 bytes가 아니다. Web Vitals는 페이지 숨김/입력 이후 확정될 수 있고 누락은 0이 아니다. 탭 메모리는 새로고침 시 사라진다. A/B 빌드는 부하기가 각 방문의 값을 수집할 수 있게 snapshot 함수를 제공한다.

실측 전의 자동 테스트는 결과 수집·실제 브라우저 어댑터의 검증을 대신하지 않는다. A/B 최초 스모크에서 Streamlit 버전의 위젯 DOM과 Playwright 동작을 확인해야 한다.
