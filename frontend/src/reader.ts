// Pure transport: no React, no Vite globals, so race/cache/error cases can be tested.
import type { ReadRef } from './actionTracker.ts';
export type ReadEvent = { endpoint:string; status:number; outcome:string; traceId:string; actionId?:string; duration:number; cached:boolean; trace_sent:boolean; bytes?:number };
export type ReaderOptions = { mock:boolean; base:string; memory:boolean; trace:boolean; timeoutMs?:number;
  fetcher:typeof fetch; now:()=>number; id:()=>string; actionId:()=>string|undefined;
  emit:(event:ReadEvent)=>void; attach:(actionId:string|undefined,read:ReadRef)=>void };
export function createReader(options:ReaderOptions) {
  const cache=new Map<string,{at:number;data:unknown}>();
  return {
    clear(){cache.clear();},
    async request<T>(path:string, parse:(raw:unknown)=>T, signal:AbortSignal, bypass=false):Promise<T> {
      if(signal.aborted) throw signal.reason || new DOMException('Aborted','AbortError');
      const endpoint=path.split('?')[0]; const actionId=options.actionId();const traceId=options.id();const began=options.now();
      const operation=endpoint==='/home'?'home':endpoint.endsWith('/page')?'topic_page':'health';
      const traced=options.trace&&!options.mock&&operation!=='health';
      const cached=!bypass&&options.memory?cache.get(path):undefined;
      if(cached && options.now()-cached.at<30000){
        const data=parse(cached.data);
        options.emit({endpoint,status:200,outcome:'success',traceId,actionId,duration:options.now()-began,cached:true,trace_sent:false});
        options.attach(actionId,{trace_id:traceId,operation,duration_ms:options.now()-began,cached:true,trace_sent:false});
        return data;
      }
      const url=options.mock ? endpoint==='/home'?'/fixtures/home.json':`/fixtures/topic-${path.split('/')[2]}.json` : options.base.replace(/\/$/,'')+path;
      let status=0;
      try {
        const combined=AbortSignal.any([signal,AbortSignal.timeout(options.timeoutMs??15000)]);
        const response=await options.fetcher(url,{signal:combined,method:'GET',cache:'no-store',headers:traced?{'X-Progcons-Read-Trace':traceId}:{}});
        status=response.status;
        if(!response.ok) throw new Error(status===404?'선택한 날짜 또는 이슈를 찾을 수 없습니다.':`조회 실패 (HTTP ${status})`);
        const text=await response.text();
        if(combined.aborted) throw combined.reason;
        // Validate before recording success or caching. Malformed HTTP 200 is a failure.
        const raw:unknown=JSON.parse(text); const data=parse(raw);
        const duration=options.now()-began;
        options.emit({endpoint,status,outcome:'success',traceId,actionId,duration,cached:false,trace_sent:traced,bytes:new TextEncoder().encode(text).byteLength});
        options.attach(actionId,{trace_id:traceId,operation,duration_ms:duration,cached:false,trace_sent:traced});
        if(options.memory&&!bypass){if(cache.size>=100)cache.delete(cache.keys().next().value!);cache.set(path,{at:options.now(),data:raw});}
        return data;
      } catch(error) {
        const name=error instanceof Error?error.name:'';
        options.emit({endpoint,status,outcome:signal.aborted?'aborted':name==='TimeoutError'?'timeout':'error',traceId,actionId,duration:options.now()-began,cached:false,trace_sent:traced});
        if(name==='TimeoutError') throw new Error('15초 안에 응답을 받지 못했습니다. 다시 시도하세요.');
        throw error;
      }
    }
  };
}
