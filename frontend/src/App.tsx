import { Suspense, useEffect, useLayoutEffect, useRef, useState } from 'react';
import { checkBackend, clearCache, getHome, getPage, isMock } from './api';
import { currentActionName, exportMetrics, rendered, setScreenContext, startAction } from './metrics';
import { CATEGORIES, GROUPS, SLOTS, safeUrl, selectIssues, type Claim, type Home, type Issue, type Opinion, type Page } from './types';
const fullDetail=import.meta.env.VITE_DETAIL_LAYOUT==='full';
const diagnostics=import.meta.env.VITE_DIAGNOSTICS_ENABLED!=='false';
import Keywords from './components/Keywords';
import {CommentStatus, commentAnalysisPending} from './components/CommentStatus';
import { readRoute, routeQuery, resolveSlot, type Route } from './routing';
const today = () => new Intl.DateTimeFormat('sv-SE', { timeZone: 'Asia/Seoul' }).format(new Date());
const num = (n?: number) => (n ?? 0).toLocaleString('ko-KR');
const time = (s?: string) => s && !Number.isNaN(Date.parse(s)) ? new Intl.DateTimeFormat('ko-KR', {timeZone:'Asia/Seoul',month:'numeric',day:'numeric',hour:'2-digit',minute:'2-digit'}).format(new Date(s)) : '게시 시각 미제공';
function locationState() {
  let preferred='light';try{preferred=localStorage.getItem('progcons-theme')||'light';}catch{}
  return readRoute(location.search,today(),isMock,preferred);
}
function usePayload(route:Route,refresh:number){
  const resourceKey=`${route.date}:${route.topic||'home'}`;const key=`${resourceKey}:${refresh}`;
  const [state,setState]=useState<{key:string;resourceKey:string;loading:boolean;data?:Home|Page;error?:string}>({key:'',resourceKey:'',loading:true});
  useEffect(()=>{
    const controller=new AbortController();
    setState(previous=>({key,resourceKey,loading:true,data:previous.resourceKey===resourceKey?previous.data:undefined}));
    const load=route.topic?getPage(route.topic,controller.signal):getHome(route.date,controller.signal);
    load.then(data=>{if(!controller.signal.aborted)setState({key,resourceKey,loading:false,data});})
      .catch(e=>{if(!controller.signal.aborted)setState({key,resourceKey,loading:false,error:e instanceof Error?e.message:'조회에 실패했습니다.'});});
    return()=>controller.abort();
  },[key]);
  return state.key===key?state:{key,resourceKey,loading:true,data:state.resourceKey===resourceKey?state.data:undefined};
}
function SourceLink({url,children}:{url?:string;children:React.ReactNode}) { const href=safeUrl(url);return href?<a href={href} target="_blank" rel="noopener noreferrer">{children} ↗</a>:<span>{children}</span>; }
function Claims({rows,opinion}:{rows:Claim[];opinion:Opinion}) {return <>{rows.length?rows.map((r,i)=><div className="claim" key={i}><p>{r.claim}</p>{r.explanation&&<p className="muted">{r.explanation}</p>}<div className="source-links">{r.evidence_ids?.map(id=>{const c=opinion.citations?.find(c=>c.evidence_id===id);return c?<SourceLink key={id} url={c.url}>{c.publisher||'출처'}</SourceLink>:null;})}</div></div>):<p className="muted">저장된 주장이 없습니다.</p>}</>;}
function Distribution({opinion}:{opinion:Opinion}) {if(commentAnalysisPending(opinion))return <CommentStatus/>;const counts=Object.entries(opinion.comment_orientation_counts||{}).filter(([,n])=>n>0);const total=counts.reduce((sum,[,n])=>sum+n,0);return <section className="panel"><h2>분석된 댓글의 관점 분포</h2>{total?<><div className="distribution" aria-hidden="true">{counts.map(([g,n])=><span key={g} className={g} style={{width:`${n/total*100}%`}}/>)}</div><div className="legend">{counts.map(([g,n])=><span key={g} className={g}>{GROUPS[g]||g} <strong>{(n/total*100).toFixed(1)}%</strong> · {num(n)}개</span>)}</div></>:<p>저장된 댓글 분포가 없습니다.</p>}<p className="muted">분석 표본의 분포이며 전체 여론을 뜻하지 않습니다.</p>{Object.values(opinion.comment_exclusion_counts||{}).reduce((a,b)=>a+b,0)>0&&<p className="notice">분석 제외 {num(Object.values(opinion.comment_exclusion_counts||{}).reduce((a,b)=>a+b,0))}개 · 제외 표본은 중립으로 계산하지 않습니다.</p>}</section>;}
function Detail({page}:{page:Page}) {
  const [tab,setTab]=useState('overview');const {topic,opinion}=page;
  return <><div className="eyebrow">{CATEGORIES[topic.category]||topic.category} / ISSUE {topic.topic_id}</div><h1 data-testid="issue-title">{topic.label}</h1><p className="muted">이슈 게시 {time(topic.published_at)}</p><div className="tags">{topic.keywords?.map((k,i)=><span key={i}>#{k}</span>)}</div>
    {commentAnalysisPending(opinion)&&<p className="notice" role="status">기사 분석 완료 · 댓글 반응 분석 중</p>}
    {!opinion?<section className="panel">이 이슈에는 저장된 관점 분석이 없습니다.</section>:<>{!fullDetail&&<div className="tabs" role="group" aria-label="상세 보기"><button aria-pressed={tab==='overview'} onClick={()=>{if(tab!=='overview'){startAction('detail_tab');setTab('overview');}}}>이슈와 관점</button><button aria-pressed={tab==='keywords'} onClick={()=>{if(tab!=='keywords'){startAction('detail_tab');setTab('keywords');}}}>댓글과 키워드</button></div>}
    {fullDetail||tab==='overview'?<><section className="panel"><div className="eyebrow">THE CONTEXT</div><h2>무슨 일이 있었나</h2><Claims rows={opinion.framing?.neutral_claims||[]} opinion={opinion}/></section><div className="section-title"><h2>같은 이슈, 다른 우선순위</h2></div><p className="muted">기사에 보도된 가치·정책 관점을 비교합니다. 작성자의 정치 성향 판정이 아닙니다.</p><div className="perspectives"><section className="panel progressive"><div className="eyebrow">PROGRESSIVE</div><h2>진보적 관점</h2><Claims rows={opinion.framing?.progressive_claims||[]} opinion={opinion}/></section><section className="panel conservative"><div className="eyebrow">CONSERVATIVE</div><h2>보수적 관점</h2><Claims rows={opinion.framing?.conservative_claims||[]} opinion={opinion}/></section></div>{!!opinion.framing?.unmapped_claims?.length&&<section className="panel"><h2>보도된 주장·반론</h2><Claims rows={opinion.framing.unmapped_claims} opinion={opinion}/></section>}{!fullDetail&&<ReadyBoundary dependency={tab}/>}</>:<><Distribution opinion={opinion}/><Suspense fallback={<p role="status">시각화를 준비하고 있습니다…</p>}>{!commentAnalysisPending(opinion)&&<Keywords opinion={opinion}/>}</Suspense></>}
    {fullDetail&&<><Distribution opinion={opinion}/><Suspense fallback={<p role="status">시각화를 준비하고 있습니다…</p>}>{!commentAnalysisPending(opinion)&&<Keywords opinion={opinion}/>}</Suspense></>}
    <details className="panel"><summary>분석 범위와 한계</summary><ul>{[...(opinion.warnings||[]),...(opinion.framing?.limitations||[])].map((w,i)=><li key={i}>{w}</li>)}</ul></details></>}
    <details className="panel" data-testid="sources"><summary>관련 자료 · {topic.articles?.length||0}개</summary><ul className="sources">{topic.articles?.map(a=><li key={a.article_id}><SourceLink url={a.url}>{a.publisher} · {a.title}</SourceLink><div className="muted">{time(a.published_at)} · 댓글 {num(a.comment_count)}</div></li>)}</ul></details></>;
}
function ReadyBoundary({dependency}:{dependency:unknown}) {useLayoutEffect(()=>rendered(),[dependency]);return null;}
function Card({issue,index,open,href}:{issue:Issue;index:number;open:()=>void;href:string}) {return <article className="issue-card"><span className="rank">{String(index+1).padStart(2,'0')}</span><div className="card-body"><div className="eyebrow">{CATEGORIES[issue.category]||issue.category}</div><h2><button className="title-button" onClick={open} data-testid={`topic-${issue.topic_id}`} data-progcons-topic-target={issue.topic_id} data-href={href}>{issue.label}</button></h2><p>{issue.brief||'이슈의 배경과 여러 관점을 살펴보세요.'}</p><div className="meta"><span>기사 {num(issue.article_count)}</span><span>매체 {num(issue.publisher_count)}</span><span>댓글 {num(issue.comment_count)}</span><span>{time(issue.published_at)}</span></div></div><button className="arrow" onClick={open} aria-label={`${issue.label} 상세 보기`}>↗</button></article>;}
export default function App() {
  const [route,setRoute]=useState(locationState);const [refresh,setRefresh]=useState(0);const theme=route.theme;
  const [connection,setConnection]=useState('');const [checking,setChecking]=useState(false);const healthController=useRef<AbortController|null>(null);
  useEffect(()=>()=>healthController.current?.abort(),[]);
  const state=usePayload(route,refresh);const main=useRef<HTMLElement>(null);
  useEffect(()=>{const pop=()=>{startAction('history_navigation');setRoute(locationState());};window.addEventListener('popstate',pop);return()=>window.removeEventListener('popstate',pop);},[]);
  const refreshSeconds = Number(import.meta.env.VITE_AUTO_REFRESH_SECONDS ?? 60);
  useEffect(()=>{
    if(isMock || state.loading || !Number.isFinite(refreshSeconds) || refreshSeconds < 15) return;
    const timer=window.setInterval(()=>{if(document.visibilityState==='visible'){startAction('auto_refresh');setRefresh(n=>n+1);}},Math.min(refreshSeconds,3600)*1000);
    return ()=>window.clearInterval(timer);
  },[route.date,route.topic,state.loading,refreshSeconds]);
  useEffect(()=>{document.documentElement.dataset.theme=theme;try{localStorage.setItem('progcons-theme',theme);}catch{}},[theme]);

  function navigate(patch:Partial<Route>,action:string){
    const next={...route,...patch};if(JSON.stringify(next)===JSON.stringify(route))return;
    startAction(action);setRoute(next);history.pushState(null,'',routeQuery(next));window.scrollTo({top:0});
  }
  async function verifyConnection(){
    healthController.current?.abort();const controller=new AbortController();healthController.current=controller;
    setChecking(true);setConnection('연결 확인 중…');
    try{const h=await checkBackend(controller.signal);if(!controller.signal.aborted)setConnection(`API ${h.version} · ${h.version==='0.16.65'?'기준 버전 일치':'기준 0.16.65과 다름 — 계약 확인 필요'}`);}
    catch(e){if(!controller.signal.aborted)setConnection(e instanceof Error?e.message:'연결 확인 실패');}
    finally{if(healthController.current===controller)setChecking(false);}
  }
  const home=!route.topic&&state.data?state.data as Home:undefined;const page=route.topic&&state.data?state.data as Page:undefined;
  const slot=home?resolveSlot(home,route.slot,route.category):route.slot;
  const rows=home?selectIssues(home,route.category,slot):[];const edition=home?.briefings?.[slot];
  useLayoutEffect(()=>{
    if(home&&slot!==route.slot){const next={...route,slot};history.replaceState(null,'',routeQuery(next));setRoute(next);return;}
    setScreenContext({menu:route.category,topic:route.topic?String(route.topic):'',date:route.date,slot:slot||'morning',theme});
    if(!state.loading){if(currentActionName()!=='auto_refresh')main.current?.focus({preventScroll:true});return rendered(state.error?'error':page&&!page.opinion?'incomplete':'success');}
  },[state,route,slot,theme]);
  useEffect(()=>{
    if(isMock||route.datePinned)return;
    const timer=window.setInterval(()=>{const day=today();if(day!==route.date)navigate({date:day,slot:'',topic:undefined},'date_rollover');},15000);
    return()=>window.clearInterval(timer);
  },[route]);
  return <div className="shell"><a className="skip" href="#main">본문으로 건너뛰기</a><header><button className="brand" onClick={()=>navigate({topic:undefined,category:'top'},'home_navigation')} aria-label="Prog & Cons News 홈">Prog<span aria-hidden="true">&amp;</span>Cons News</button><div className="header-actions">{isMock&&<span className="mode">가상 데이터 데모</span>}<button onClick={()=>navigate({theme:theme==='light'?'dark':'light'},'theme_change')} aria-label="테마 전환">{theme==='light'?'◐ 다크':'◑ 라이트'}</button></div></header>
    <div className="workspace"><aside><p className="eyebrow">EXPLORE</p><nav aria-label="이슈 분야" data-progcons-navigation="spa">{Object.entries({top:'주요 이슈',...CATEGORIES}).map(([key,label])=><button key={key} data-progcons-menu-target={key} data-href={routeQuery({...route,category:key,topic:undefined})} data-label={label} aria-current={route.category===key?'page':undefined} onClick={()=>navigate({category:key,topic:undefined},'category_change')}><span>{label}</span>{key==='top'&&<span aria-hidden="true">✦</span>}</button>)}</nav></aside>
    <main id="main" ref={main} tabIndex={-1} aria-busy={state.loading}><div className="toolbar">{route.topic?<button onClick={()=>navigate({topic:undefined},'back_to_feed')}>← 목록으로</button>:<span className="eyebrow">DAILY PERSPECTIVES</span>}<div className="controls"><label>조회 날짜 <input data-testid="feed-date" type="date" aria-label="조회 날짜" max={today()} disabled={isMock} value={route.date} onChange={e=>e.target.value&&navigate({date:e.target.value,datePinned:true,topic:undefined,slot:''},'date_change')}/></label><button aria-label="새로고침" onClick={()=>{startAction('refresh');clearCache();setRefresh(n=>n+1);}}>↻ 새로고침</button></div></div>
    {isMock&&<p className="demo-notice">가상 기사·댓글로 구성한 데모입니다. 표시 날짜는 2026-09-20으로 고정됩니다.</p>}
    {state.loading&&state.data&&<p role="status" className="muted">최신 자료를 확인하고 있습니다…</p>}
    {state.loading&&!state.data?<div className="skeleton" role="status" data-testid="loading"><p>이슈를 불러오고 있습니다…</p><div/><div/><div/></div>:state.error?<section className="panel error" role="alert"><h1>자료를 불러오지 못했습니다</h1><p>{state.error}</p><button onClick={()=>{startAction('retry');setRefresh(n=>n+1);}}>다시 시도</button></section>:page?<Detail key={page.topic.topic_id} page={page}/>:home?<><div className="heading"><div><div className="eyebrow">{route.date} · SEOUL</div><h1>{route.category==='top'?'오늘의 주요 이슈':`${CATEGORIES[route.category]} 이슈`}</h1><p className="subtitle">사실을 확인하고, 관점의 차이를 살펴보세요.</p></div><span className="issue-total">{rows.length}<small>ISSUES</small></span></div>
    {route.category==='top'&&home.briefings&&<div className="tabs" role="group" aria-label="브리핑 시간대">{Object.entries(SLOTS).map(([key,label])=><button key={key} aria-pressed={slot===key} disabled={home.briefings?.[key]?.status==='scheduled'} onClick={()=>navigate({slot:key},'slot_change')}>{label}</button>)}</div>}
    <section className="briefing"><div className="eyebrow">{route.category==='top'?'BRIEFING':'CATEGORY BRIEFING'}</div><p>{route.category==='top'?(edition?.summary||(rows.length?'주요 이슈의 배경과 여러 관점을 살펴보세요.':'공개된 주요 이슈가 없습니다.')):(home.category_briefings?.[route.category]?.summary||'선택 날짜의 게시물을 최신순으로 살펴보세요.')}</p></section>
    <div className="section-title"><h2>{route.category==='top'?'주요 이슈':'게시된 이슈'}</h2><span className="muted">{route.category==='top'?'편집 순위':'최신 게시순'}</span></div>
    <div data-testid="feed-list">{rows.length?rows.map((issue,index)=><Card key={issue.topic_id} href={routeQuery({...route,slot,topic:issue.topic_id})} issue={issue} index={index} open={()=>navigate({topic:issue.topic_id},'open_topic')}/>):<section className="panel" data-testid="empty">{route.category==='top'&&edition?.status==='scheduled'?'아직 공개되지 않은 브리핑입니다.':'선택한 날짜·분야·시간대에 게시된 이슈가 없습니다.'}</section>}</div>{home.category_has_more?.[route.category]&&<p className="notice">추가 게시물이 있습니다. 이 프론트 초안은 홈 응답에 포함된 목록까지만 표시합니다.</p>}
    </>:null}<footer><p>기사·댓글 분석은 수집한 자료를 바탕으로 하며, 전체 여론을 대표하지 않습니다.</p></footer>
    {diagnostics&&<details className="measurement"><summary>성능 측정 도구</summary><p>이 탭의 측정값을 JSON으로 내보냅니다. 실제 성능 비교는 API 모드에서 진행하세요. Web Vitals는 페이지를 숨긴 뒤 값이 확정될 수 있습니다.</p><button disabled={isMock||checking} onClick={verifyConnection}>API 연결·버전 확인</button> <span role="status">{connection}</span><p className="muted">연결 확인은 /health만 조회하며 /ready의 DB 확인은 호출하지 않습니다.</p><button onClick={exportMetrics}>측정 JSON 다운로드</button><p>데이터 {isMock?'mock':'api'} · 브라우저 캐시 {import.meta.env.VITE_CACHE_MODE||'off'} · run {import.meta.env.VITE_RUN_ID||'manual'}</p></details>}
    </main></div></div>;
}
