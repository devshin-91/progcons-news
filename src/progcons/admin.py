"""Read-only operations dashboard protected by the password in .env."""
from __future__ import annotations

import base64
import secrets

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials

PAGE = r"""<!doctype html><html lang="ko"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ProgCons Manager</title><style>
body{font:15px system-ui,sans-serif;background:#f1f5f9;color:#0f172a;margin:0}
main{max-width:1440px;margin:auto;padding:28px 24px}h1{margin:0 0 12px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:12px}
article,section{background:white;border:1px solid #cbd5e1;border-radius:10px;padding:16px;margin:12px 0}
.status{font-weight:700;color:#2563eb}pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px;max-height:480px;overflow:auto}
summary{cursor:pointer;overflow-wrap:anywhere}small{color:#475569}.error{color:#b91c1c}
table{border-collapse:collapse;width:100%;font-size:13px}td,th{text-align:left;padding:10px 8px;border-bottom:1px solid #e2e8f0;vertical-align:top}th{color:#475569;white-space:nowrap}
.table-wrap{overflow:auto}.pill{display:inline-block;background:#e2e8f0;border-radius:6px;padding:3px 8px;margin:2px;font-size:12px}.pill.good{background:#dcfce7;color:#166534}.pill.wait{background:#fef3c7;color:#92400e}.pill.bad{background:#fee2e2;color:#991b1b}
.metrics{display:flex;flex-wrap:wrap;gap:8px;margin:12px 0}.flow{display:grid;grid-template-columns:repeat(5,minmax(0,1fr));gap:3px;margin:14px 0}.flow-step{border-top:4px solid #cbd5e1;background:#f8fafc;padding:8px 3px;text-align:center;font-size:12px}.flow-step.active{border-color:#d97706;background:#fffbeb}.flow-step.done{border-color:#16a34a;background:#f0fdf4}.flow-step.bad{border-color:#dc2626;background:#fef2f2}.flow-step small{display:block;font-size:11px;margin-top:4px}
.agent-card{margin:0;min-width:0}.agent-card h3{margin:0 0 8px}.agent-card p{margin:8px 0}.job{padding:9px 0;border-top:1px solid #e2e8f0}.job-label{font-size:13px;line-height:1.5;overflow-wrap:anywhere}.publication{background:#f0fdf4;border-left:4px solid #15803d;padding:12px;margin:14px 0}.publication.pending{background:#fffbeb;border-color:#d97706}.muted{color:#64748b;font-size:12px}details{margin:8px 0}progress{width:80px;margin-right:6px}h2{font-size:20px}article pre{max-height:200px}
@media(max-width:600px){main{padding:18px 10px}.grid{grid-template-columns:1fr}.flow-step{font-size:11px}section{padding:12px}}
.publication.history{background:#f8fafc;border-color:#94a3b8}
</style><main><h1>운영 대시보드</h1><small>전체 상태 15초 · 실행 기록 5초마다 갱신 · 한국시간</small>
<p><button id="refresh" type="button">지금 갱신</button> <label><input id="auto" type="checkbox" checked>15초 자동 갱신</label> <small id="updated"></small></p>
<p id="error" class="error"></p><section id="schedule-status"></section><div id="publication-status"></div><div id="cycles"></div><section id="batch-status"></section></main><script>
const labels={waiting:'대기 중',running:'작업 중',completed:'완료',completed_with_errors:'완료 · 특이사항',
archived:'운영 종료',failed:'실패',timeout:'시간초과',interrupted:'중단',deferred:'다음 회차 대기',ready:'게시 완료',excluded:'기준 제외',queued:'분석 대기',waiting_batch:'분석 결과 대기',submitted:'Batch 처리 중',in_progress:'Batch 처리 중',validating:'접수 확인',no_release:'게시 대상 없음',empty:'대상 없음',free_running:'무료 모델 호출 중',free_retry:'무료 모델 재시도'};
Object.assign(labels,{backup_unknown:'결과 확인 필요',backup_queued:'유료 호출 대기',analysis_pending:'분석 미완료',paid_direct_wait:'유료 직접 호출 대기',paid_direct_running:'유료 직접 호출 중',remote_batch_wait:'원격 Batch 대기',outcome_unknown:'결과 확인 필요',checkpoint_resume:'대표 요청 완료 · 재개 대기',analysis_running:'분석 처리 중',analysis_wait:'분석 재개 대기',paid_daily_limit:'유료 한도 대기',response_missing:'추가 분석 대기'});
const phases={resuming_collection:'중단 수집 복구',planning:'이슈 탐색',search:'이슈 탐색',collection:'기사 수집',comments:'댓글 수집',
discovery:'이슈 탐지',waiting_for_family_registration:'분야 간 중복 확인 대기',waiting_for_turn:'실행 순서 대기',stage_done:'분야 실행 단계 완료',analysis:'분석·게시',
collection_and_discovery:'분야별 수집·탐지',listening:'분야 보고 수신',category_briefing:'Manager 분야 브리핑 편집',main_editing:'Manager 주요 이슈 편집',done:'완료',stopped:'종료',failed:'실패'};
function el(tag,text,cls){const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n}
const stageGroups=[['기사',['ArticleAnalysisOutput']],['이슈 종합',['TopicAnalysisOutput']],['근거 검증',['VerificationOutput']],['관점 분석',['ArticleFramingOutput','TopicFramingOutput']],['댓글 분석',['CommentBatchAnalysisOutput']]];
function badge(status,count){return el('span',(labels[status]||status)+(count===undefined?'':' '+count),'pill '+(status==='ready'||status==='completed'?'good':status==='failed'||status==='backup_unknown'||status==='outcome_unknown'?'bad':'wait'))}
function countsLine(counts){const host=el('div',undefined,'metrics');for(const [status,count] of Object.entries(counts||{}))host.append(badge(status,count));return host}
function stageFlow(jobs){const flow=el('div',undefined,'flow');for(const [label,names] of stageGroups){let ok=0,wait=0,bad=0;for(const j of jobs)for(const name of names){const s=(j.llm_stages||{})[name]||{};ok+=s.completed||0;bad+=s.failed||0;wait+=Object.entries(s).reduce((n,[k,v])=>n+(k!=='completed'&&k!=='failed'?v:0),0)}const step=el('div',label,'flow-step '+(bad&&jobs.some(j=>j.status==='failed')?'bad':wait?'active':ok?'done':''));step.append(el('small',ok||wait||bad?`완료 ${ok} · 대기 ${wait}`:'기록 없음'));if(bad)step.append(el('small',`실패 기록 ${bad}`));flow.append(step)}return flow}
function stageName(name){for(const [label,names] of stageGroups)if(names.includes(name))return label;return name||'단계 확인 중'}
let reportNodes=new Map(),statusNodes=new Map();let refreshing=false,checking=false,hasRunning=false;
function details(title,data,key,nodes=reportNodes){
 const d=nodes.get(key)||el('details');d.dataset.key=key;
 if(!d.firstChild)d.append(el('summary',title),el('pre'));d.firstChild.textContent=title;
 const pre=d.querySelector('pre'),text=JSON.stringify(data,null,2),top=pre.scrollTop,left=pre.scrollLeft;
 if(pre.textContent!==text)pre.textContent=text;pre.scrollTop=top;pre.scrollLeft=left;return d
}
function stamp(x){if(!x)return '—';return new Intl.DateTimeFormat('ko-KR',{timeZone:'Asia/Seoul',dateStyle:'short',timeStyle:'medium'}).format(new Date(typeof x==='number'?x*1000:x))}
function duration(seconds){if(seconds==null||!Number.isFinite(Number(seconds)))return '—';let n=Math.max(0,Math.floor(Number(seconds)));const days=Math.floor(n/86400);n%=86400;const hours=Math.floor(n/3600);n%=3600;const minutes=Math.floor(n/60);return [days?days+'일':'',hours?hours+'시간':'',minutes?minutes+'분':'',!days&&!hours&&!minutes?n+'초':''].filter(Boolean).join(' ')}
function scheduleStatus(data){const host=document.getElementById('schedule-status');if(!host)return;host.replaceChildren(el('h2','자동 실행 감시'));const schedule=data.schedule||{},service=schedule.service||{},recovery=data.recovery_only_mode||{};
 host.append(el('p','스케줄 서비스: '+(service.state||'미확인')+' · PID '+(service.pid||'—')+' · 부팅 시 자동 시작 '+(service.enabled===true?'설정됨':service.enabled===false?'설정 안 됨':'미확인')));
 if(recovery.enabled&&service.state==='inactive')host.append(el('p','정규 스케줄 중지 · 선택 회차만 복구하는 모드입니다.','muted'));else if(service.state&&service.state!=='active')host.append(el('p','자동 실행 서비스가 활성 상태인지 확인해야 합니다.','error'));
 if(schedule.stale)host.append(el('p','스케줄 상태 저장이 오래됐습니다. 현재 작동 여부를 단정할 수 없습니다.','error'));
 host.append(el('p','다음 설정상 시작 '+stamp(schedule.next_cycle_at)+' → 주요 이슈 공개 '+stamp(schedule.next_publication_at)));
 if(recovery.enabled)host.append(el('p','선택 회차 복구 모드 · #'+(recovery.cycle_ids||[]).join(', #')+' · 정규 새 회차 자동 재개 안 함'));
 const jobs=(data.cycles||[]).flatMap(c=>(c.agents||[]).flatMap(a=>a.pipeline?.jobs||[])),pending=jobs.filter(j=>!['ready','excluded','failed'].includes(j.status));
 host.append(el('p','현재 미완료 '+pending.length+'건 · 실패 작업 '+jobs.filter(j=>j.status==='failed').length+'건 (최근 실행 기록에 연결된 작업 기준)'));
 boundedStatus(data.llm||{},host);host.append(el('p','분석·게시 DB 조회 '+stamp(data.database_observed_at)+' · 호출 상태 마지막 저장 '+stamp(data.llm?.observed_at),'muted'));
 host.append(el('small','설정 시각과 서비스 상태를 감시합니다. 실제 시작되면 새 실행 기록이 생깁니다. 공개 여부와 전체 분석 완료는 별도로 확인합니다.'))}
function progressLine(job){const p=job.analysis_progress||{},point=p.comment_checkpoint;const host=el('div');if(p.wait_kind)host.append(badge(p.wait_kind));else if(job.hold_reason==='cached_response_missing')host.append(badge('response_missing'));if(point){host.append(el('div',`댓글 완료 ${point.completed_comments}/${point.total_comments} · 남음 ${point.remaining_comments}`),el('small','최근 저장 체크포인트 '+stamp(point.observed_at)+' · 토픽 이력 기준'));}if(p.request_updated_at)host.append(el('div','대표 요청 상태 변경 '+stamp(p.request_updated_at),'muted'));return host}
function boundedStatus(llm,host){const f=llm.fresh_canary;if(f){const box=el('div',undefined,'publication pending'),phases={preparing:'과거 복구 종료 준비',waiting:'새 회차 시작 대기',running:'새 회차 1회 검증 중',finished:'새 회차 검증 종료',interrupted:'새 회차 검증 중단',promoted:'정규 스케줄 전환됨',blocked:'새 회차 상태 확인 필요'};box.append(el('strong',phases[f.phase]||f.phase),el('div','회차 #'+(f.cycle_id??'시작 전')+' · 유료 예약 '+(f.paid_reserved??0)+'회 · 한도 '+(f.maximum_paid_attempts===null?'제한 없음':(f.maximum_paid_attempts??'확인 필요')+'회')),el('div','예정 시작 '+stamp(f.start_at)+' · 처리 상한 '+stamp(f.deadline)),el('small',f.phase==='promoted'?'과거 회차는 추가 호출 대상에서 제외됩니다.':'다음 회차 자동 시작 없음 · 정규 전환은 검증 후 실행합니다.'));if(f.stop_reason)box.append(el('div','종료 사유 '+f.stop_reason));host.append(box);return}const b=llm.bounded_recovery;if(!b||b.state==='not_started')return;const box=el('div',undefined,'publication pending'),states={call_limit:'수동 복구 한도 소진',expired:'수동 복구 허용 만료',eligible:'수동 복구 허용 내 · 실행 여부 별도 확인',unavailable:'수동 복구 허용 조회 불가'};box.append(el('strong',states[b.state]||'수동 복구 상태 확인'));if(b.maximum_calls!=null)box.append(el('div',`유료 호출 예약 ${b.reserved_calls}/${b.maximum_calls}회 · 남음 ${b.remaining_calls}회`));if(b.expires_at_local)box.append(el('div','허용 종료 '+stamp(b.expires_at_local)+(b.expired?' · 만료됨':'')));box.append(el('small','완료 결과와 게시물은 보존됩니다. 한도 소진·허용 만료 뒤에는 이 허용으로 새 분석을 시작하지 않습니다. 추가 분석 대기는 실패나 데이터 삭제를 뜻하지 않습니다.'));if(llm.stale)box.append(el('div','마지막 worker 저장 기준 · 현재 실행 여부는 별도 확인','muted'));host.append(box)}
function paidStatus(llm,host){host.append(el('h3','현재 분석 작업'),countsLine(llm.selected_job_states));if(llm.stale)host.append(el('p','호출·댓글 상태는 마지막 worker 저장 기준입니다. 작업 종료 후에는 저장 시각이 갱신되지 않으며 현재 실행 여부를 보장하지 않습니다.','muted'));
const wrap=el('div',undefined,'table-wrap'),table=el('table'),head=el('tr');for(const title of ['회차 · 토픽','공급자 · 모델','호출 상태','시작','종료'])head.append(el('th',title));table.append(head);for(const a of llm.paid_attempts||[]){const c=a.context||{},row=el('tr');row.append(el('td','#'+(c.cycle_id??'—')+' · '+(c.topic_id??'편집/미확인')),el('td',(a.provider||'—')+' · '+(a.model||'—')));const status=el('td');status.append(badge(a.status));row.append(status,el('td',stamp(a.started)),el('td',stamp(a.finished)));table.append(row)}wrap.append(table);host.append(el('h3','최근 유료 직접 호출 · 저장 이력'),wrap)}
function batchStatus(data){const host=document.getElementById('batch-status');if(!host)return;const nodes=new Map([...host.querySelectorAll('details[data-key]')].map(d=>[d.dataset.key,d]));host.replaceChildren(el('h2','공급자 · Batch 상세'));
 const llm=data.llm||{};host.append(el('p','마지막 상태 저장 '+stamp(llm.observed_at)+(llm.stale?' · 마지막 worker 저장 기준':'')+' · '+(llm.state||'기록 없음'),'muted'));
 paidStatus(llm,host);host.append(el('h3','원격 Batch · 과거 이력 포함'));
 host.append(el('p','아래 건수는 저장된 전체 이력입니다. 현재 회차의 상태는 위 Agent 카드에서 확인하세요.','muted'),countsLine(llm.requests),details('단계별 저장 요청',llm.stages||{},'llm-stages',nodes));
 const wrap=el('div',undefined,'table-wrap'),table=el('table'),head=el('tr');for(const title of ['Batch / 대상','처리 상태','완료 / 전체','대기 경과','마지막 조회'])head.append(el('th',title));table.append(head);
 for(const b of llm.batches||[]){const p=b.progress||{},row=el('tr'),name=el('td');name.append(el('strong',(b.batch_id||b.id||'').slice(-14)),el('div',(b.topic_ids||[]).map(id=>'토픽 '+id).join(', '),'muted'),el('div',Object.keys(b.stages||{}).map(stageName).join(' · '),'muted'));row.append(name);const state=el('td');state.append(badge(p.status||b.status));if(b.error)state.append(el('div',b.error,'error'));row.append(state);const count=el('td'),bar=el('progress');bar.max=p.total||1;bar.value=p.completed||0;count.append(bar,el('span',`${p.completed??'—'} / ${p.total??'—'} · 실패 ${p.failed??0}`));row.append(count);row.append(el('td',duration(b.elapsed_seconds)+(b.elapsed_kind==='app_terminal_duration'?' · 종료까지':'')),el('td',stamp(p.polled_at)));table.append(row)}
 wrap.append(table);host.append(wrap,el('p','미완료 Batch는 앱 요청 생성 이후 경과, 완료 Batch는 앱 종료 기록까지의 소요입니다. 개별 완료 예정시각은 제공되지 않습니다.','muted'));
 const failures=llm.failed_requests||[];if(failures.length){host.append(el('h3','실패 요청 원인'));for(const f of failures)host.append(details('토픽 '+(f.context?.topic_id??'—')+' · '+stageName(f.schema)+' · '+(f.error||f.status),f,'failure-'+f.key,nodes))}
 host.append(details('최근 공급자·Batch 이벤트',llm.events||[],'llm-events',nodes))}
async function refresh(){if(refreshing)return;refreshing=true;document.getElementById('refresh').disabled=true;
 const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),20000);try{
 const path=location.pathname.replace(/\/$/,'')+'/status';
 const response=await fetch(path,{credentials:'same-origin',cache:'no-store',signal:controller.signal});
 if(!response.ok)throw new Error('상태 조회 실패 ('+response.status+')');const data=await response.json();
 batchStatus(data);scheduleStatus(data);
 const pubHost=document.getElementById('publication-status');if(pubHost){pubHost.replaceChildren();const pub=(data.main_publications||[])[0];if(pub){const box=el('div',undefined,'publication');box.append(el('strong',stamp(pub.scheduled_at)+' 주요 이슈 '+pub.selected_count+'개 공개'),el('div','최근 반영 '+stamp(pub.snapshot_at)+(pub.partial?' · 완료된 결과부터 공개 중':'')));if(!pub.cycle_id)box.append(el('small','연결된 Manager 회차 기록 없음 · 실제 게시된 분석 결과로 구성'));pubHost.append(box)}}
 const host=document.getElementById('cycles'),fragment=document.createDocumentFragment();
 const scrollX=window.scrollX,scrollY=window.scrollY,active=document.activeElement;
 reportNodes=new Map([...host.querySelectorAll('details[data-key]')].map(d=>[d.dataset.key,d]));
 document.getElementById('error').textContent='';
 if(!data.cycles.length)fragment.append(el('p','아직 실행 기록이 없습니다.'));
 hasRunning=data.cycles.some(c=>c.status==='running');statusNodes=new Map();
 let cycleIndex=0;for(const cycle of data.cycles){const section=el('section');
 const heading=el('h2','실행 기록 #'+cycle.cycle_id+' · '+(labels[cycle.status]||cycle.status));
 const phase=el('p','구간: '+cycle.window_key+' · 단계: '+(phases[cycle.phase]||cycle.phase));
 statusNodes.set('cycle-'+cycle.cycle_id,{heading,phase,window:cycle.window_key});
 section.append(heading,phase,
 el('p','시작 '+stamp(cycle.started_at)+' · 완료 '+stamp(cycle.finished_at)+' · 주요 이슈 공개 '+stamp(cycle.main_visible_at)));
 const timing=cycle.timing;if(timing?.state){const timingLabels={operator_closed:'운영자 종료 · 완료 결과 보존',within_target:'목표 시간 내 처리',grace:'grace 처리 중',carry_over:'grace 초과 · 남은 작업 이월',completed:'전체 처리 완료',interrupted:'중단 · 수집·분석 복구 필요',terminal_with_errors:'처리 종료 · 오류 확인 필요'};section.append(el('p','전체 경과 '+duration(timing.wall_elapsed_seconds)+' · '+(timingLabels[timing.state]||timing.state)+' · 목표 '+duration(timing.target_seconds)+' + grace '+duration(timing.grace_seconds)),el('p','grace 종료 '+stamp(timing.grace_until)+' · 분석 대기 '+timing.pending_analysis_jobs+'건 · 편집 대기 '+timing.pending_editorial_tasks+'건'),el('small','전체 경과에는 서비스 중지 시간이 포함됩니다. Manager 종료와 전체 분석 완료는 별도입니다.'))}
 if(cycle.report?.collection_recovery?.work_until)section.append(el('p','현재 수집 복구·추론 상한 '+stamp(cycle.report.collection_recovery.work_until)));
 const pub=cycle.publication||{},latestPub=(data.main_publications||[])[0],pastEdition=latestPub&&new Date(pub.scheduled_at)<new Date(latestPub.scheduled_at),pubLabel={published:'주요 이슈 공개됨',scheduled:'공개 예약',ready_not_selected:'완료된 게시물은 있으나 주요 이슈에 미반영',waiting_analysis:'주요 이슈에 반영할 분석 대기'};const publication=el('div',undefined,'publication '+(pastEdition?'history':pub.state==='published'?'':'pending'));publication.append(el('strong',(pastEdition?'과거 예약 결과 · ':'')+(pubLabel[pub.state]||'공개 상태 확인')),el('div','예약 '+stamp(pub.scheduled_at)+' · 주요 이슈 '+(pub.selected_count??0)+'개'+(pub.partial?' · 나머지 분석 진행 중':'')));if(pub.overdue_seconds)publication.append(el('div',(pastEdition?'해당 과거 예약 이후 ':'예정 시각에서 ')+duration(pub.overdue_seconds)+' 경과'+(pastEdition?' · 현재 자동 실행 상태와 별도':''),pastEdition?'muted':'error'));section.append(publication);
 const grid=el('div',undefined,'grid');for(const a of cycle.agents){const card=el('article',undefined,'agent-card');
 const state=el('p','실행 기록: '+(labels[a.status]||a.status),'status'),phase=el('p',phases[a.phase]||a.phase),updated=el('small','수집 실행 기록 갱신 '+stamp(a.updated_at));
 statusNodes.set('agent-'+cycle.cycle_id+'-'+a.category,{state,phase,updated});
 const pipeline=a.pipeline||{},counts=pipeline.counts||{},jobs=pipeline.jobs||[],priority={failed:0,running:1,waiting_batch:2,queued:3,ready:4,excluded:5},visibleJobs=[...jobs].sort((x,y)=>(priority[x.status]??6)-(priority[y.status]??6));card.append(el('h3',a.label),badge(!jobs.length&&['interrupted','failed','timeout','deferred'].includes(a.status)?a.status:(pipeline.status||a.status)),countsLine(counts),stageFlow(jobs));
 card.append(updated);
 const step=(a.report||{}).active_step;if(step)card.append(el('p','최근 작업: '+[step.event,step.provider,step.model,step.source_id].filter(Boolean).join(' · ')));
 for(const job of visibleJobs){const item=el('div',undefined,'job');item.append(el('div','토픽 '+job.topic_id+' · '+(job.label||''),'job-label'),badge(job.status),progressLine(job));if(job.llm)item.append(el('small',stageName(job.llm.schema)+' · '+(labels[job.llm.status]||job.llm.status)));if(job.error)item.append(el('pre',job.error,'error'));card.append(item)}
 card.append(el('small','현재 연결된 분석 작업 전체 '+jobs.length+'건'));
 card.append(state,phase);
 for(const job of visibleJobs){if(job.llm_stages)card.append(details('토픽 '+job.topic_id+' 단계별 요청',job.llm_stages,'stages-'+job.topic_id))}
 const errors=(a.report||{}).errors||[];if(errors.length)card.append(details('실행 당시 오류 '+errors.length+'건',errors,'errors-'+cycle.cycle_id+'-'+a.category));
 card.append(details('현재 분석 작업 상세',pipeline,'pipeline-'+cycle.cycle_id+'-'+a.category),details('Agent 보고서',a.report,'agent-'+cycle.cycle_id+'-'+a.category));grid.append(card)}
 section.append(grid,details('Manager 보고서·오류·완료 보고',cycle.report,'manager-'+cycle.cycle_id));
 const livePending=cycle.agents.some(a=>(a.pipeline?.jobs||[]).some(j=>!['ready','excluded','failed'].includes(j.status)));
 if((data.recovery_only_mode?.cycle_ids||[]).includes(cycle.cycle_id)||livePending||cycleIndex++===0&&(!pastEdition||!cycle.finished_at))fragment.append(section);else{const key='history-'+cycle.cycle_id,d=reportNodes.get(key)||el('details');d.dataset.key=key;if(!d.firstChild)d.append(el('summary'),el('div'));d.firstChild.textContent='이전 '+heading.textContent;d.children[1].replaceChildren(section);fragment.append(d)}}
 host.replaceChildren(fragment);if(active&&active.isConnected)active.focus({preventScroll:true});window.scrollTo(scrollX,scrollY);
 document.getElementById('updated').textContent='갱신 '+stamp(new Date().toISOString());
 }catch(e){document.getElementById('error').textContent=e.name==='AbortError'?'상태 조회 시간이 초과되었습니다. 다음 자동 갱신에서 다시 확인합니다.':e.message}
 finally{clearTimeout(timeout);refreshing=false;document.getElementById('refresh').disabled=false}}
document.getElementById('refresh').addEventListener('click',refresh);
function autoRefresh(){if(document.getElementById('auto').checked&&!document.hidden)return refresh()}
async function heartbeat(){if(!hasRunning||checking||refreshing||document.hidden||!document.getElementById('auto').checked)return;
 checking=true;const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),4000);try{
 const response=await fetch(location.pathname.replace(/\/$/,'')+'/heartbeat',{credentials:'same-origin',cache:'no-store',signal:controller.signal});
 if(!response.ok)return;const data=await response.json();hasRunning=data.cycles.some(c=>c.status==='running');
 for(const c of data.cycles){const n=statusNodes.get('cycle-'+c.cycle_id);if(n){if(['running','interrupted','failed'].includes(c.status))n.heading.textContent='실행 기록 #'+c.cycle_id+' · '+(labels[c.status]||c.status);n.phase.textContent='구간: '+n.window+' · 단계: '+(phases[c.phase]||c.phase)}
 for(const a of c.agents){const n=statusNodes.get('agent-'+c.cycle_id+'-'+a.category);if(n){n.state.textContent='실행 기록: '+(labels[a.status]||a.status);n.phase.textContent=phases[a.phase]||a.phase;n.updated.textContent='수집 실행 기록 갱신 '+stamp(a.updated_at)}}}
 }catch(e){/* A failed heartbeat keeps reports and retries on the next timer. */}finally{clearTimeout(timeout);checking=false}}
document.addEventListener('visibilitychange',autoRefresh);
window.addEventListener('online',autoRefresh);
document.getElementById('auto').addEventListener('change',autoRefresh);
refresh();setInterval(autoRefresh,15000);setInterval(heartbeat,5000);
</script></html>"""


