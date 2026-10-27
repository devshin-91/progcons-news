# 다음 작업자를 위한 기준 문맥

2026-10-24 KST / Prog/Cons News Oracle 운영. Prog는 Progressive, Cons는 Conservative다.

1. 현재 경로는 `/home/ubuntu/progcons-news-cloud`. 사용자 환경은 유료 OCI E5.Flex AMD 1 OCPU·8GB이며 무료 ARM 구성으로 가정하지 않는다.
2. 전체 소스는 bootstrap + v16~v23 + v24/v25 + v26 + v27을 합친 것이다. v26 CLI의 함수 단위 변경은 v25 CLI에 적용해 인프라 조회 기능을 보존했다. `app` 버전 0.16.65, cloud 패치 v27, 도구 v28을 서로 혼동하지 않는다.
3. v1~v15 개별 ZIP은 확보하지 못했다. 남아 있는 코드는 누적 v16·후속본과 기존 개발 이력에서 확인했다. 접근하지 못한 원문·개별 버전의 복원 완료를 주장하지 않는다. 원본 21개와 파일별 출처가 history에 있다.
4. 0.16.67 무료 우선 압축본은 참고 원본이다. 최신 cloud 코드 위에 덮어쓰지 않는다. 이전 patch installer는 원본 ZIP의 manifest와 함께 사용한다.
5. 기존 v26/v27 서버에는 `install.py --mode tools`로 ops만 추가한다. 전체 새 설치는 빈 target의 `--mode fresh`. 현재 서버에서 신규 DB 설치 profile을 재실행하지 않는다.
6. 실제 API는 UID/GID 60000 서비스 계정·Unix socket, React는 Nginx 정적 파일이다. 공개 관리자 경로는 403, SSH 터널은 `127.0.0.1:18080:/run/progcons-api/api.sock`. 옛 TCP 8000 host 방화벽 전제를 그대로 옮기지 않는다.
7. `.env.worker`·`.env.compose`는 0600. API `.env`는 읽기 계정과 최소 공개 읽기 설정만 가진다. 관리자 암호는 별도 파일이다. 기존 비밀 설정·키·스케줄·권리 프로필은 도구 설치가 변경하지 않는다.
8. 과거 10월 24일 03:23:39 KST 자료: v26 설치 성공, #8은 분석 16건 중 14건 대기, #9는 수집 중 중단·분석 작업 0건. 최신 18:26:27 KST 자료가 이를 갱신했다. #9는 분석 17/17, #10은 15/15, #11은 20/20이 대기한다. 합계 52건 미완료다. 최신 상태의 #9에 옛 수집 재개 명령을 반복하지 않는다. v27 UI 적용 여부는 backend 지문만으로 확정하지 않는다.
9. #8의 원격 Batch 제출·유료 백업 기록은 0이었다. 최신 #9~#11도 원격 Batch 목록은 0개다. #9 유료 completed 66개, #10 completed 73·failed 27개, #11 0개가 포착됐다. 유료 상한·dispatch 마감·하위 요청 수·pump 상태의 추가 분석이 필요하며, 이 도구 통합이 분석 정체를 해결했다고 주장하지 않는다. 유료 상한·마감을 자동으로 늘리거나 장부를 지우지 않는다.
10. start와 전체 완료, Manager completed와 분석 완료, queued 접수와 실제 resumed를 구분한다. 명령에 #8/#9를 하드코딩하지 않는다. 현재 회차·마감·실제 소유자·분석 작업 유무를 확인한다.
11. 수집 재개는 현재 회차·분석 입력 없음·원래 마감 유지. 분석 추가 허용은 별도 명시적 resume-analysis. 완료 결과·실패 증거·원격 Batch·과금 시도·unknown 상태를 SQL로 지우지 않는다.
12. 기본 정규 시작 03/09/15/21, 공개 목표 06/12/18/00. 180분 목표 + 150분 grace, 다음 회차 전 30분 여유. 3시간 완료 보장은 없다. 기존 서버의 실제 설정이 우선한다.
13. v26 무료 누적 예산 30초·최대 2회, 댓글 기본 4개 단위, 직접 유료 OpenAI 경로와 일일 상한 기본 100회. 직접 호출은 Batch 할인과 다르다. 이미 전송된/결과 불명확한 요청을 중복 과금하지 않는다.
14. 백업은 PG dump와 SQLite online backup을 함께 보관한다. 복원은 빈 DB·없는 SQLite 목적지에만 허용한다. 최신 스키마 호환성 및 원격 결과를 확인하고 운영을 재개한다.
15. 상세한 실행 기준은 RUNBOOK_KO.md, 최종 파일 검증은 BUNDLE_MANIFEST.json, 변경 출처는 SOURCE_REGISTRY.json이다. history 안의 낡은 명령보다 현재 운영서를 우선한다.
16. 플랫폼 개정판은 ops/ops.py 공통 실행기, run.sh·run.ps1 얇은 진입점을 사용한다. server는 Ubuntu, remote·tunnel은 Windows/Ubuntu 운영 PC, local은 네이티브 API·Streamlit, wsl은 Windows에서 명시한 Ubuntu 배포판이다. Windows에 systemd·APT를 흉내 내지 않는다. 기존 Ubuntu bare profile은 server alias로 유지한다.
17. client.json의 개인키 경로는 명령을 실행하는 PC 기준이다. SSH는 로컬 TCP 127.0.0.1을 원격 Linux Unix socket으로 전달하고 키 내용은 복사·내보내지 않는다. Windows ACL과 Ubuntu chmod를 분리한다. Windows 실제 실행은 현재 환경에서 검증하지 않았고 수동 portability CI를 포함했다. 플랫폼 문서는 ops/MULTIPLATFORM_KO.md다.

후속 수정 전에 `ops/run.sh handoff --apply`로 실제 소스와 안전한 설정을 내보내고, 필요한 회차의 evidence도 읽는다. 사용자는 설명만이 아니라 실행 가능한 파일과 통합 압축본을 요구했다. 긴 heredoc·python -c 명령을 새로 쌓는 대신 기존 모듈을 재사용해 단계로 연결한다.
