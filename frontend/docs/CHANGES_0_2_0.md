> 이 문서는 0.2.0 당시 변경 이력입니다. 현재 통합본은 0.3.0이며 최신 안내는 ../../docs/FRONTEND_INTEGRATION_AB.md 입니다.

# 0.2.0 — 완료된 0.16.63 백엔드와 호환

## 확인한 사실

0.16.63의 `src/progcons/api.py`는 0.1.0 프론트를 작성했던 기준 파일과 바이트가 같습니다. 새 API를 가정하거나 백엔드 endpoint를 추가할 필요는 없었습니다. 기존 독자 조회 API는 그대로 사용합니다.

0.16.63에는 Redis 공유 홈 스냅샷, Streamlit의 공통 함수 직접 조회, 로컬 reader 지연 초기화, 세션 callback 탐색, read/screen trace가 통합됐습니다. `.env.example`의 기본값은 shared snapshot=true, FORCE_API=false, LOCAL_BACKEND_LAZY=true, SESSION_NAVIGATION=true입니다. 실제 실행 중인 사용자 서버에 이 설정이 적용됐는지는 이 작업에서 확인하지 않았습니다.

## 파일별 수정

| 파일 | 변화 |
|---|---|
| `src/routing.ts` | `menu`·`theme` 링크 호환, 날짜 유효성·명시 여부, 최신 브리핑 선택 |
| `src/App.tsx` | URL/뒤로 가기/테마 동기화, 날짜 변경 후 슬롯 재선택, 자동 갱신 시 상세 탭 유지, 선택적 health 확인 |
| `src/ids.ts` | LAN HTTP에서도 동작하는 32자리 ID. secure-context 전용 randomUUID 의존 제거 |
| `src/actionTracker.ts` | 취소된 행동의 늦은 응답/완료가 다음 행동으로 섞이지 않도록 ID 검증 |
| `src/reader.ts` | 테스트 가능한 GET/캐시/검증/취소 경로. 응답 검증 후 성공 기록. timeout과 abort 구분 |
| `src/api.ts` | 기존 경로 유지, 날짜/이슈 ID 대조, 선택적 `/health`, 기존 API trace 헤더 |
| `src/metrics.ts` | schema 2, action/render/read ID 연결, 브라우저 완료 마커, 실제 확인한 backend version만 기록 |
| `.env.api.example` | 0.16.63 API 연결/계측용 설정. 클라이언트 캐시 off |
| `vite.config.ts` | dev와 preview 양쪽 프록시. localhost 기본값 유지 |
| `deploy/nginx.frontend.conf.example` | 기존 서비스와 별도 포트의 미적용 정적 제공 예시 |
| `tests/` | 계약·라우팅·취소·캐시·오류·추적·LAN ID 검증 23개 |

## 유지한 경계

- 백엔드 파일·설정·데이터·기존 테스트 결과는 수정하지 않았습니다.
- React의 API 경유와 Streamlit의 로컬 함수 직접 호출은 서로 다른 읽기 경로입니다. 로컬 reader 지연 초기화의 개선율을 React의 성과로 가져오지 않습니다.
- 프론트 캐시 off는 탭 메모리 캐시를 끄는 설정입니다. Redis 공유 스냅샷을 끄거나 삭제하지 않습니다.
- 기존 navigation ABBA의 A/B는 links/session이며 React A/B와 다릅니다. B2 TTL 검사 예외와 작은 표본의 한계도 기존 결과에서 유지합니다.
- 기존 `bench_streamlit_ui.py`는 Streamlit 위젯·CSS와 session/links에 결합되어 있습니다. 이 프론트에 그대로 적용할 수 있다고 주장하지 않습니다. 완료 마커와 target hooks는 추후 SPA 어댑터를 위한 계약입니다.
