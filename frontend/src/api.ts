import { parseHome, parsePage } from './types';
import { attachRead, currentActionId, record, setBackendVersion } from './metrics';
import { createReader } from './reader';
import { newId } from './ids';
const mode=import.meta.env.VITE_DATA_MODE||'mock';
if(!['mock','api'].includes(mode)) throw new Error('VITE_DATA_MODE는 mock 또는 api여야 합니다.');
const cacheMode=import.meta.env.VITE_CACHE_MODE||'off';
if(!['off','memory'].includes(cacheMode)) throw new Error('VITE_CACHE_MODE는 off 또는 memory여야 합니다.');
export const isMock=mode==='mock';
const reader=createReader({mock:isMock,base:import.meta.env.VITE_API_BASE||'/api',memory:cacheMode==='memory',trace:import.meta.env.VITE_TRACE_ENABLED==='true',
  fetcher:(...args)=>fetch(...args),now:()=>performance.now(),id:newId,actionId:currentActionId,attach:attachRead,
  emit:e=>record(e.cached?'client_cache_hit':'fetch_json_ms',e.cached?1:e.duration,e.cached?'count':'ms',{
    endpoint:e.endpoint,status:e.status,outcome:e.outcome,trace_id:e.traceId,action_id:e.actionId,cached:e.cached,trace_sent:e.trace_sent,body_bytes:e.bytes
  })});
export const clearCache=()=>reader.clear();
export const getHome=(date:string,signal:AbortSignal)=>reader.request(`/home?briefing_date=${encodeURIComponent(date)}&top_limit=5&category_limit=100&ready_only=true`,raw=>{const home=parseHome(raw);if(home.feed_date&&home.feed_date!==date)throw new Error('요청한 날짜와 API 응답 날짜가 다릅니다.');return home;},signal);
export const getPage=(id:number,signal:AbortSignal)=>reader.request(`/topics/${id}/page`,raw=>{const page=parsePage(raw);if(page.topic.topic_id!==id)throw new Error('요청한 이슈와 API 응답 이슈가 다릅니다.');return page;},signal);
export async function checkBackend(signal:AbortSignal){
  if(isMock) throw new Error('API 모드에서 연결을 확인할 수 있습니다.');
  const result=await reader.request('/health',raw=>{
    const x=raw as {status?:string;version?:string};
    if(x?.status!=='ok'||typeof x.version!=='string') throw new Error('API health 응답 형식이 다릅니다.');
    return {status:x.status,version:x.version};
  },signal,true);
  setBackendVersion(result.version); return result;
}
