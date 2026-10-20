# 비공개 연구 PoC와 공개 전환 범위

## 모드별 실제 동작

| `.env` 설정 | 동작 | 용도 |
| --- | --- | --- |
| `RIGHTS_PROFILE=research` | 기존 NAVER·Google News·Daum 수집, NAVER 댓글 후보·댓글 수집, 이슈 분석·연구·화면 표시 | 비공개 개발 실험. `.env.example`의 선택값 |
| `RIGHTS_PROFILE=portfolio` | 수집·분석 명령 차단, 가상 기사·댓글·지표 UI/API 표시 | 대외 발표용 샘플 화면. `.env`가 없을 때 코드 기본값 |
| `RIGHTS_PROFILE=licensed` | 확인된 직접 제공 소스만 처리. 데이터셋·댓글 확인 플래그와 소스별 허용 범위 요구 | 별도 권리를 확보한 공개 데이터셋 |

멘토의 의견은 **상업적 이용이나 대외 홍보를 하지 않는 현재 개발 단계**에 대한 실무적 판단입니다. 사용 중인 API 약관, 원 언론사 기사·댓글 이용조건, 외부 LLM 전송 조건을 면제하는 허락으로 해석하지 않습니다. `research` 프로필은 이를 자동 판별하는 기능이 아니며, 공개 서버에 그대로 배포하지 마세요.

- [NAVER Developers 검색 API 약관](https://developers.naver.com/products/terms/) 2.3은 검색 데이터의 AI 입력과 목적 외 저장·캐싱을 금지하고, 2.4의 제한된 임시 캐시는 서비스 연속성 목적에 한정합니다. 프로젝트의 NAVER API HUB 키에 적용되는 개정 약관도 별도 확인하세요. [2026년 NAVER API HUB 약관 개정 공지](https://www.ncloud.com/support/notice/all/2243).
- [카카오 담당자 답변](https://devtalk.kakao.com/t/api-llm/151458/5)은 Daum 검색 API 결과를 외부 LLM API로 전송하는 사용을 제한합니다. [캐싱에 관한 다른 답변](https://devtalk.kakao.com/t/api/151584)은 이용 편의와 최신성 갱신을 전제로 한 사례이며, 뉴스 결과의 AI 입력 허락을 뜻하지 않습니다.
- 원문을 72시간 뒤 지워도 **수집·외부 모델 전송·파생 결과 공개 행위의 허용 여부는 그대로 남습니다.** 이 보관기간은 장기 보관을 줄이는 구현상의 기본값일 뿐 면책 규칙이 아닙니다.

## 공개 가능한 데이터셋으로 전환

1. 연구용 DB와 캐시를 공개 DB에서 분리하고 각 출처의 수집, 저장, 로컬 분석, 외부 LLM 입력, 결과 공개, 보관기간을 각각 확인합니다. 검색 API를 URL 발견에 사용한 경우에도 결과·파생물의 사용 조건을 확인합니다.
2. `config/sources.yaml`에서 기존 세 검색 소스의 `enabled`를 모두 `false`로 변경합니다. 직접 제공 RSS/HTML/browser 소스에는 `rights_reference`, `rights_for_storage`, `rights_for_local_analysis`, `rights_for_ai`, `rights_for_public_display`, `publisher`, `allowed_domains`를 설정합니다. 본문 수집은 `rights_for_full_text: true`가 필요합니다.
3. 새 `.env`에서 `RIGHTS_PROFILE=licensed`, `RIGHTS_DATASET_CONFIRMED=true`를 사용하고, 댓글에 별도 허용 범위가 확인된 경우에만 `RIGHTS_COMMENTS_CONFIRMED=true`와 해당 입력 어댑터를 활성화합니다. 현재 자동 NAVER 댓글 어댑터는 `licensed` 경로에서도 사용할 수 있는 허가된 입력으로 간주하지 않습니다.
4. API/UI와 모든 작업 프로세스를 재시작하고 게시·캐시·백업의 데이터를 검토합니다. 기존 DB와 백업은 자동으로 허가된 자료로 바뀌지 않습니다.

UI와 API는 기사 본문·댓글 원문을 반환하지 않습니다. `/articles/{id}/comments`는 원문 조회를 제공하지 않으며 오래된 번들에 남은 인용문도 화면 반환 전에 제거합니다. 발행된 요약·출처 제목·URL·연구 지표는 남을 수 있으므로 [임시 보관 정책](DATA_RETENTION.md)의 구분을 확인하세요. 포트폴리오 발표는 `portfolio`의 가상 데이터를 사용할 수 있습니다.
