// Small DOM harness for the actual dashboard script; no live network or credentials.
const fs = require('fs'), vm = require('vm'), assert = require('node:assert/strict');
class Element {
  constructor(tag, document) { this.tagName=tag;this.document=document;this.children=[];this.parent=null;this.dataset={};this.open=false;this.scrollTop=0;this.scrollLeft=0;this.checked=false;this.listeners={};this._text=''; }
  append(...nodes) {for(const n of nodes){if(n.tagName==='fragment'){this.append(...[...n.children]);continue}if(n.parent)n.parent.children.splice(n.parent.children.indexOf(n),1);n.parent=this;this.children.push(n)}}
  replaceChildren(...nodes) { for(const c of this.children)c.parent=null;this.children=[];this.append(...nodes); }
  set textContent(s){this._text=String(s);this.replaceChildren()}
  get textContent(){return this._text+this.children.map(n=>n.textContent).join('')}
  get firstChild(){return this.children[0]||null}
  get isConnected(){return this.parent ? this.parent.isConnected : this.tagName==='root'}
  querySelectorAll(selector){const matches=[];for(const n of this.children){if(n.tagName===selector||selector==='details[data-key]'&&n.tagName==='details'&&n.dataset.key)matches.push(n);matches.push(...n.querySelectorAll(selector))}return matches}
  querySelector(selector){return this.querySelectorAll(selector)[0]||null}
  addEventListener(type, callback){this.listeners[type]=callback}
  focus(){this.document.activeElement=this}
}
const doc={hidden:false,listeners:{},addEventListener(type,callback){this.listeners[type]=callback},createElement(tag){return new Element(tag,this)},createDocumentFragment(){return new Element('fragment',this)},getElementById(id){return ids[id]}};
const root=new Element('root',doc),ids={};
for(const id of ['cycles','error','refresh','auto','updated','batch-status','schedule-status','publication-status']){ids[id]=new Element('div',doc);root.append(ids[id])}
ids.auto.checked=true;doc.activeElement=ids.refresh;
let fetchCount=0,fail=false,hang=false,revision=0,stopped=false,overrideData=null;
const data=()=>overrideData||({llm:{state:'available',requests:{submitted:27},stages:{ArticleAnalysisOutput:{submitted:27}},batches:[{batch_id:'batch-1',status:'in_progress',progress:{status:'in_progress',total:27,completed:2,failed:0}}]},cycles:[{cycle_id:1,window_key:'18:00–21:00',status:stopped?'interrupted':'running',phase:stopped?'stopped':'listening',agents:[{category:'international',label:'국제',status:stopped?'interrupted':'running',phase:stopped?'stopped':'collection',report:{events:Array.from({length:50},(_,i)=>({i,revision}))}}],report:{revision}}]});
const intervals=[],timeouts=new Map(),win={scrollX:0,scrollY:460,listeners:{},addEventListener(type,callback){this.listeners[type]=callback},scrollTo(x,y){this.scrollX=x;this.scrollY=y}};
const context={document:doc,window:win,location:{pathname:'/admin'},Intl,Date,Map,console,AbortController,
  fetch:async(_path,options)=>{fetchCount++;if(fail)throw new Error('offline');if(hang)return new Promise((_resolve,reject)=>options.signal.addEventListener('abort',()=>reject(Object.assign(new Error('aborted'),{name:'AbortError'}))));return {ok:true,json:async()=>data()}},
  setTimeout(fn,ms){const key=Symbol();timeouts.set(key,{fn,ms});return key},clearTimeout(key){timeouts.delete(key)},
  setInterval(fn,ms){intervals.push({fn,ms})}};
