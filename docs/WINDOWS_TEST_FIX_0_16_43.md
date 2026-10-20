# 0.16.43: Windows 테스트 13건과 168 재시도 점검

후속 0.16.44에서 168번의 실제 남은 실패는 7980의 댓글 응답 거절로 확인했다. 지금의 적용·복구는 [댓글 거절 복구](COMMENT_REFUSAL_RECOVERY.md)를 따른다. 아래는 당시 진단·검증 기록이다.

2026-10-04 제공된 `붙여넣은 텍스트(1)(5).txt`는 Windows/Python 3.11의 pytest 출력이다. 13 failed·356 passed·3 skipped를 확인했다. **168번 retry의 실제 실패 사유나 inspect 출력은 이 첨부에 없다.** 아래 테스트 원인과 168번의 실제 원인을 동일하다고 단정하지 않는다. 이번 압축본은 0.16.41 기사 관점 보완과 0.16.42 두 분야 병렬 분석도 포함한다.

## 13건의 공통 원인과 수정

| 건수 | 원인 | 수정 |
| --- | --- | --- |
| UI 10 | AppTest 날짜 query 값이 문자열 대신 한 원소 리스트로 반환되어 같은 날짜를 다르다고 판정 | URL 값의 마지막 원소를 날짜 문자열로 비교한다. 화면·날짜 필터 동작을 임의로 바꾸지 않는다. 이전 AppTest에 fragment 저장 속성이 없으면 전체 rerun으로 복구를 검증하고, 최신 버전은 fragment rerun 검증을 유지한다 |
| 로그 1 | UTF-8로 쓴 한글 로그를 Windows 기본 cp949로 읽음 | 테스트의 텍스트 읽기·쓰기 인코딩을 명시적으로 UTF-8로 통일한다. 운영 로그 자체는 기존 UTF-8 유지 |
| 제공처 간격 1 | DB에 기록된 승인 시각보다 뒤의 워커 복귀 시각을 측정. 서로 다른 커밋·스케줄링 지연 때문에 0.1초 승인 간격이 0.0666초로 관측됨 | 승인 시각을 반환하고 실제 승인 간격을 더 엄격한 0.099초 기준으로 확인한다. 제공처 대기 간격·쿨다운은 그대로 적용한다. 이 승인이 이후의 실제 HTTP 호출 시작 시각을 보장하는 것은 아니다 |
| API 슬롯 1 | 세 번째 워커가 15초 대기 후 종료. 요청 종료 때 lease 삭제와 SQLite 정리 커밋 사이를 다른 워커가 보면 임시로 TPM 전체를 예약하는 경합이 가능 | 정상 소유자 정리가 끝나면 정확한 예상/관측 예약량으로 돌아간다. usage가 없을 때도 임시 전체 예약을 해소한다. 정리 실패에는 보수적 예약을 유지한다. 테스트 시작·해제 장벽으로 세 워커 중 최대 두 개만 승인되는지 확인한다 |

슬롯 경합은 Windows만의 코드 분기가 아니다. SQLite 커밋과 다른 프로세스 접근의 순서로 재현했고, 실 실행에서 불필요한 TPM 대기를 만들 수 있는 부분을 수정했다. 첨부의 슬롯 실패나 168번에 이 경합이 발생했다고 확정할 수는 없다. 429·정책 거부를 우회하지 않으며 공유 TPM/RPM 및 서버 한도 제어를 유지한다.