class Utf8Basic(HTTPBasic):
    async def __call__(self, request: Request) -> HTTPBasicCredentials | None:
        scheme, _, encoded = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "basic":
            return None
        try:
            decoded = base64.b64decode(encoded, validate=True).decode("utf-8")
            username, separator, password = decoded.partition(":")
            if not separator:
                raise ValueError("Missing password separator")
        except (ValueError, UnicodeError) as exc:
            raise HTTPException(401, "운영자 인증 형식이 올바르지 않습니다.", headers={
                "WWW-Authenticate": 'Basic realm="ProgCons Admin", charset="UTF-8"'}) from exc
        return HTTPBasicCredentials(username=username, password=password)


def admin_router(settings, factory):
    router = APIRouter()
    security = Utf8Basic(auto_error=False)
    credentials_dependency = Depends(security)

    def authenticate(credentials: HTTPBasicCredentials | None = credentials_dependency):
        if not settings.admin_password:
            raise HTTPException(503, "ADMIN_PASSWORD를 설정해야 운영자 페이지를 사용할 수 있습니다.")
        valid = credentials is not None and secrets.compare_digest(
            credentials.username.encode("utf-8"), b"admin") and secrets.compare_digest(
            credentials.password.encode("utf-8"), settings.admin_password.encode("utf-8"))
        if not valid:
            raise HTTPException(401, "운영자 인증이 필요합니다.", headers={"WWW-Authenticate": 'Basic realm="ProgCons Admin", charset="UTF-8"'})

    @router.get("/admin", response_class=HTMLResponse, include_in_schema=False,
                dependencies=[Depends(authenticate)])
    def dashboard():
        return HTMLResponse(PAGE, headers={"Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY"})

    @router.get("/admin/status", include_in_schema=False, dependencies=[Depends(authenticate)])
    def status():
        from fastapi.encoders import jsonable_encoder
        from fastapi.responses import JSONResponse

        from .admin_status import admin_dashboard
        return JSONResponse(jsonable_encoder(admin_dashboard(settings, factory)), headers={"Cache-Control": "no-store"})

    @router.get("/admin/heartbeat", include_in_schema=False, dependencies=[Depends(authenticate)])
    def heartbeat():
        from fastapi.encoders import jsonable_encoder
        from fastapi.responses import JSONResponse

        from .manager_runtime import manager_heartbeat
        return JSONResponse(jsonable_encoder(manager_heartbeat(factory)), headers={"Cache-Control": "no-store"})

    return router
