# 검증 기록

기준일: 2026-10-21 KST. 이 파일은 **새 보안 점검 패키지의 구현 검증 기록**이다. 실제 운영 서버의 점검 완료 보고서가 아니다.

## 완료한 검증

- `python3 -m unittest discover -s tests -v`: 11개 테스트 통과.
- Python 전체 소스 문법 검사 통과.
- `run.sh`와 shell wrapper 3개의 `bash -n` 검사 통과.
- `--profile web` 기본 계획 출력 확인. --run 없는 호출은 대상 점검을 하지 않는다.
- 별도 프로세스로 공통 실행기의 web 프로필을 실행: 로컬 모의 HTTP 서버에 실제 27회 요청, HTTP 모듈 2개 PASS, 종료코드 0.
- 모의 HTTP 예제 결과를 `examples/mock-evidence/`에 포함.

11개 테스트가 확인한 항목:

1. 공개 관리자 경로 거부와 redirect 미추적.
2. 실행 전 origin 자격증명/쿼리/비HTTP scheme 거부.
3. 선행 모듈 정렬과 의존성 cycle 거부.
4. 올바른 공개 읽기 응답 통과, 잘못된 health 본문 실패.
5. 무효 입력 POST/PUT에 writes-disabled 503 정책 확인.
6. 선행 점검 실패 시 종속 SKIP, 독립 모듈 계속 실행.
7. 빈 스캐너 결과/패키지 coverage를 ERROR로 처리.
8. HIGH 취약점 FAIL, package coverage 누락 WARN, 실제 인벤토리 일치 PASS.
9. PASS/FAIL/ERROR/WARN/SKIP의 종료코드 구분.
10. timeout 시 worker 프로세스 그룹 종료.
11. 별도 worker로 모의 터널 인증 경계를 실행하고 보고서 권한·증거 해시 검증.

## 아직 실행하지 않은 통합 검증

- 사용자 호스트의 Docker·systemd·nsenter·방화벽 실제 조회.
- 실제 앱 venv의 SBOM 및 기존 보안 회귀.
- 실제 Trivy/취약점 DB·실행 이미지 archive 통합 스캔.
- 다른 PC → 실제 배포 IP/도메인의 TCP/HTTPS 경계.
- 실제 SSH 터널·관리자 비밀번호 로그인.
- Windows 재부팅 복구·AppArmor·클라우드 SG/NSG 전체 정책.

기존 문서의 현장 성공 이력은 기준값을 정하는 근거이며, 이 새 실행기가 해당 호스트에서 실행됐다는 증거가 아니다.