Streamlit 공식 [AppTest](https://docs.streamlit.io/develop/api-reference/app-testing/st.testing.v1.apptest)와 [소스](https://github.com/streamlit/streamlit/blob/develop/lib/streamlit/testing/v1/app_test.py)의 query_params 표현 차이를 확인했다. 앱에서 쓰는 `st.query_params`와 테스트 객체의 표현은 같다고 가정하지 않는다.

## 168번은 유료 재시도 전에 확인

프로젝트 가상환경에서 다음 **읽기 전용** 조회를 실행한다. GPT 호출이나 작업 상태 변경 없이 READY를 제외한 작업별 사유와 현재 입력 일치 여부를 한 줄씩 표시한다.

```powershell
python -m progcons.cli inspect-feed 168 --brief --check-inputs
```

| 표시 | 의미·다음 단계 |
| --- | --- |
| `input=changed(analysis_settings_or_prompt_version)` | 기존 대기 작업의 모델·프롬프트·분석 설정 지문과 현재 설정이 다름. 기사 관점 프롬프트 보완 전 등록된 작업에서 발생할 수 있음 |
| `input=changed(article_set)` 또는 `comment_set` | 등록 후 기사·댓글 입력 지문이 달라짐 |
| `input=current` | 현재 입력과 등록 입력은 일치. 기존 오류 사유에서 출력 중단·TPM/RPM 대기·HTTP timeout·근거 ID·정책 거부 등을 구분해야 함 |
| `input=unavailable` | 입력 검사 중 DB/데이터 오류. 표시한 오류 종류와 실제 상태를 먼저 확인해야 함 |

**failed이며 input=changed인 경우에만** 다음 명시적 입력 재검증을 사용한다. 기존 READY는 보존한다. 실제 복구 분석은 API 비용을 사용하므로 예약·수동 분석이 겹치지 않는 시간에 실행한다.

```powershell
python -m progcons.cli retry-feed 168 --refresh-inputs
```

기존에도 `--refresh-inputs` 기능은 있었지만 단순 retry는 입력 지문을 바꾸지 않았다. 0.16.43은 일반 retry에서 이미 변경된 failed 입력을 발견하면 **작업을 queued로 바꾸거나 시도 수를 올리기 전에 멈추고** 위 명령을 안내한다. 오류 기록·READY·다른 릴리스는 유지한다. 입력 재검증은 현재 기사 존재·댓글 하한·running·동일 입력의 다른 작업 충돌을 검사한다. 검증 실패는 임의로 조건을 완화하지 않는다.

input=current라면 입력 갱신이 해결책이라는 근거가 없다. 짧은 조회 결과를 공유하여 실제 오류에 맞춰 수정한다. failed가 남아 있으면 resume-feed 대상이 아니다. queued만 남아 있고 최근 running/failed가 없을 때는 `resume-feed 168`로 미착수 작업을 재개한다. 기존 성공 결과를 다시 계산하는 전체 prepare-feed/force는 이번 점검에 필요 없다.

## 적용·검증 명령

예약 Manager·수동 GPT 작업을 종료하고 코드 파일을 교체한다. 기존 `.env`·DB/볼륨·백업·로그·data 누적 파일을 보존한다. 0.16.42를 이미 적용했으면 이번에는 실행 설정 변경이나 DB 초기화가 필요 없다.

```powershell
python -m pip install -e ".[api,ui,dev]"
python -m progcons.cli runtime-info
python -m pytest -q
```

runtime-info의 버전이 0.16.43인지 확인한다. 0.16.40에서 바로 적용한다면 [두 분야 병렬 적용](CYCLE15_16_PARALLEL_ANALYSIS.md)의 runtime-only 설정 갱신도 따른다. API·UI·예약은 검증 후 기존 방식으로 재시작한다.

빠르게 이번 실패 원인만 점검하려면 다음 명령을 쓴다.

```powershell
python -m pytest -q tests/test_api_limits.py tests/test_manager_runtime.py tests/test_provider_pacing.py tests/test_ui_connection.py tests/test_prompt_recovery.py
```

## 실제 수행한 검증

- Linux/Python 3.12·Streamlit 1.65·임시 SQLite·실제 spawn·가짜 SDK 응답: **375 passed / 82.69초**.
- 별도로 설치한 Streamlit 1.51/Altair 5.5: UI **11 passed / 2.49초**. 이전 도구에서는 timer 복구를 전체 rerun으로 검사하고 최신 도구에서는 fragment rerun을 검사했다.
- lease 삭제 직후 다른 클라이언트가 TPM 전체 예약을 기록하는 순서를 강제로 재현했다. usage 없음/usage 1500 모두 소유자 정상 정리 후 올바른 예약으로 복구했고, 다음 호출이 승인됐다.
- 읽기 전용 입력 검사와 일반 retry의 변경 입력 사전 중단을 검사했다. 기존 READY·오류·시도 수를 보존했다.
- Ruff, CLI 도움말, 메타데이터·압축 파일 검증을 수행했다.

**Windows 실기기·운영 PostgreSQL·운영 168 릴리스·유료 API는 여기서 실행하지 않았다.** 해당 환경에서의 전체 통과나 168번의 복구 완료를 주장하지 않는다. 이전 테스트 결과는 당시 환경의 기록으로 유지한다.
