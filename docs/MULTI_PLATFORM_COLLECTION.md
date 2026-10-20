# 멀티 플랫폼 뉴스 수집

> `.env.example`의 `RIGHTS_PROFILE=research`는 기존 비공개 수집·분석을 실행합니다. 외부 공개 전에는 [출처별 이용 조건](PORTFOLIO_RIGHTS.md)과 [임시 데이터 보관 정책](DATA_RETENTION.md)을 확인하세요. 가상 데모는 `RIGHTS_PROFILE=portfolio`입니다.


## 결론

수집 대상은 NAVER, Daum, Google News의 세 플랫폼이다. 플랫폼별 노출 결과를 그대로
합치면 같은 기사가 중복될 수 있으므로, 기사 본체는 하나로 유지하고 플랫폼 노출만
`article_platform_refs`에 누적한다.

여러 플랫폼에서 기사를 수집하지만 댓글 수집은 NAVER 기사에 한정된다.
따라서 기사 프레이밍 편향과 이슈 발견 편향은 줄일 수 있지만, 댓글 여론을 한국 전체 여론으로
해석해서는 안 된다.

## 수집 방식

| 플랫폼 | 구현 | 인증 | 주의점 |
|---|---|---|---|
| NAVER | API HUB 뉴스 검색 | Client ID/Secret | API HUB 인증 정보 필요 |
| Daum | Kakao Daum 웹문서 검색 + 뉴스 도메인 제한 | Kakao REST API 키 | 현재 전용 뉴스 검색 API가 아님 |
| Google News | `news.google.com/rss/search` | 없음 | 공개 API 계약이 아닌 실험 RSS 어댑터 |

Kakao 공식 문서의 현재 Daum 검색 API 목록에는 웹문서·동영상·이미지·블로그·책·카페만 있고
뉴스 전용 endpoint는 없다. 따라서 `v.daum.net`, `news.daum.net` 도메인으로 웹검색 범위를
제한한다.

Google Search Console의 Google News 검색 유형은 본인 사이트의 노출 성과를 조회하는 기능이며,
전체 Google News 기사를 수집하는 API가 아니다. 이 프로젝트는 검색결과 HTML을 스크래핑하지
않고 지역·언어가 고정된 RSS 결과만 읽는다. RSS 형식이 변경되면 해당 source만 실패로 기록되고
다른 플랫폼 수집은 계속된다.

## 설정

`.env`에 다음 값을 설정한다.

```dotenv
KAKAO_REST_API_KEY=카카오_앱_REST_API_키
GOOGLE_NEWS_LANGUAGE=ko
GOOGLE_NEWS_COUNTRY=KR
GOOGLE_NEWS_EDITION=KR:ko
```

Google News와 Daum source는 `config/sources.yaml`에서 기본 활성화되어 있다. Daum은
`KAKAO_REST_API_KEY`가 비어 있으면 source별 실패로 기록되므로 실행 전에 키를 입력한다.

```yaml
enabled: true
```

## 실행 및 확인

```bash
python -m progcons.cli collect
python -m progcons.cli source-coverage
```

`source-coverage` 출력:

- `article_source_counts`: 최초로 기사를 만든 수집기별 기사 수
- `platform_exposure_counts`: 중복 병합 후 플랫폼별 노출 수
- `multi_platform_articles`: 둘 이상의 플랫폼에서 발견된 동일 기사 수

최초 수집기만 보면 중복 병합된 플랫폼 정보를 놓치므로 편향 점검에는 반드시
`platform_exposure_counts`를 사용한다.

## 중복 처리

기사 단위 병합을 통과한 뒤에도 같은 실세계 사건이 수집 시점별 Topic으로 반복될 수 있다.
모든 플랫폼의 Topic은 GPT 분석 전에 공통 issue family로 병합한다. 이미 게시된
family는 다시 분석하지 않고, 기존 게시 중복은 가장 품질이 높은 한 건만 남긴다. 공유 기사
ID가 있으면 플랫폼의 카테고리 매핑이 달라도 동일 family로 처리한다.

수집·분석에서 반려된 후보도 Decision Ledger에 남긴다. 이후 다른 플랫폼에서
같거나 매우 유사한 제목이 들어오면 API/LLM 호출 전에 재사용한다. 기본 비교는 로컬 문자열
연산이며, 경계 후보에는 로컬 임베딩을 기본 사용한다. OpenAI 비용은 발생하지
않는다.

1. canonical URL 또는 content hash가 같으면 기존 기사에 플랫폼 참조를 추가한다.
2. 최근 48시간 기사 중 제목 토큰 Jaccard 유사도가 0.92 이상이면 동일 기사로 보고 플랫폼
   참조를 기존 기사에 추가한다.
3. 동일 사건의 서로 다른 언론사 기사는 삭제하지 않고 Topic 군집화 단계에서 같은 이슈로 묶는다.
4. 제목이 비슷하더라도 다른 보도일 수 있으므로 임계값을 과도하게 낮추지 않는다.

## Topic 순위 반영

Diversity 구성 요소는 다음처럼 계산한다.

```text
Diversity = 0.70 × PublisherDiversity + 0.30 × PlatformDiversity
```

플랫폼 수가 많다는 이유만으로 이슈가 순위를 독점하지 않도록 전체 이슈 점수에서 Diversity의
비중 20%는 그대로 유지한다.

## 운영 주의

- Daum 웹검색은 뉴스 전용 endpoint가 아니므로 주기적으로 비뉴스 결과 비율을 확인한다.
- Google News RSS URL을 원문 URL로 해독하기 위한 비공식 우회 코드는 사용하지 않는다.
- Google/Daum 기사에 NAVER 댓글이 없으면 공개 피드 댓글 기준을 단독으로 통과하지 못할 수 있다.
- 세 플랫폼 모두에서 반복 노출된 기사만 수집하는 방식은 오히려 대형 언론사 편향을 키울 수
  있으므로, 플랫폼별 수집 수와 언론사별 수를 함께 모니터링한다.
