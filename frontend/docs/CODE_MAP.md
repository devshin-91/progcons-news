# 코드 읽는 순서

| 순서 | 파일 | 내용 |
|---|---|---|
| 1 | `src/types.ts` | API JSON 타입과 계약, 안전한 출처 링크 |
| 2 | `src/routing.ts` | 서버 URL 호환과 날짜/시간대 선택 순수 함수 |
| 3 | `src/reader.ts` | async/await, fetch, 캐시, timeout/취소, 검증 후 성공 |
| 4 | `src/api.ts` | 기존 API 경로와 reader 설정 연결 |
| 5 | `src/main.tsx` | React 시작점 |
| 6 | `src/App.tsx` | state/effect/props, URL과 비동기 데이터의 연결 |
| 7 | `src/components/Keywords.tsx` | 브라우저 로컬 상태와 SVG |
| 8 | `src/actionTracker.ts`, `metrics.ts` | 행동별 요청 연결과 브라우저 완료 측정 |
| 9 | `src/ids.ts` | LAN HTTP에서의 임의 ID 생성 |
| 10 | `src/style.css`, `vite.config.ts` | 반응형 화면과 로컬 개발 프록시 |

업데이트할 곳은 `.env.local`의 공개 설정입니다. 백엔드 `.env`나 DB URL을 프론트에 복사하지 않습니다. `tests/reader.test.ts`의 취소/캐시 사례부터 보면 왜 화면 상태와 요청 상태를 분리해야 하는지 확인할 수 있습니다.
