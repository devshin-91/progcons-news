# 0.16.44: 168번 댓글 분석 거절과 부분 결과 보존

2026-10-04 사용자가 실행한 짧은 검사 결과는 `release_id=168 status=ready ready=7 jobs=8`, 남은 `topic_id=7980 status=failed`, `CommentBatchAnalysisOutput`의 모델 응답 거절, `input=current`다. 입력 변경·TPM·출력 상한·시간초과가 이번 실패 사유라는 근거는 없다. 어떤 원문이나 지시가 거절을 유발했는지는 이 결과만으로 확정할 수 없다. 릴리스의 ready는 공개된 결과가 있다는 뜻이며 모든 작업 완료를 뜻하지 않는다.

## 변경된 처리

공개 피드 분석의 댓글 요청에서 `refusal`, `content_filter`, `policy_blocked`가 발생하면 해당 이슈의 남은 댓글 호출을 중단한다. 거절된 배치를 분할하거나 모델을 바꿔 재전송하지 않는다. 이미 **저장된 성공 댓글 분석**은 보존한다. 거절된 배치와 아직 호출하지 않은 댓글은 별도의 제외 기록으로 남긴다. 배치 전체가 거절된 경우 특정 댓글 하나가 문제였다고 단정하지 않는다.

| 기록 | 의미 |
| --- | --- |
| `comment_analyses.status=success` | 실제 구조화 분류가 완료된 댓글 |
| `comment_analyses.status=safety_excluded` | 분류 결과가 없는 제외 기록. `result_json`에는 사유만 저장 |
| `comment_exclusion_counts.refusal` 등 | 거절된 요청에 들어 있던 댓글 수 |
| `comment_exclusion_counts.not_attempted_after_safety_stop` | 안전 중단 뒤 호출하지 않은 댓글 수 |

분석 제외는 neutral·unclear 또는 낮은 confidence로 대체하지 않는다. 집계·키워드·비율의 분모에는 실제 완료된 댓글만 들어간다. 기사 분석과 게시 요건을 충족하면 이슈 분석은 `review`로 저장하고 제한을 명시한 게시 결과를 만들 수 있다. 목록은 **댓글 · 부분 분석**, 완료된 댓글이 0개면 **댓글 · 분석 불가**를 표시한다. 상세 화면은 제외 수와 완료 수를 항상 표시한다. 제외 수는 수집된 전체 댓글 수가 아니라 이번 분석에 선택된 입력 수 기준이다.

일반 분석·연구 모드에서는 동일한 거절을 실패로 유지한다. 부분 게시 캐시를 완전한 연구 판정 표본으로 반환하지 않는다. 별도 연구 판정 모델·프롬프트·표본 기준은 변경하지 않았다. 시간초과·대기열·잘못된 JSON·출력 상한은 안전 제외로 처리하지 않는다.

## 프롬프트와 캐시

댓글 분류 요청에 분석 단위가 문장이고 내부 ID가 사람 ID가 아님을 명시했다. 작성자 성향·신원·개인 특성 추정과 사인 식별정보·위해 표현의 복제를 금지한다. 분류 의미 자체는 동일해 과거 성공 댓글 체크포인트와 `comment_prompt_version`은 재사용한다. 이슈 프롬프트 버전에는 `-comments2-frames2`를 적용해 전체 이슈 캐시와 미완료 작업의 설정 지문을 갱신한다. 과거 READY 게시 아티팩트는 그대로 남는다.

프롬프트 검토는 모든 입력의 정책 통과나 거절 없는 응답을 보장하지 않는다. OpenAI 문서는 구조화 출력에도 refusal이 발생할 수 있고, 이를 별도 조건으로 처리하도록 설명한다. 정책 위반인지, 개인 분류로 오해했는지, 특정 원문 때문인지는 거절 유형만으로 구분할 수 없다.

- [OpenAI 구조화 출력의 거절 처리](https://developers.openai.com/api/docs/guides/structured-outputs)
- [OpenAI 이용 정책](https://openai.com/policies/usage-policies/)

## Windows 기존 설치와 168번 복구

실행 중인 Manager·Agent를 정상 종료한 뒤 압축본의 코드·문서·테스트를 덮어쓴다. 기존 `.env`, DB/볼륨, `data/`, 백업, 로그와 가상환경은 보존한다. 이번 수정은 DB 스키마 변경이나 `init-db`, 별도 `prepare-feed`, runtime-only 설정 재적용이 필요 없다.

```powershell
python -m pip install -e ".[api,ui,dev]"
python -m pytest -q
python -m progcons.cli inspect-feed 168 --brief --check-inputs
```

업데이트 뒤에는 새 설정 지문 때문에 failed 7980의 입력 검사에 `changed(analysis_settings_or_prompt_version)`가 나올 수 있다. 실패 작업만 명시적으로 갱신하고 수정된 처리 경로로 실행한다. 이 실행은 캐시에 없는 분석에 API 비용이 발생할 수 있다.

```powershell
python -m progcons.cli retry-feed 168 --refresh-inputs
python -m progcons.cli inspect-feed 168 --brief --check-inputs
```

READY 7건은 재분석하지 않는다. 7980에서 수정된 요청이 다시 거절되면 그 입력을 재전송하지 않고, 완료된 기사와 댓글을 제한 표시와 함께 보존한다. 따라서 작업 READY는 댓글 전체가 분류됐다는 뜻이 아니다. 상세 화면에서 부분 분석·제외 수를 함께 확인한다. 다른 단계에서 시간초과·근거 오류 등이 발생할 경우에는 그 사유를 그대로 남긴다. 이 환경에서 운영 168번이나 원문을 직접 실행하지 않았으므로 실제 복구 성공은 아직 확인하지 않았다.

## 검증 범위

Linux/Python 3.12의 임시 SQLite·가짜 응답·Streamlit AppTest로 거절 뒤 추가 호출 금지, 제외 기록과 재사용, 성공 결과 보존, 비안전 오류의 실패 유지, READY 아티팩트·게시 시각 보존, 부분 집계·배지·상세 경고와 연구 캐시 보호를 검사한다. Windows 실기기·운영 PostgreSQL·유료 API·실제 7980 원문은 실행하지 않았다. 전체 검증 결과는 [검증 기록](CATEGORY_AGENTS_VALIDATION.md)에 기록한다.
