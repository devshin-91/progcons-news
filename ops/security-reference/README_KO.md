# Prog/Cons 보안 점검 파이프라인 v0.1

2026-10-21 KST · 기존 보안 작업과 독립적인 점검 전용 패키지

기존 문서에 있던 보안 점검 명령을 개별 Python 모듈로 나누고, 공통 실행기로 연결했다. 모듈별 실행, 프로필별 실행, 선행 조건 처리, 제한시간, 결과 집계와 증거 해시를 제공한다. 앱 소스에 덮어쓰거나 서비스를 설치하는 패치가 아니다.

**기준 자료:** `docs/BASELINE_20261020.md` — 기존 종합 보안 운영서의 현재 v2 사본. 기준은 SEC-01~10과 SSH 터널 관리 경로다. 진행 중인 다른 대화에서 새로 적용한 내용은 아직 자동 병합하지 않았다.

## 빠른 시작

Ubuntu/WSL 또는 점검 PC에서 Python 3.10 이상을 사용한다. 실행기 자체는 표준 라이브러리만 사용하므로 별도 venv·pip install이 필요 없다. 대상 앱의 Python 인벤토리와 회귀는 설정한 **앱 venv의 Python**으로 실행한다.

```bash
python3 -m zipfile -e progcons-security-pipeline-20261021.zip .
cd progcons-security-pipeline
cp config/local.example.json config/local.json
```

`config/local.json`에서 프로젝트 경로, 앱 Python 경로, 공개 origin, 실제 게시 데이터가 있는 날짜, 컨테이너 이름을 수정한다. 예시의 UID/GID·capability는 **기존 32GB WSL 검증값**이다. 새 서버 값은 격리 시험으로 확정한 뒤 수정한다. 클라우드는 `config/cloud.example.json`을 복사하고 실제 도메인·경로로 바꾼다.

```bash
# 기본은 실행 계획만 출력: 대상 요청이나 시스템 조회 없음
bash run.sh --config config/local.json --profile web

# 공개 HTTP 경계 검사: GET 22회 + 무효 입력 POST/PUT 4회와 health GET 1회
bash run.sh --config config/local.json --profile web --run

# 한 모듈만 실행 (--only는 반복 가능, 필요한 선행 모듈 포함)
bash run.sh --config config/local.json --only firewall --run
```

`origin`은 Nginx 공개 진입점이다. 호스트 점검에서는 `http://127.0.0.1`, 다른 PC에서 배포 환경을 점검할 때는 `https://실제도메인` 또는 `http://배포IP`를 넣는다. `admin_origin`은 관리자 PC에서 연 SSH 터널의 `http://127.0.0.1:18000`이다. 두 주소의 역할을 구분한다.

## 점검 흐름

1. 설정과 모듈 구성을 검증한다.
2. 선택한 모듈 및 선행 모듈의 순서를 정한다.
3. 각 모듈을 독립 프로세스로 순차 실행한다.
4. 실패한 모듈의 종속 모듈은 SKIP, 독립 모듈은 계속 실행한다.
5. 모듈별 체크포인트와 증거를 저장하고 JSON·Markdown 보고서를 만든다.

| 프로필 | 모듈 | 실행 위치와 영향 |
|---|---|---|
| `host` | secret-permissions, host-api, containers, firewall, os-state | 대상 Ubuntu 호스트. 시스템·파일 권한 조회, APT 시뮬레이션 |
| `inventory` | python-inventory | 앱 venv의 pip check·설치 패키지 SBOM |
| `web` | http-read, http-write-denied | 공개 origin에 순차 HTTP 요청. 유효 레코드·자격증명 전송 없음 |
| `external` | http-read → external-ports | 반드시 다른 점검 PC. 공개 HTTP와 지정 내부 포트의 TCP 도달성 |
| `admin` | admin-tunnel | SSH 터널을 연 관리자 PC. /admin의 무인증 401 Basic 요구 확인 |
| `regression` | security-regression | 앱 개발/시험 복사본 권장. 기존 인증·읽기·SSRF 회귀 실행 |
| `scans` | python-inventory → vulnerability-scan | 대상 호스트. Trivy·Docker 필요. 취약점 DB 통신·이미지 임시 archive·CPU/디스크 사용 |
| `all` | 모든 모듈 | 호스트·외부 PC의 관점이 달라 일반 운영에 권장하지 않음. 모듈을 제외한 항목은 전체 안전 판정에 포함되지 않음 |

HTTP는 기존 검증기의 고정 경로를 사용한다. redirect를 따라가지 않고 인증서를 검증하는 HTTPS 연결도 지원한다. 요청 완료 후 최소 1초(기본 1.1초) 간격이며, 공개 web 프로필의 요청 상한은 27회다. POST/PUT는 기존 SEC-01의 무효 문자열 ID·빈 JSON만 사용한다. 유효한 분석·수집·댓글 import를 실행하지 않는다.

