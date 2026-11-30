# A/B 응답 해시 수정 (2026-10-18.2)

계획 생성 직후 `plan response hashes changed`가 발생할 수 있던 비교 도구의 문제를 수정했다. 캐시 미스 응답의 datetime 직렬화와 Redis JSON 적중 응답은 같은 시각을 `Z`, `+00:00`, 소수점 유무 등 다른 문자열로 표현할 수 있다. 기존 API/local parity 검사는 이를 정규화했지만 계획·proof·부하기의 응답 해시는 원문 문자열을 비교했다.

수정본은 응답 안의 날짜 표현을 UTC 기준으로 정규화한다. timezone 없는 DB 날짜를 UTC로 취급하는 기존 parity 검사 기준을 따른다. 필드를 삭제하거나 실제 값 변경을 무시하지 않는다. 계획 자체의 체크섬은 원문 그대로 검증하며, 구형 해시 형식의 계획은 거절한다. proof 만료·라벨·TTL·실제 응답 변경 검사는 유지한다. 실행기는 통제된 사전 검사 실패 이유를 구체적으로 표시한다.

## 적용

`progcons-frontend-ab-hash-fix.py`를 두 장비에 다운로드하고 각 프로젝트 루트에서 실행한다. 설치기는 A/B Python 도구 3개, 해당 테스트, 이 설명만 갱신하고 기존 파일을 `backups/frontend-ab-hash-fix-*`에 보관한다. 변경된 파일이 없으면 재적용은 아무 것도 쓰지 않는다. API·UI·프론트 빌드·`.env`·DB는 수정하지 않는다.

32GB WSL:

```bash
cd ~/progcons-news-poc
python /mnt/c/Users/<user>/Downloads/progcons-frontend-ab-hash-fix.py --target .
```

16GB PowerShell (기존 프로젝트 루트):

```powershell
python "$env:USERPROFILE\Downloads\progcons-frontend-ab-hash-fix.py" --target .
```

다운로드한 실제 위치가 다르면 패치 파일 경로만 바꾼다. API/UI를 다시 시작하거나 프론트를 다시 빌드할 필요는 없다. 자원 모니터는 유지한다. 구형 계획·proof·실패 로그는 증거로 남기고 새 파일명으로 스모크 계획을 만든다.

## 다시 실행

1. 32GB에서 기존 계측 export가 설정된 셸을 사용한다.
2. 캐시 TTL이 900초 미만이라면 캠페인 시작 전에만 기존 `warm-feed-cache` 절차로 세대를 준비한다. 유효한 A/B 측정 중에는 세대를 바꾸지 않는다.
3. 새 라벨을 `label="A-smoke-$(date +%Y%m%d-%H%M%S)"`로 만든다. 계획은 `frontend/dist-ab/$label-plan.json`으로 생성한다.
4. 같은 계획과 라벨로 proof를 생성하고 `frontend/dist-ab/ab-proof.json`에 게시한다. `passed=true`를 확인한다.
5. 16GB는 게시된 proof의 `run_label`을 읽고 `$label-plan.json`을 내려받는다. proof 확인 후 5분 이내에 같은 라벨로 실행한다. 기존 출력 폴더가 있으면 새 라벨을 쓴다.

## 검증 범위

기존 A/B 비교·설치 테스트와 날짜 표현 차이, 실제 데이터 변경 감지, 구형 계획 거절, 최초 응답으로 만든 계획과 캐시 적중 응답의 일치를 포함한 17개 테스트가 통과했다. 테스트의 응답은 fixtures이며 실제 서버의 응답을 수집한 결과가 아니다. 이 수정만으로 사용자 서버의 스모크 통과나 성능 개선을 주장하지 않는다. 수정 후에도 해시가 다르면 오류에 표시된 home/page 리소스부터 추가 조사한다.
