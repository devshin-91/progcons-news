import { onCLS, onINP, onLCP } from 'web-vitals';
import { newId } from './ids';
import { createActionTracker, type ReadRef } from './actionTracker';
export type Sample = {at:string;name:string;value:number;unit:string;session:string;run:string;variant:string;mode:string;cache:string;[key:string]:unknown};
const enabled=import.meta.env.VITE_METRICS_ENABLED!=='false';
const session=newId(); const samples:Sample[]=[];
const tracker=createActionTracker(newId,()=>performance.now());
let backendVersion:string|undefined;
let screen={menu:'top',topic:'',date:'',slot:'',theme:'light'};
const requestedRun=new URLSearchParams(location.search).get('ab_run')||'';
const run=import.meta.env.VITE_AB_MODE==='true'&&/^[A-Za-z0-9._-]{1,64}$/.test(requestedRun)?requestedRun:import.meta.env.VITE_RUN_ID||'manual';
export const currentActionId=()=>tracker.snapshot()?.id;
export const currentActionName=()=>tracker.snapshot()?.name;
export const attachRead=(id:string|undefined,read:ReadRef)=>tracker.attach(id,read);
export const setBackendVersion=(version:string)=>{backendVersion=version;};
export const setScreenContext=(page:typeof screen)=>{screen=page;};
export function record(name:string,value:number,unit='ms',extra:Record<string,unknown>={}) {
  if(!enabled)return;
  samples.push({at:new Date().toISOString(),name,value,unit,session,run,variant:'react',frontend_version:'0.3.0',backend_version:backendVersion,
    compatibility_baseline:'0.16.65',mode:import.meta.env.VITE_DATA_MODE||'mock',cache:import.meta.env.VITE_CACHE_MODE||'off',...extra});
  if(samples.length>10000)samples.shift();
}
export function initVitals(){
  if(!enabled)return;
  onLCP(m=>record('LCP',m.value,'ms',{metricId:m.id,rating:m.rating}));
  onINP(m=>record('INP',m.value,'ms',{metricId:m.id,rating:m.rating}));
  onCLS(m=>record('CLS',m.value,'score',{metricId:m.id,rating:m.rating}));
}
export function exportMetrics(){
  const data=JSON.stringify({schema:2,layer:'browser',exportedAt:new Date().toISOString(),samples},null,2);
  const url=URL.createObjectURL(new Blob([data],{type:'application/json'}));
  const a=document.createElement('a');a.href=url;a.download=`progcons-react-${Date.now()}.json`;a.click();setTimeout(()=>URL.revokeObjectURL(url),1000);
}
export function startAction(name:string){
  delete document.documentElement.dataset.viewReady;
  const {previous}=tracker.start(name);
  if(previous)record('action_cancelled',performance.now()-previous.start,'ms',{action:previous.name,action_id:previous.id,render_id:previous.id});
}
export function rendered(outcome='success'){
  const pending=tracker.snapshot();if(!pending)return()=>{};
  let second=0;
  const first=requestAnimationFrame(()=>{second=requestAnimationFrame(()=>{
    const action=tracker.finish(pending.id);if(!action)return;
    const page={...screen}; const value=performance.now()-action.start;
    record('view_ready_ms',value,'ms',{action:action.name,action_id:action.id,render_id:action.id,outcome,page,reads:action.reads,layer:'browser',navigation_mode:'spa'});
    document.documentElement.dataset.viewReady=action.id;
    document.documentElement.dataset.viewOutcome=outcome;
    // Same attribute names as the backend screen marker, explicitly browser/spa.
    // This is NOT a Python/server render or fragment_wall_ms measurement.
    let marker=document.getElementById('progcons-completion');
    if(!marker){marker=document.createElement('span');marker.id='progcons-completion';marker.hidden=true;document.body.append(marker);}
    const attrs={run,mode:import.meta.env.VITE_DATA_MODE||'mock',cache:import.meta.env.VITE_CACHE_MODE||'off','detail-layout':import.meta.env.VITE_DETAIL_LAYOUT||'tabs',outcome:outcome==='success'?'ok':outcome,navigation:'spa',layer:'browser',...page};
    for(const [key,v]of Object.entries(attrs))marker.setAttribute(`data-progcons-${key}`,v);
    marker.setAttribute('data-progcons-render',action.id);
  });});
  return()=>{cancelAnimationFrame(first);cancelAnimationFrame(second);};
}

declare global { interface Window { __progconsMetricsSnapshot?:()=>Sample[] } }
if(import.meta.env.VITE_AB_MODE==='true') window.__progconsMetricsSnapshot=()=>samples.map(sample=>({...sample}));