GET 요청도 대상 앱의 정상 캐시·접근 로그를 발생시킬 수 있다. 스캐너는 자체 캐시를 갱신할 수 있다. 점검기가 정책을 설치하거나 앱 데이터 변경 명령을 실행하는 구조는 아니다.

## 호스트 점검

```bash
# nsenter, /proc 조회 및 방화벽 --check에 필요한 권한으로 실행
sudo python3 -m secpipe.runner --config config/local.json --profile host --run

# 앱 Python 선택은 설정의 python 값: 실행기의 Python과 분리
python3 -m secpipe.runner --config config/local.json --profile inventory --run
```

호스트 프로필은 UID/GID/Groups, 실제 CapEff/CapBnd/CapAmb, NoNewPrivs, seccomp, 서비스 네임스페이스의 소스 ro, systemd 격리 속성을 조회한다. DB/Redis의 바인딩과 host network 여부도 검사한다. 방화벽은 기존 `/usr/local/libexec/progcons-api-firewall.py --check`만 호출한다. 파일/명령 미설치와 권한 부족은 ERROR다. sudo를 내부에서 자동 실행하지 않는다.

`os-state`는 `apt-get --simulate --with-new-pkgs upgrade`를 수행한다. apt update/upgrade·reboot는 실행하지 않는다. APT 마지막 성공시각이 없거나 24시간을 넘으면 WARN이다. 전체 업데이트 후보를 보안 업데이트 개수로 표기하지 않는다.

환경파일은 값 없이 mode와 현재 Git index만 검사한다. .env/.env.compose의 world 접근·group 쓰기·실행권한은 FAIL이다. 전체 비밀정보 탐지와 과거 Git 이력 스캔은 포함하지 않는다.

## 외부 경계와 관리자 터널

외부 점검 PC에 이 패키지를 풀고, 복사한 설정에 다음 값을 넣는다.

```json
{
  "origin": "https://실제서비스도메인",
  "external_host": "실제서비스도메인",
  "external_observer": true
}
```

위 조각은 전체 설정 파일의 해당 필드를 바꾸는 예시다. origin과 external_host의 hostname은 같아야 한다. 다른 PC에서 실행한다는 뜻의 external_observer는 자동 추정하지 않는다. TCP 포트는 기존 범위인 8000/5432/6379/8081/8787로 제한된다. DNS가 반환한 IPv4/IPv6를 각각 확인한다. 열린 포트는 FAIL, connection refused는 해당 시점 연결 거부 PASS, timeout·unreachable은 WARN이다. timeout만으로 방화벽이 제대로 작동한다고 확정하지 않는다.

```bash
python3 -m secpipe.runner --config config/external.json --profile external --run
```

관리자 PC에서 먼저 기존 방식으로 터널을 연다. 다음 키·계정·서버 주소는 실제 값으로 바꾼다.

```bash
ssh -i /path/to/key -N -o ExitOnForwardFailure=yes \
  -L 127.0.0.1:18000:127.0.0.1:8000 ubuntu@SERVER_PUBLIC_IP
```

다른 터미널에서:

```bash
python3 -m secpipe.runner --config config/external.json --profile admin --run
```

관리자 모듈은 암호를 보내지 않는다. 503은 미설정 또는 서비스 불가 FAIL, 401 + Basic challenge는 해당 인증 경계 PASS다. 올바른 암호 로그인·오인증 거부·관리 기능 성공은 수동 확인 항목이다. 공개 /admin 차단 PASS와 터널 관리자 설정 확인을 구분한다.

## 취약점 스캔과 회귀

```bash
python3 -m secpipe.runner --config config/local.json --profile scans
python3 -m secpipe.runner --config config/local.json --profile scans --run
python3 -m secpipe.runner --config config/local.json --profile regression --run
```

스캔은 이미 준비한 Trivy CLI와 실행 Docker 접근권한이 필요하다. Trivy를 자동 설치하지 않는다. 기존 문서의 도구 기준은 0.76.0이며 여기서 최신 버전이라고 주장하지 않는다. 실제 scanner 버전을 증거로 남긴다.

Python SBOM과 스캐너가 인식한 이름/버전을 비교한다. 패키지 인벤토리가 비면 ERROR, 미인식 패키지는 WARN이다. 컨테이너는 태그 대신 실행 컨테이너의 immutable ImageID를 읽어 archive로 저장한 뒤 스캔한다. 스캔 결과의 ImageID 일치와 스캔 중 이미지 변경 여부를 검사하고 플랫폼을 기록한다. 정상 종료·예외에서는 임시 archive를 삭제한다. 강제 종료/전원 중단 후 남은 `*.image.tar`는 해당 실행 디렉터리를 확인하고 제거한다.

