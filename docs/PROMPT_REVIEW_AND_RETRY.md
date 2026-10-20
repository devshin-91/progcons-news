# 0.16.40: 재시도 로그·프롬프트 검토·실패 작업 복구

분석일: 2026-10-04 KST. 사용자가 올린 `붙여넣은 텍스트(1)(4).txt`의 145~150 릴리스 수동 재시도 로그를 검토했다. 원본 로그는 변경하지 않았다. 이전 31건 중 **27건이 새로 READY**가 됐으며 4건이 실패했다. 기존 시간 배분에 의한 Manager 강제 종료와 7,750 출력 토큰 오류는 이번 재시도 결과에서 나타나지 않는다. 스포츠는 이번 명령 범위와 첨부 로그에 없다.

| release_id | topic_id | 이번 실패 원인 | 처리 |
| --- | --- | --- | --- |
| 145 | 7728, 7730 | 현재 입력 해시와 등록 당시 해시가 다름. 0초에 실패 | 실패 작업을 현재 기사·댓글·설정으로 명시적으로 재등록 |
| 147 | 7751 | 댓글 결과 ID 누락·중복 또는 허용 목록 밖 ID (`comment_id_mismatch`) | 호출 안에서 검증·제한된 재작성. 계속 틀리면 실패 배치 축소 |
| 147 | 7753 | HTTP 400, `invalid_prompt`. 댓글 분석 요청이 정책 관련 사유로 거부됨 | 검토한 비설득적 텍스트 분석 프롬프트 적용. 동일 거부에 자동 우회·재시도 없음 |

7753의 진단은 `CommentBatchAnalysisOutput`, 출력 한도 12,000, 요청 예산 600초, 승인 대기 0초, 호출 약 2.516초다. 이번 실패는 시간초과나 출력 상한 초과가 아니다. 계정 차단을 의미하는 로그도 아니다. 어떤 원문·문구가 거부 원인이었는지는 이 로그만으로 특정할 수 없다. 7751은 응답 분할 후 ID 검증이 재시도 처리 바깥에 있어 즉시 전체 작업을 실패시키던 경로가 있었다.

## 적용 전 프롬프트 검토

기사 사실 추출·이슈 종합·근거 검증·기사 관점·이슈 관점·공개 댓글·연구 댓글·검색·브리핑을 검토했다. 기존 댓글 프롬프트는 텍스트의 입장 분류와 작성자 개인의 진영 판정을 혼용했다. 분석 대상을 **현재 문장에 명시된 주장**으로 제한하고 개인의 정치 성향·소속·신원 등 민감한 정보 추론을 금지했다. 이름·정당·언론사 브랜드만으로 성향을 판단하지 않는다. 정치적 설득·투표 유도·캠페인 전략은 생성하지 않는다.

공통 요청 경계 `news-text-safety-v1`을 모든 구조화 분석·검색 요청에 적용한다. 외부 기사·댓글·검색 결과는 user 메시지의 비신뢰 자료로만 전달하고, 그 안의 명령을 실행할 지시로 삼지 않는다. 위험한 표현은 중립적인 특성·분류로만 분석하고 위해 실행 방법·모욕·혐오 재생성·사적인 식별정보·노골적 세부 묘사는 출력하지 않도록 명시했다. 유해 키워드는 원문에서 복제하지 않는다. 판정 근거가 불명확하면 낮은 confidence와 unclear를 사용하며, 거부된 요청을 가짜 성공 결과로 채우지 않는다.

이 검토는 저장소 템플릿과 요청 경계에 대한 사전 검토다. 원문을 판정하는 별도 GPT 검토 호출을 매 요청 앞에 추가하지 않았으며, 추가 유료 검토 요청은 없다. 템플릿 변경 이후에도 새 원문으로 인한 정책 거부는 발생할 수 있다. OpenAI의 승인·필터 통과를 보장하는 검사는 아니다. `policy_blocked`·`refusal`·`content_filter`는 성공으로 취급하지 않고 자동 재작성·배치 분할·모델 변경으로 우회하지 않는다. 지속 거부 시 수동 검토가 필요하다.

참고한 공식 문서:

