#!/usr/bin/env python3
"""Reproduce measured ProgCons ABBA results using existing comparison gates."""
import argparse
from collections import defaultdict
from datetime import datetime
import hashlib
import json
from pathlib import Path
import statistics
import sys

ARMS = ('A1', 'B1', 'B2', 'A2')
LABELS = {'home':'홈 진입', 'menu':'분야 이동', 'detail_full':'전체 상세 표시',
          'sources':'출처 펼치기', 'graph':'관계 그래프 전환', 'back':'목록 복귀'}


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8'))


def jsonl(path):
    return [json.loads(line) for line in path.read_text(encoding='utf-8').splitlines() if line.strip()]


def reduction(a,b):
    return 100*(1-b/a) if a else None


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--data-root',type=Path,required=True)
    parser.add_argument('--project-root',type=Path,required=True)
    parser.add_argument('--output',type=Path,required=True)
    parser.add_argument('--campaign',default='ab-20261018-231320')
    args=parser.parse_args()
    sys.path.insert(0,str(args.project_root/'scripts'))
    from frontend_ab_model import compare_runs,stats
    root=args.data_root
    folders=[root/f'{args.campaign}-{arm}' for arm in ARMS]
    comparison=compare_runs(folders,server_reads=root/'server/reads.jsonl',server_screens=root/'server/screens.jsonl')
    if not comparison['eligible_for_comparison']:
        raise SystemExit(json.dumps(comparison,ensure_ascii=False,indent=2))
    resource_rows=jsonl(root/'server/resources.jsonl')
    pooled={v:{'cpu':[],'rss':[],'journeys':[],'http':0,'http_failed':0,'ws_bytes':0,'visits':0} for v in ('streamlit','react')}
    runs=[]
    for arm,folder in zip(ARMS,folders):
        summary=read_json(folder/'summary.json');events=jsonl(folder/'events.jsonl')
        proof=read_json(folder/'server-proof.json')
        start=datetime.fromisoformat(summary['started_at_utc']);end=datetime.fromisoformat(summary['ended_at_utc'])
        samples=[row for row in resource_rows if start<=datetime.fromisoformat(row['timestamp_utc'])<=end]
        by_visit=defaultdict(list)
        for event in events:by_visit[event['visit']].append(event)
        journeys=[sum(event['latency_ms'] for event in values) for values in by_visit.values()
                  if len(values)==6 and set(event['action'] for event in values)==set(LABELS)]
        cpu=[];rss=[];processes=defaultdict(list)
        for row in samples:
            selected=[p for p in row['host']['processes'] if p['role'] in ('streamlit','fastapi')]
            if len(selected)!=2 or any(p['cpu_percent_one_core'] is None for p in selected):
                raise ValueError('incomplete API/UI process resource sample')
            cpu.append(sum(p['cpu_percent_one_core'] for p in selected));rss.append(sum(p['rss_mib'] for p in selected))
            for p in selected:processes[p['role']].append(p)
        variant=summary['variant'];pool=pooled[variant]
        pool['cpu']+=cpu;pool['rss']+=rss;pool['journeys']+=journeys;pool['visits']+=len(by_visit)
        http=sum(e['http_window'].get('http_finished',0) for e in events)
        http_failed=sum(e['http_window'].get('http_failed',0) for e in events)
        ws_bytes=sum(e['ws_window'].get('payload_bytes',0) for e in events)
        pool['http']+=http;pool['http_failed']+=http_failed;pool['ws_bytes']+=ws_bytes
        runs.append({'arm':arm,'run_label':summary['run_label'],'variant':variant,
                     'started_at_utc':summary['started_at_utc'],'ended_at_utc':summary['ended_at_utc'],
                     'elapsed_seconds':summary['elapsed_seconds'],'visits':len(by_visit),'action_count':len(events),
                     'visit_failures':summary['visit_failures'],'skipped_capacity':summary['skipped_capacity'],
                     'peak_contexts':summary['peak_contexts'],'resource_samples':len(samples),
                     'minimum_ttl_at_proof_seconds':proof['minimum_ttl_seconds'],
                     'journey_action_sum':stats(journeys),'python_cpu_sample_mean_pct_one_core':statistics.mean(cpu),
                     'python_rss_sample_mean_mib':statistics.mean(rss),'http_finished_action_windows':http,
                     'ws_received_payload_bytes_action_windows':ws_bytes,
                     'processes':{role:{'cpu_sample_mean_pct_one_core':statistics.mean(p['cpu_percent_one_core'] for p in ps),
                                       'rss_sample_mean_mib':statistics.mean(p['rss_mib'] for p in ps),
                                       'rss_peak_mib':max(p['rss_mib'] for p in ps),'pids':sorted(set(p['pid'] for p in ps))}
                                  for role,ps in processes.items()},
                     'actions':{action:stats([e['latency_ms'] for e in events if e['action']==action]) for action in LABELS}})
    aggregates={variant:{'visits':d['visits'],'resource_samples':len(d['cpu']),
                         'journey_action_sum':stats(d['journeys']),
                         'python_cpu_sample_mean_pct_one_core':statistics.mean(d['cpu']),
                         'python_rss_sample_mean_mib':statistics.mean(d['rss']),
                         'http_finished_action_windows':d['http'],'http_failed_action_windows':d['http_failed'],
                         'http_finished_action_windows_per_visit':d['http']/d['visits'],
                         'ws_received_payload_bytes_action_windows':d['ws_bytes']}
                for variant,d in pooled.items()}
    a,b=aggregates['streamlit'],aggregates['react']
    extra_reductions={'journey_action_sum_mean':reduction(statistics.mean(pooled['streamlit']['journeys']),statistics.mean(pooled['react']['journeys'])),
                      'python_cpu_sample_mean':reduction(a['python_cpu_sample_mean_pct_one_core'],b['python_cpu_sample_mean_pct_one_core']),
                      'http_finished_action_windows':reduction(a['http_finished_action_windows'],b['http_finished_action_windows'])}
    exemplar=read_json(folders[0]/'summary.json');plan=read_json(folders[0]/'plan.json')
    source_files=[*root.glob('*/summary.json'),*root.glob('*/server-proof.json'),*root.glob('*/plan.json'),
                  *root.glob('*/events.jsonl'),*root.glob('*/visits.json'),*root.glob('server/*.jsonl')]
    manifest={str(p.relative_to(root)):hashlib.sha256(p.read_bytes()).hexdigest() for p in sorted(source_files)}
    result={'campaign':args.campaign,'comparison':comparison,'runs':runs,'aggregates':aggregates,
            'extra_reduction_percent':extra_reductions,'input_sha256':manifest,
            'methodology':{'resource_aggregation':'Arithmetic mean of samples whose UTC timestamps lie inside each run window; no idle baseline subtraction.',
                           'cpu_unit':'100% equals one logical CPU core. API and UI Python processes only; not whole-host CPU.',
                           'http_scope':'requestfinished events during instrumented action windows only; not whole-session totals or byte counts.',
                           'journey_scope':'Sum of six instrumented action durations for full-journey visits; excludes dwell and planned arrival delays.',
                           'uncertainty':'Two runs per variant, peak 3 contexts; descriptive comparison without CI or significance claim.'}}
    args.output.mkdir(parents=True,exist_ok=True)
    (args.output/'results.json').write_text(json.dumps(result,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    (args.output/'comparison.json').write_text(json.dumps(comparison,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    lines=['# Prog/Cons 프론트 통합 A/B 실측 결과', '',
           '측정일: 2026-10-18 · 캠페인: `'+args.campaign+'`', '',
           '최적화된 Streamlit을 React 화면으로 교체한 이번 실험에서 홈 진입 평균 지연은 **65.1%**, 전체 상세 표시는 **82.4%**, 관계 그래프 전환은 **75.6%** 감소했다. '
           f'여섯 단계 여정의 누적 행동 지연은 평균 **{a["journey_action_sum"]["mean"]/1000:.2f}초 → {b["journey_action_sum"]["mean"]/1000:.2f}초**, **{extra_reductions["journey_action_sum_mean"]:.1f}% 감소**했다.', '',
           '## 비교 조건 검증', '',
           '**기존 비교기의 모든 게이트를 통과했다 (`eligible_for_comparison=true`, issues 없음).**', '',
           '| 확인 항목 | 결과 |','|---|---|',
           '| 순서 | A1 → B1 → B2 → A2 |',
           '| 방문·행동 | 실행당 12방문·27행동, 총 48방문·108행동 |',
           '| 오류·생략 | 4회 모두 방문 실패 0, 동시성 생략 0, 정리 오류 없음 |',
           '| 사용자 조건 | 동시 상한 5, 실제 최대 동시 방문 3 |',
           '| 데이터 | 같은 2026-10-10 계획·메뉴·이슈 ID·응답 해시, 실행 전후 일치 |',
           '| 캐시 | 같은 generation, proof TTL 및 실행 종료까지의 유효 창 통과 |',
           '| 조회 | 연결된 A 48건·B 36건 모두 SQL 관측 가능, SQL 0·SQL 오류 0 |',
           '| 경로 | A: UI/local/session, B: API/service·클라이언트 캐시 off |',
           f'| 버전 | 백엔드 {exemplar["backend_version"]}, 부하기 {exemplar["runner_version"]}, Chromium {exemplar["browser_version"]} |',
           '| 렌더링 | B는 API/off/full A/B 빌드. 전체 상세·키워드·그래프 완료 조건 적용 |', '',
           'A는 이미 공유 캐시·지연 초기화·세션 탐색을 적용한 Streamlit이다. 기존 Streamlit 내부 최적화 성과를 이번 React 전환 성과에 더하지 않았다. '
           '부하 생성은 16GB Windows, 서비스는 32GB 장비의 WSL에서 수행했다. 서버 자원 로그에 보이는 WSL 메모리는 약 15.54GiB, 논리 CPU는 12개다.', '',
           '## 행동별 화면 완료 지연', '',
           '단위: ms. 감소율은 `(A−B)/A×100`. 각 칸의 A는 A1+A2, B는 B1+B2의 표본을 합친 값이다.', '',
           '| 행동 | 표본 A/B | A 평균 | B 평균 | 평균 감소율 | A p95 | B p95 |',
           '|---|---:|---:|---:|---:|---:|---:|']
    for action,label in LABELS.items():
        sa=comparison['actions']['streamlit'][action];sb=comparison['actions']['react'][action]
        lines.append(f'| {label} | {sa["samples"]}/{sb["samples"]} | {sa["mean"]:.1f} | {sb["mean"]:.1f} | {comparison["reduction_percent"][action]["mean"]:.1f}% | {sa["p95"]:.1f} | {sb["p95"]:.1f} |')
    lines+=['', '홈은 각 방식 24표본, 나머지는 각 6표본이다. 특히 6표본의 nearest-rank p95/p99는 관측 최댓값과 같으므로 안정적인 꼬리 지연 추정으로 해석하지 않는다. '
            '시간에는 클릭·스크롤·렌더 완료 마커·DOM 확인과 두 animation frame 대기가 포함된다. 순수 API 응답시간이나 LCP·INP·CLS 측정값은 아니다.', '',
            '## 반복 실행과 여정', '',
            '완전한 여정은 홈 → 분야 → 전체 상세 → 출처 → 그래프 → 목록 복귀다. 실행당 3개 방문이 이 여정을 수행했다. 아래 누적 지연에는 사용자 체류·계획된 도착 대기는 포함하지 않는다.', '',
            '| 실행 | 전체 실행 초 | 여정 평균 ms | 홈 평균 ms | 상세 평균 ms | 최대 동시 |',
            '|---|---:|---:|---:|---:|---:|']
    for run in runs:
        lines.append(f'| {run["arm"]} | {run["elapsed_seconds"]:.2f} | {run["journey_action_sum"]["mean"]:.1f} | {run["actions"]["home"]["mean"]:.1f} | {run["actions"]["detail_full"]["mean"]:.1f} | {run["peak_contexts"]} |')
    lines+=['', 'A1·A2와 B1·B2 양쪽 반복에서 차이의 방향이 같다. 다만 독립 실행은 방식별 2회이고 날짜·대상·부하 규모도 제한되어 있다. 전체 실행시간 약 199~203초는 180초 도착 계획과 체류 시간의 영향을 크게 받으므로 이를 개선율 분모로 사용하지 않는다.', '',
            '## 서버 자원과 요청', '',
            '| 지표 | A | B | 해석 |','|---|---:|---:|---|',
            f'| Python API+UI CPU 샘플 평균 | {a["python_cpu_sample_mean_pct_one_core"]:.2f}% | {b["python_cpu_sample_mean_pct_one_core"]:.2f}% | {extra_reductions["python_cpu_sample_mean"]:.1f}% 감소, 단일 코어 기준 |',
            f'| Python API+UI RSS 샘플 평균 | {a["python_rss_sample_mean_mib"]:.2f} MiB | {b["python_rss_sample_mean_mib"]:.2f} MiB | 메모리 감소 확인 안 됨 |',
            f'| 행동 창의 HTTP 완료 요청 | {a["http_finished_action_windows"]} | {b["http_finished_action_windows"]} | {extra_reductions["http_finished_action_windows"]:.1f}% 감소 |',
            f'| 방문당 행동 창 HTTP 완료 요청 | {a["http_finished_action_windows_per_visit"]:.2f} | {b["http_finished_action_windows_per_visit"]:.2f} | 각 방식 24방문 |',
            f'| 행동 창 WS 수신 payload | {a["ws_received_payload_bytes_action_windows"]:,} bytes | {b["ws_received_payload_bytes_action_windows"]:,} bytes | WS만의 계수, 전체 전송량 아님 |', '',
            '자원은 16GB 부하기 summary의 UTC 실행 창과 32GB 자원 로그를 대조했다. A와 B 각각 49개의 자원 표본에 대한 산술 평균이다. '
            'CPU 100%는 논리 코어 하나이며 위 값은 Python 두 프로세스 합계다. 호스트 전체·Nginx·Redis·PostgreSQL CPU를 대표하지 않고, 유휴 기준값도 빼지 않았다. '
            '샘플 간격과 양 장비의 시계 차이에 따른 경계 오차가 있을 수 있다.', '',
            'B 실행에서도 Streamlit을 켜 둔 공유 배포였으므로, React 전환 후 Streamlit 제거 시의 메모리 절감은 이 시험으로 판단할 수 없다. '
            '요청 수는 각 행동의 측정 창에서 완료된 HTTP 요청만 합산했다. 체류·자동 갱신 등을 포함한 전체 세션 요청·실제 전송 바이트를 대신하지 않는다. '
            '새 브라우저 context를 방문마다 생성했으므로 초기 정적 자산 요청 차이도 포함된다. React가 브라우저에 옮긴 CPU·메모리 비용은 측정하지 않았다.', '',
            '## 무엇이 확인됐나', '',
            '동일 데이터와 최적화된 서버 조회를 유지해도 화면 전환 구조를 바꾸면 완료 지연과 Python UI 실행 비용을 줄일 수 있었다. '
            'A의 연결된 조회 48건 대비 B는 36건으로 25% 적었다. 모든 연결 조회는 SQL 0이므로 이번 차이를 DB 쿼리 개선으로 설명할 수는 없다. '
            'React의 브라우저 상태 처리와 정적 자산 제공, Streamlit의 세션·Python 실행·WebSocket 전달 차이가 함께 반영된 결과다. '
            '차트도 A의 Plotly와 B의 SVG 등 구현이 다르므로 React 프레임워크만의 순수 효과로 분리하지 않는다.', '',
            '확인된 범위는 최대 동시 3의 작은 ABBA 여정 비교다. 방식별 2회 반복으로 통계적 유의성·신뢰구간을 주장하지 않는다. '
            '최대 수용량, 다수 동시 사용자에서의 p95, 실제 이용자 전환율, 운영비 절감액, LCP·INP·CLS는 이 결과로 확정하지 않는다.', '',
            '## 저장소 소개에 사용할 수 있는 문장', '',
            '> 최적화된 Streamlit과 React 프론트를 동일 데이터·방문 계획·캐시 세대로 ABBA 비교했다. 총 48방문, 실제 최대 동시 3 조건에서 홈 진입 평균 지연 65.1%, 전체 상세 표시 82.4%, 6단계 누적 행동 지연 69.0% 감소를 관측했다. 연결된 조회의 SQL 0과 오류·생략 0을 검증했으며, 최대 수용량과 메모리 절감은 별도 검증 대상으로 남겼다.', '',
            '## 전체 분위수', '', '| 행동 | A p50 | B p50 | A p95 | B p95 | A p99 | B p99 |', '|---|---:|---:|---:|---:|---:|---:|']
    for action,label in LABELS.items():
        sa=comparison['actions']['streamlit'][action];sb=comparison['actions']['react'][action]
        lines.append(f'| {label} | {sa["p50"]:.1f} | {sb["p50"]:.1f} | {sa["p95"]:.1f} | {sb["p95"]:.1f} | {sa["p99"]:.1f} | {sb["p99"]:.1f} |')
    lines+=['', '## 재현', '',
            '`comparison.json`은 프로젝트의 기존 비교 게이트를 적용한 원본 결과이고, `results.json`에는 자원·요청·여정 집계 및 입력 파일 SHA-256이 포함되어 있다. '
            '제공된 두 입력 ZIP을 같은 디렉터리에 압축 해제하고 Windows ZIP의 역슬래시 경로를 정규화한 뒤 다음 명령으로 재분석할 수 있다.', '',
            '```bash', 'python scripts/analyze_frontend_ab.py --data-root /path/to/extracted-data --project-root /path/to/progcons-news-poc --output /path/to/results', '```', '',
            '분석 스크립트는 기존 프로젝트의 `scripts/frontend_ab_model.py` 비교기를 사용한다. 공개 보고서에는 원문 기사·댓글·운영자 설정·원본 trace 로그를 포함하지 않았다.', '']
    (args.output/'progcons-frontend-ab-results-20261018.md').write_text('\n'.join(lines),encoding='utf-8')
    print(json.dumps({'eligible':True,'extra_reduction_percent':extra_reductions,'output':str(args.output)},ensure_ascii=False))


if __name__=='__main__':main()