vm.createContext(context);const page=fs.readFileSync(process.argv[2],'utf8');
vm.runInContext(page.match(/<script>([\s\S]*?)<\/script>/)[1],context);
const flush=()=>new Promise(resolve=>setImmediate(resolve));
(async()=>{
 await flush();assert.equal(intervals[0].ms,15000);assert.equal(fetchCount,1);
 assert.equal(ids['batch-status'].querySelectorAll('table').length,2);
 assert(ids['batch-status'].textContent.includes('최근 유료 직접 호출'));
 assert.equal(ids['batch-status'].querySelectorAll('article').length,0);
 assert.equal(ids.cycles.querySelectorAll('div').filter(n=>n.className?.startsWith('flow-step')).length,5);
 assert(page.indexOf('<div id="cycles"')<page.indexOf('<section id="batch-status"'));
 const get=(key)=>ids.cycles.querySelectorAll('details[data-key]').find(n=>n.dataset.key===key);
 const agent=get('agent-1-international'),manager=get('manager-1');
 const batch=ids['batch-status'].querySelectorAll('details[data-key]').find(n=>n.dataset.key==='llm-stages');batch.open=true;batch.querySelector('pre').scrollTop=80;
 agent.open=manager.open=true;agent.querySelector('pre').scrollTop=180;agent.firstChild.focus();
 revision++;await context.refresh();
 assert.equal(get('agent-1-international'),agent);assert.equal(get('manager-1'),manager);
 assert(ids['batch-status'].textContent.includes('batch-1'));assert(batch.isConnected&&batch.open);assert.equal(batch.querySelector('pre').scrollTop,80);
 assert(agent.open&&manager.open);assert.equal(agent.querySelector('pre').scrollTop,180);
 assert.equal(win.scrollY,460);assert.equal(doc.activeElement,agent.firstChild);
 assert(manager.textContent.includes('1'));
 const before=fetchCount;ids.auto.checked=false;await intervals[0].fn();assert.equal(fetchCount,before);
 ids.auto.checked=true;doc.hidden=true;await intervals[0].fn();assert.equal(fetchCount,before);
 doc.hidden=false;await intervals[0].fn();await flush();assert.equal(fetchCount,before+1);
 fail=true;await ids.refresh.listeners.click();assert.equal(ids.error.textContent,'offline');
 assert.equal(get('agent-1-international'),agent);assert(agent.open);
 assert.equal(ids.refresh.disabled,false);
 fail=false;const recovered=fetchCount;await win.listeners.online();assert.equal(fetchCount,recovered+1);
 doc.hidden=true;await doc.listeners.visibilitychange();assert.equal(fetchCount,recovered+1);
 doc.hidden=false;await doc.listeners.visibilitychange();assert.equal(fetchCount,recovered+2);
 ids.auto.checked=false;await doc.listeners.visibilitychange();assert.equal(fetchCount,recovered+2);
 ids.auto.checked=true;await ids.auto.listeners.change();assert.equal(fetchCount,recovered+3);
 hang=true;const pending=context.refresh();await flush();assert.equal(ids.refresh.disabled,true);
 assert.equal(timeouts.size,1);const timeout=[...timeouts.values()][0];assert.equal(timeout.ms,20000);timeout.fn();await pending;
 assert(ids.error.textContent.includes('시간이 초과'));assert.equal(ids.refresh.disabled,false);assert.equal(timeouts.size,0);
 hang=false;await intervals[0].fn();assert.equal(ids.error.textContent,'');assert.equal(get('agent-1-international'),agent);assert(agent.open&&manager.open);
 assert.equal(intervals[1].ms,5000);const beforeHeartbeat=fetchCount,reportText=agent.querySelector('pre').textContent;
 stopped=true;revision++;await intervals[1].fn();assert.equal(fetchCount,beforeHeartbeat+1);
 assert(ids.cycles.textContent.includes('중단'));assert.equal(get('agent-1-international'),agent);assert(agent.open&&manager.open);
 assert.equal(agent.querySelector('pre').textContent,reportText);assert.equal(agent.querySelector('pre').scrollTop,180);
 await intervals[1].fn();assert.equal(fetchCount,beforeHeartbeat+1);
 assert.equal(context.duration(1494*60),'1일 54분');assert.equal(context.duration(61),'1분');assert.equal(context.duration(45),'45초');assert.equal(context.duration(null),'—');
 context.scheduleStatus({schedule:{service:{state:'active',pid:123,enabled:true},next_cycle_at:'2026-10-22T09:00:00+09:00',next_publication_at:'2026-10-22T12:00:00+09:00'},cycles:[]});
 assert(ids['schedule-status'].textContent.includes('스케줄 서비스: active'));assert(ids['schedule-status'].textContent.includes('PID 123'));assert(ids['schedule-status'].textContent.includes('설정상 시작'));assert(ids['schedule-status'].textContent.includes('미완료 0건'));
 context.scheduleStatus({schedule:{service:{state:'inactive'},stale:true},cycles:[]});assert(ids['schedule-status'].textContent.includes('활성 상태인지 확인'));assert(ids['schedule-status'].textContent.includes('오래됐습니다'));
 const completedFlow=context.stageFlow([{status:'ready',llm_stages:{CommentBatchAnalysisOutput:{completed:28,failed:1}}}]);assert.equal(completedFlow.querySelectorAll('div').filter(n=>n.className==='flow-step bad').length,0);assert(completedFlow.textContent.includes('실패 기록 1'));
 overrideData={llm:{},main_publications:[{scheduled_at:'2026-10-22T06:00:00+09:00',snapshot_at:'2026-10-22T06:46:38+09:00',selected_count:5}],cycles:[{cycle_id:1,status:'completed_with_errors',finished_at:'2026-10-21T05:54:15+09:00',window_key:'2026-10-21T03:00:00+09:00',report:{},agents:[],publication:{state:'ready_not_selected',scheduled_at:'2026-10-21T06:00:00+09:00',selected_count:0,overdue_seconds:1494*60}}]};
 await context.refresh();assert(get('history-1'));assert.equal(get('history-1').open,false);assert(ids.cycles.textContent.includes('과거 예약 결과'));assert(ids.cycles.textContent.includes('1일 54분'));assert(!ids.cycles.textContent.includes('1494분'));assert(ids.cycles.textContent.includes('현재 자동 실행 상태와 별도'));
 overrideData.cycles[0].timing={state:'grace',wall_elapsed_seconds:14400,target_seconds:10800,grace_seconds:9000,grace_until:'2026-10-23T02:30:00+09:00',pending_analysis_jobs:31,pending_editorial_tasks:2};
 await context.refresh();assert(ids.cycles.textContent.includes('전체 경과'));assert(ids.cycles.textContent.includes('grace 처리 중'));assert(ids.cycles.textContent.includes('분석 대기 31건'));assert(ids.cycles.textContent.includes('Manager 종료와 전체 분석 완료는 별도'));
 overrideData.cycles[0].timing.state='carry_over';await context.refresh();assert(ids.cycles.textContent.includes('남은 작업 이월'));
 overrideData.cycles[0].status='interrupted';overrideData.cycles[0].timing.state='interrupted';
 overrideData.cycles[0].report={collection_recovery:{work_until:'2026-10-23T19:37:00+09:00'}};
 overrideData.cycles[0].agents=[{category:'politics',label:'정치',status:'interrupted',phase:'stopped',report:{},pipeline:{status:'no_release',counts:{},jobs:[]}}];
 await context.refresh();assert(ids.cycles.textContent.includes('중단 · 수집·분석 복구 필요'));assert(!ids.cycles.textContent.includes('전체 처리 완료'));assert(!ids.cycles.textContent.includes('게시 대상 없음'));assert(ids.cycles.textContent.includes('현재 수집 복구·추론 상한'));
 console.log('dashboard state preservation and interrupted recovery display passed');
})().catch(e=>{console.error(e);process.exitCode=1});
