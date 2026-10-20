# nGrinder 회복 지연의 발생 구간 진단

## diag1 완료 결과

2026-10-16 10:44 KST 실행의 Agent 원본과 서버/Nginx 로그 대조를 완료했다. 312건 모두 200, 오류·생략·미기록 0이며 URI 순서·상태·응답 크기가 생성기와 Nginx에서 모두 일치했다. 전체 p95는 생성기 68.57ms / Nginx 20ms / upstream 20ms, 회복 최대 생성기 지연은 68.57ms였다. 이전 508~615ms 지연은 양쪽에서 미재현이며 해결로 단정하지 않는다. [실측 결과 9절](PERFORMANCE_RESULTS_20261016.md)에 예열 278ms·서버 자원·Redis 메모리 변화·시간 대응 한계를 기록했다. 아래 명령은 완료한 진단의 재사용 가능한 절차다. 동일 시험을 지금 다시 돌릴 필요는 없으며 진단 include 제거 여부만 확인한다.

## 목적과 확인된 실행 환경

0.16.54의 홈 공통 스냅샷 효과는 Locust OFF/ON과 nGrinder ON에서 재현됐다. 남은 관측은 nGrinder 회복 구간의 정상 응답 3건이 508~615ms 걸린 현상이다. 이 문서는 해결책을 미리 적용하지 않고 다음 요청부터 지연 발생 구간을 나누어 기록한다. 지난 3건의 상세 시간을 소급 복원하지 않는다.

