# 기준별 모듈 연결과 남은 범위

기준 운영서: BASELINE_20261020.md, v2. 과거 현장 성공값을 이번 실행 결과로 재사용하지 않는다.

| 기존 기준 | 실행 모듈 | 관찰/완료 기준 | 이 패키지에서 하지 않는 작업 |
|---|---|---|---|
| SEC-01 쓰기 API 인증 | http-write-denied, security-regression | 무인증 요청 401 Bearer 또는 명시적인 writes-disabled 503, 경로 간 모드 일치 | 유효 토큰·실제 쓰기·유료 LLM 실행 |
| SEC-02 API 계정/systemd | host-api, secret-permissions | 실제 UID/GID/groups·NoNewPrivs·capability·소스 ro·서비스 격리·환경파일 권한 | 계정 생성, ACL/chmod 수정, 서비스 설치/재시작 |
| SEC-03 호스트 API 제한 | firewall, external-ports | 기존 --check 목표 일치 + 별도 PC에서 지정 포트 관찰 | 방화벽 설치/flush, 클라우드 NSG/SG 자동 조회/변경 |
| SEC-04 이미지·패키지 | containers, vulnerability-scan | 실행 ImageID/플랫폼 기준 스캔·package coverage·CVE gate | 이미지 업데이트/빌드/재배포·DB/Redis 백업/복원 |
| SEC-05 관리자 노출 | http-read, admin-tunnel | 공개 관리자 12경로 403, 터널 /admin 무인증 401 Basic | 비밀번호 생성·교체, 정상 로그인/오인증/관리 기능 실행 |
| SEC-06 공개 읽기 | http-read, security-regression | health/ready, 게시 home/page 성공, 미게시 403·원본 정책 404 | 미게시 데이터 추출, 데이터/스키마 변경 |
| SEC-07 수집 SSRF | security-regression | 기존 SSRF 회귀가 실제 1개 이상 실행되고 모두 통과 | 실 NAVER/Kakao 수집·실 메타데이터 접근·브라우저 수집 |
| SEC-08 Python 의존성 | python-inventory, vulnerability-scan | 앱 venv pip check, SBOM와 스캐너 이름/버전 coverage 비교 | pip upgrade/install, lock 변경 |
| SEC-09 Ubuntu | os-state | APT 시뮬레이션·메타데이터 시각·실패 유닛·reboot 상태 | apt update/upgrade, 서비스 재시작, reboot |
| SEC-10 컨테이너 격리 | containers | 실제 Uid/Gid·CapEff/Bnd/Amb·NoNewPrivs·Seccomp | 격리 trial 실행·운영 전환·재생성 |

## 기존의 미완료 항목 유지

- Windows 포트 전달 자동 복구: 이 패키지에서 Windows 설정/자동복구 작업을 설치하지 않는다. 기존 운영서의 수동 복구 절차를 별도 유지한다.
- PostgreSQL 잔여 CVE: 새 스캔의 gate 결과로 나타난다. 기존 313개라는 숫자는 역사적 관찰이며 승인 예외가 아니다.
- TLS: HTTPS 요청 시 기본 인증서·hostname 검증만 수행한다. 프로토콜/암호군 전체 점검이나 인증서 만료 임박 경보는 미구현이다.
- IPv6: 외부 지정 hostname이 반환하는 IPv6 연결은 관찰한다. 호스트 IPv6 방화벽 정책 전체 검사 및 AAAA가 없는 IPv6 우회 경로 검증은 미구현이다.
- AppArmor·클라우드 보안 그룹·OCI security list·SSH 키 정책·전체 비밀정보 탐지·백업 복원 검증은 별도 모듈 후보다.
- ARTEX 자유 탐색과 LLM 공급자 연결/쿼터 검증은 포함하지 않는다. 이 모듈은 기존의 결정적 보안 점검 명령을 자동화한 것이다.

## 출처와 코드 변경

- vendor/sec1_verify_http.py: 기존 SEC-01 ZIP의 검증기. 원래 상태·본문·인증 경계 판정 유지, 요청 간격을 환경설정으로 전달.
- vendor/sec5_verify_http.py: 기존 SEC-05 ZIP의 검증기. HTTPSConnection 지원과 간격 설정 추가.
- vendor/sec6_verify_http.py: 기존 SEC-06 ZIP의 검증기. HTTPSConnection 지원과 간격 설정 추가.
- vendor/export_python_sbom.py: 기존 운영 묶음의 인벤토리 도구 그대로 사용.
- host_api/containers/firewall: 기존 audit_runtime.py의 실제 런타임 판정 기준을 개별 모듈로 분리하고 대상 이름·UID/GID를 설정으로 이동.
- 그 외 실행기·취약점/coverage 집계·OS/환경파일 조회·터널 확인은 이번 패키지에서 추가한 코드다.