기본 gate는 CRITICAL/HIGH가 있으면 FAIL이다. MEDIUM/LOW/UNKNOWN만 남아도 WARN이므로 0건과 구분된다. 기존 PostgreSQL의 313건을 자동 승인 예외로 사용하지 않는다. 도구가 exit 0을 반환했다는 이유로 0건으로 처리하지 않는다. Trivy 원본의 이미지 환경변수/빌드 이력을 보관하지 않고, 보고서는 패키지·CVE·심각도 등 허용 필드만 저장한다. 취약점 수가 실제 악용 가능성과 같다는 뜻은 아니다.

스캔은 이미지 세 개를 순차 처리하므로 디스크에 최대 이미지 하나의 archive 공간이 필요하다. 모듈 전체 제한시간은 30분이다. 부족한 권한·실행 파일·스캔 실패는 ERROR이며 후속 HTTP 등 독립 모듈을 막지 않는다.

회귀는 기존 `test_write_api_security.py`, `test_public_read_security.py`, `test_public_http_security.py`만 실행한다. 테스트 파일 누락은 ERROR, 0개 수집 또는 skip은 WARN이다. 실제 NAVER/Kakao 수집·유료 LLM·운영 DB 정상 쓰기를 검증하는 단계는 없다.

## 결과와 CI/운영 파이프라인 연결

매 실행은 `evidence/UTC시각-랜덤값/`에 새 디렉터리를 만들며 기존 결과를 덮어쓰지 않는다. 파일은 0600, 실행 디렉터리는 0700이다. `report.json`은 상세 판정·증거·실행시간·코드/설정/파이프라인/증거 SHA256을, `report.md`는 사람이 읽는 요약을 담는다. 해시는 변조 탐지 보조이며 서명이 아니다.

| 판정 | 의미 |
|---|---|
| PASS | 선택한 항목의 기대값을 실제 관찰 |
| FAIL | 기대 정책 불일치 또는 설정한 취약점 gate 초과 |
| WARN | 미확정·coverage 부족·운영 후속 검토 필요 |
| ERROR | 도구·권한·경로·시간 초과 등으로 점검 실패 |
| SKIP | 선행 점검 미통과로 실행하지 않음 |

종료코드: 전체 PASS=0, FAIL=1, ERROR=2, WARN/SKIP=3. 여러 상태가 섞이면 ERROR > FAIL > WARN/SKIP > PASS 순서다. `--strict`는 WARN/SKIP를 exit 1로 매핑한다. **기본 실행에서도 경고를 성공 종료로 숨기지 않는다.**

운영 파이프라인에서는 배포 반영·health 확인 후 아래 명령을 명시적 단계로 연결할 수 있다.

```bash
python3 -m secpipe.runner --config /path/to/security.json \
  --profile web --strict --run --output /path/to/security-evidence
```

공유 GitHub runner의 127.0.0.1은 운영 서버가 아니다. 공개 HTTP는 접근 가능한 점검 runner에서, host/scans는 해당 호스트나 준비한 격리 runner에서 실행한다. 실제 CI/CD 파일이나 스케줄러는 이번 패키지가 수정하지 않는다. cron/systemd/기존 자동화는 같은 CLI를 호출하면 된다. 외부로 결과를 전송하는 기능은 없다.

## 새 점검 추가

1. `secpipe/modules/new_check.py`에 `check(config, out)` 함수를 만든다.
2. `common.result(status, summary, evidence)`를 반환하고 민감정보 원문을 출력하지 않는다.
3. `secpipe/pipeline.json`에 id, script(확장자 제외), profiles, timeout, sec, 필요하면 depends_on을 등록한다.
4. 새 프로필 이름이면 runner.py의 PROFILES에도 등록한다. 기존 프로필에 넣으면 추가 변경은 필요 없다.
5. `--only 새-id`로 계획 확인 후 실행하고, 문서의 범위·성공 기준과 의미 있는 검증을 추가한다.

명령을 JSON 문자열에 넣고 shell=True로 실행하는 방식은 사용하지 않는다. shell 조각은 scripts/에서 공통 실행기를 호출하며, 실제 점검은 이름이 고정된 Python 모듈이 담당한다. 새로운 수정·재시작 명령이 필요해지면 점검 모듈에 섞지 말고 별도 유지보수 도구로 둔다.

## 검증 범위

이 패키지는 로컬 모의 HTTP 서버·프로세스 종료·결과/coverage 판정으로 검증했다. 기존 문서의 실서버 검증 이력을 이번 새 실행기의 실서버 성공으로 간주하지 않는다. 실제 Docker/systemd/Trivy 통합 실행은 대상 환경에서 해야 한다. 상세 결과는 `VALIDATION.md`, SEC별 연결과 미자동화 항목은 `docs/COVERAGE.md`에 정리했다.