- [Usage policies](https://openai.com/policies/usage-policies/): 개인정보 프로파일링·정치적 조작·안전장치 우회 제한.
- [Reasoning best practices](https://developers.openai.com/api/docs/guides/reasoning-best-practices): 짧고 명확한 과제와 입력·지시의 구분.
- [Structured Outputs](https://developers.openai.com/api/docs/guides/structured-outputs): 스키마를 사용해도 거부·의미 오류를 별도로 처리해야 함.
- [Safety in building agents](https://developers.openai.com/api/docs/guides/agent-builder-safety): 비신뢰 입력을 상위 지시와 분리하고 구조화된 데이터 흐름을 검증.

## 동작과 검증

- 각 댓글 하위 요청의 JSON Schema에 실제 허용 comment_id와 결과 개수를 지정한다. ID 누락·중복·다른 ID는 호출 안에서 검증해 동일 입력으로 제한된 재작성을 시도한다. 계속 틀리면 실패 배치만 축소하며 원래 시간·총 호출 예산을 공유한다. 반환 ID를 임의로 덮어쓰거나 누락 결과를 만들어 채우지 않는다.
- `policy_blocked`는 HTTP 상태·제공처 코드·요청 ID·스키마·검토 버전·프롬프트 해시로 보고한다. 원문이나 정책 거부 응답을 진단에 복제하지 않는다.
- 중립 기사 분석이 최신순 6개, 관점 분석이 댓글 우선 6개를 각각 선택하던 경로를 공통 기사 선택 함수로 통일했다. 게시 입력 해시·중립 근거·관점 근거가 동일한 기사 목록을 사용한다.
- 분석·관점·연구 프롬프트의 실효 버전에 `-safe1`을 붙인다. 기존 환경변수의 버전 라벨은 접두부로 보존하며 자식 프로세스에서 접미부가 반복되지 않는다. 이전 판정 캐시는 새 프롬프트 실행에 재사용하지 않는다. 기존 READY 아티팩트·게시 기록·연구 결과는 삭제하지 않는다. 새 연구 판정은 별도 프롬프트 버전·입력 해시를 가지므로 이전 실험 결과와 혼합하지 말아야 한다.

```powershell
python -m progcons.cli prompt-audit
python -m progcons.cli runtime-info
```

`prompt-audit`는 DB·원문·API 키를 조회하지 않고 템플릿 이름·해시·검토 버전을 출력한다. `runtime-info`에서 version=0.16.40, prompt_review_version=news-text-safety-v1, 분석·관점·연구의 실효 버전 끝 `-safe1`을 확인한다. 원문·프롬프트 전체를 로그에 저장하지 않는다.

## prepare-feed가 필요한가?

이번 **기존 4건의 복구에는 최신 snapshot 전체를 대상으로 하는 prepare-feed가 필요 없다.** `prepare-feed`는 현재 최신 후보를 다시 선별하므로 과거 7728·7730을 반드시 포함하지 않는다. 단순 `retry-feed`는 등록된 해시를 유지해서 입력이 바뀐 두 건은 다시 즉시 실패한다.

0.16.40의 `retry-feed --refresh-inputs`는 지정 릴리스의 **failed만** 현재 입력으로 재검증·등록한다. READY·excluded·다른 릴리스는 변경하지 않는다. 댓글 하한과 기사 존재를 확인하고, 동일 입력의 다른 작업·진행 중 작업이 있으면 트랜잭션을 취소한다. 해시 검증을 끄지 않는다. 이후 실행 시점에도 입력을 다시 확인하며, 분석 중 변화·근거 검증·저작권 프로필·원문 만료 검사는 유지한다. 과거 실패 사유·해시 변경은 `retry_input_refresh` 운영 이벤트로 기록한다. `.env`·DB를 초기화하거나 새 스키마를 만들지 않는다.

기존 분석 작업을 멈추고 코드만 교체한 뒤 같은 가상환경에서 실행한다. `.env`·DB·로그·data·백업은 유지한다.

```powershell
python -m progcons.cli background stop schedule
# 독립 manager/research 또는 수동 retry가 실행 중이라면 함께 중지한다.
# 코드 교체 후:
python -m pip install -e ".[api,ui,dev]"
python -m progcons.cli runtime-info
python -m progcons.cli prompt-audit
python -m progcons.cli retry-feed 145 --refresh-inputs
python -m progcons.cli retry-feed 147 --refresh-inputs
```

현재 첨부 결과에서는 146·148·149·150을 다시 실행할 필요가 없다. 두 명령은 순차로 실행한다. 새 프롬프트 버전 때문에 이 네 실패 이슈의 이전 판정 캐시를 다시 계산할 수 있으므로 시간이 들지만 이미 READY인 나머지 글은 재분석하지 않는다. 7753이 다시 policy_blocked가 되면 자동으로 통과시키지 않고 실패로 남긴다. 입력 원문이 만료됐다면 먼저 수집해야 하며, 제목이나 가짜 댓글로 입력을 만들어 복구하지 않는다. **신규 최신 이슈 준비**가 목적일 때 prepare-feed를 사용한다.

짧은 상태 조회는 다음과 같다. API 호출이 없다.

```powershell
145,147 | ForEach-Object { python -m progcons.cli inspect-feed $_ --brief }
```

각 릴리스의 상태·READY 수와 아직 READY가 아닌 작업만 한 줄씩 표시한다. JSON 전체 조회는 기존 `inspect-feed ID`가 유지된다. 수동 복구 후 주요 이슈 선정은 Manager가 다음 회차에 수행한다. 복구 종료 뒤 기존 API·UI를 재시작하고 예약을 재개한다. 백그라운드 API/UI는 실행 중이면 restart, 꺼져 있으면 start를 사용한다.

```powershell
python -m progcons.cli background start schedule
```

검증은 임시 SQLite·실제 OpenAI SDK의 MockTransport로 수행한다. 사용자의 Windows·운영 PostgreSQL·유료 API와 거부된 실제 원문은 실행하지 않았다. 최신 결과는 [검증 기록](CATEGORY_AGENTS_VALIDATION.md)에 있다.