사용자 출력에서 80번 포트를 받는 컨테이너는 progcons-news-poc-nginx-1 / nginx:1.27-alpine이며 활성 nginx.conf는 conf.d/*.conf를 http 수준에 include한다. 기본 main access_log 외 server/location 별 로그 선언은 없었다. default.conf는 /api/를 host.docker.internal:8000/으로, UI를 :8501로 프록시한다. 아래 include를 별도 추가하면 기존 기본 로그와 함께 API 요청 진단 로그를 기록한다. 실제 설정이 달라졌다면 상속 관계를 먼저 확인한다.

앱 코드·프록시 버퍼/timeout/keepalive·Redis 용량·부하기/계획은 바꾸지 않는다. 전용 include는 수동으로 컨테이너에 복사하며 compose 설정은 수정하지 않는다. 컨테이너 재생성 시 추가 설정/로그가 사라질 수 있어 시험 전 설치하고 종료 후 호스트로 로그를 복사한다. 아래 명령은 아직 사용자 서버에서 실행된 결과가 아니다. 이 작업 환경에는 Nginx 실행 파일/Docker가 없어 실제 설정 검사는 사용자 서버의 nginx -t로 수행한다.

## 32GB WSL: 진단 로그 추가와 smoke 확인

프로젝트 venv에서 실행한다. 새 압축본을 프로젝트에 덮어쓸 필요 없이 아래 설정 파일만 만든다. 기존 프로젝트/컨테이너에 같은 이름의 진단 파일이 있다면 그 내용부터 확인해 보존한다.

```bash
cd /home/ckstn/progcons-news-poc
mkdir -p deploy/nginx logs/performance
cat > deploy/nginx/performance-timing.conf <<'NGINX'
# Optional HTTP-context diagnostic include. Copy manually; compose does not mount it.
# Keep the existing main access log. Do not replace default.conf or nginx.conf.
map $uri $progcons_perf_api {
    default 0;
    ~^/api/ 1;
}

log_format progcons_perf escape=json
    '{"schema":"progcons-nginx-timing-v1",'
    '"timestamp":"$time_iso8601","end_epoch":"$msec",'
    '"request_id":"$request_id","connection":"$connection",'
    '"connection_requests":"$connection_requests",'
    '"method":"$request_method","uri":"$request_uri",'
    '"status":"$status","body_bytes_sent":"$body_bytes_sent",'
    '"request_time":"$request_time",'
    '"upstream_connect_time":"$upstream_connect_time",'
    '"upstream_header_time":"$upstream_header_time",'
    '"upstream_response_time":"$upstream_response_time",'
    '"upstream_status":"$upstream_status","upstream_addr":"$upstream_addr",'
    '"user_agent":"$http_user_agent"}';

access_log /var/log/nginx/progcons-performance.jsonl progcons_perf if=$progcons_perf_api;
NGINX
docker compose cp deploy/nginx/performance-timing.conf nginx:/etc/nginx/conf.d/zz-progcons-performance.conf
docker compose exec -T nginx nginx -t
```

syntax is ok / test is successful가 확인된 경우에만 아래 reload를 실행한다. 실패하면 reload/시험을 진행하지 말고 추가한 include를 제거해 이전 디스크 설정으로 복구한다. 기존 main/default 설정은 수정하지 않았다.

```bash
docker compose exec -T nginx nginx -s reload
curl --max-time 5 -fsS -w '\n' http://127.0.0.1/api/ready
docker compose exec -T nginx tail -n 1 /var/log/nginx/progcons-performance.jsonl
```

ready 0.16.54와 uri=/api/ready, status=200, request_time 및 upstream_response_time이 담긴 JSON 한 줄이 나오는지 확인한다. 한 줄이 없거나 에러면 시험 전에 해당 출력을 확인한다. reload 직후 이전 worker에서 처리된 smoke 한 건은 새 로그에 없을 수 있어 ready/tail 확인을 한 번 더 해볼 수 있다. 시간 값의 단위는 초다. '-'나 쉼표로 구분한 복수 upstream 값도 유효하도록 숫자 필드도 문자열로 기록한다. 명시적인 buffer 없이 기록해 복사 시점의 버퍼 대기를 줄인다. 쿼리 경로·응답 크기·User-Agent를 기록하며 본문·인증 헤더는 기록하지 않는다.

## 양쪽: 같은 계획으로 diag1 한 번

32GB에서 현재 공유 모드 true를 확인한 뒤 새 캐시 세대를 시작한다. API/UI가 이미 ON으로 실행 중인 상태를 유지하고 이 단계에서 재시작하지 않는다.

```bash
python -c "import progcons; from progcons.config import Settings; print(progcons.__version__, Settings().home_shared_snapshot_enabled)"
python -m progcons.cli warm-feed-cache
python scripts/monitor_resources.py --view all --interval 5 --output logs/performance/ngrinder-pressure-diag1-server.jsonl
```

0.16.54 / True와 warm status=warmed / warmed=1을 확인한다. 서버 기록 3분 뒤 16GB에서 기존 ngrinder-pressure-snapshot1을 복제해 ngrinder-pressure-diag1로 시작한다. Agent 1 / Process 1 / Thread 5 / Duration 180초 / ramp·sleep 0 / Connection Reset 해제 / Target 192.168.0.78을 유지한다. 성공했던 script와 cache-pressure workload.json을 그대로 사용하고 새로 업로드하지 않는다. plan_id는 469bbccaf3b02be2ea85ad571b67434e4462b881c59aa531fb274fa44f4b1818이다. 다른 부하기·브라우저 조작·게시/수집은 동시에 실행하지 않는다.

Controller 시험 종료 뒤 32GB 기록을 3분 더 유지하고 Ctrl+C로 종료한 후 아래 로그 복사를 수행한다. API ready smoke 등도 파일에 남기므로 기존 로그를 비우지 않는다.

```bash
docker compose cp nginx:/var/log/nginx/progcons-performance.jsonl logs/performance/ngrinder-pressure-diag1-nginx.jsonl
```

보낼 파일은 16GB의 새 시험 Agent/process Logs ZIP, 32GB logs/performance/ngrinder-pressure-diag1-server.jsonl 및 logs/performance/ngrinder-pressure-diag1-nginx.jsonl이다. ready/공유 설정/warm 출력도 남긴다. preflight 1건은 생성기 표본에서 제외돼도 Nginx 로그에는 남는다. 전용 Nginx request_id는 생성기 요청 ID와 같은 값이 아니며 자동으로 연계됐다고 가정하지 않는다. 원래 URI·건수·순서·시각을 함께 대조하고 회복 구간 동시 요청/혼입이 있으면 정확한 개별 매칭은 보류한다. 서로 다른 PC의 절대 시각만으로 요청을 일대일 매칭하지 않는다.

이 시험은 진단 로그가 추가된 별도 실행이다. 로그 I/O 변화가 있으므로 지연 개선율을 다시 확정하는 OFF/ON 시험으로 취급하지 않는다. 기존과 같은 지연이 나타나지 않으면 미재현으로 기록하고 해결됐다고 단정하지 않는다.

## 시험 후: 진단 include 제거

호스트 로그 복사가 끝난 뒤 실행한다. 로그 파일 자체는 지우지 않는다. nginx -t 성공 뒤에만 reload한다.

```bash
docker compose exec -T nginx rm /etc/nginx/conf.d/zz-progcons-performance.conf
docker compose exec -T nginx nginx -t
```

```bash
docker compose exec -T nginx nginx -s reload
curl --max-time 5 -fsS -w '\n' http://127.0.0.1/api/ready
```

## 해석

| 관측 | 다음에 좁혀 볼 구간 |
| --- | --- |
| 생성기만 약 500ms, Nginx request/upstream 시간은 짧음 | Nginx 측정 범위 밖의 연결/전달과 클라이언트 처리·JVM을 추가 구분 |
| Nginx request_time이 길고 upstream_response_time은 짧음 | Nginx 및 downstream 응답 전달 경로를 확인 |
| upstream_response_time도 길어짐 | Nginx→API 연결·헤더 대기·본문 수신을 connect/header 시간과 함께 확인 |

request_time은 Nginx가 클라이언트 첫 바이트를 읽기 시작해 마지막 바이트를 보낸 뒤 로그를 쓰기까지다. upstream_response_time은 업스트림 응답을 받는 데 걸린 시간이며 순수 Python/SQL 시간은 아니다. 단계가 겹치거나 복수 upstream 시도가 있을 수 있어 단순 뺄셈으로 정확한 네트워크 시간을 확정하지 않는다. 생성기 시간에는 클라이언트의 응답 수신/처리도 포함된다. 이 계측만으로 Wi-Fi·WSL·GC 중 하나를 원인으로 지목하지 않는다.

공식 정의: [Nginx 로그 모듈](https://nginx.org/en/docs/http/ngx_http_log_module.html), [upstream 시간 변수](https://nginx.org/en/docs/http/ngx_http_upstream_module.html#variables).
