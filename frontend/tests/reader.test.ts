import {test} from 'node:test';
import assert from 'node:assert/strict';
import {createReader,type ReaderOptions,type ReadEvent} from '../src/reader.ts';
import {parseHome} from '../src/types.ts';
import {createActionTracker} from '../src/actionTracker.ts';
import {newId} from '../src/ids.ts';
const home={top_issues:[],categories:{}};
function setup(overrides:Partial<ReaderOptions>={}){
 const events:ReadEvent[]=[];let clock=0,seq=0,calls=0;
 const tracker=createActionTracker(()=>`action-${++seq}`,()=>clock);tracker.start('open_home');
 const options:ReaderOptions={mock:false,base:'/api',memory:true,trace:true,now:()=>clock,id:()=>`trace-${++seq}`,actionId:()=>tracker.snapshot()?.id,
  attach:(id,read)=>tracker.attach(id,read),emit:e=>events.push(e),fetcher:async()=>{calls++;return new Response(JSON.stringify(home));},...overrides};
 return {reader:createReader(options),events,tracker,calls:()=>calls,advance:(ms:number)=>clock+=ms};
}
test('same-origin GET includes existing backend trace header and joins action',async()=>{
 let observed:RequestInit|undefined;
 const x=setup({base:'http://localhost/api/',fetcher:async(url,init)=>{assert.equal(url,'http://localhost/api/home');observed=init;return new Response(JSON.stringify(home));}});
 await x.reader.request('/home',parseHome,new AbortController().signal);
 assert.equal(observed?.method,'GET');assert.equal(observed?.cache,'no-store');
 assert.equal((observed?.headers as Record<string,string>)['X-Progcons-Read-Trace'],x.events[0].traceId);
 assert.equal(x.tracker.snapshot()?.reads[0].trace_id,x.events[0].traceId);
 assert.equal(x.events[0].actionId,x.tracker.snapshot()?.id);
});
test('memory cache expires and clear/bypass work without clearing server cache',async()=>{
 const x=setup();const signal=new AbortController().signal;
 await x.reader.request('/home',parseHome,signal);await x.reader.request('/home',parseHome,signal);
 assert.equal(x.calls(),1);assert.equal(x.events.at(-1)?.cached,true);
 x.advance(30001);await x.reader.request('/home',parseHome,signal);assert.equal(x.calls(),2);
 await x.reader.request('/home',parseHome,signal,true);assert.equal(x.calls(),3);
 x.reader.clear();await x.reader.request('/home',parseHome,signal);assert.equal(x.calls(),4);
});
test('off mode sends every requested resource read to the common backend',async()=>{
 const x=setup({memory:false});const signal=new AbortController().signal;
 await x.reader.request('/home',parseHome,signal);await x.reader.request('/home',parseHome,signal);assert.equal(x.calls(),2);
});
test('malformed HTTP 200 is failure and never cached as successful data',async()=>{
 let calls=0;const x=setup({fetcher:async()=>{calls++;return new Response('{}');}});
 for(let i=0;i<2;i++)await assert.rejects(x.reader.request('/home',parseHome,new AbortController().signal));
 assert.equal(calls,2);assert.ok(x.events.every(e=>e.outcome==='error'));assert.equal(x.tracker.snapshot()?.reads.length,0);
});
test('HTTP 503 stays an error; API failure never silently becomes demo',async()=>{
 const x=setup({fetcher:async()=>new Response('unavailable',{status:503})});
 await assert.rejects(x.reader.request('/home',parseHome,new AbortController().signal),/HTTP 503/);
 assert.equal(x.events[0].status,503);assert.equal(x.events[0].outcome,'error');
});
test('aborted old request cannot attach its trace to a newer screen action',async()=>{
 let release:((r:Response)=>void)|undefined;
 const x=setup({fetcher:()=>new Promise(resolve=>{release=resolve;})});const controller=new AbortController();
 const request=x.reader.request('/home',parseHome,controller.signal);
 controller.abort();x.tracker.start('new_date');release!(new Response(JSON.stringify(home)));
 await assert.rejects(request);assert.equal(x.events[0].outcome,'aborted');assert.equal(x.tracker.snapshot()?.reads.length,0);
});
test('late completion without cancellation also cannot attach to a newer action',async()=>{
 let release:((r:Response)=>void)|undefined;
 const x=setup({fetcher:()=>new Promise(resolve=>{release=resolve;})});
 const request=x.reader.request('/home',parseHome,new AbortController().signal);x.tracker.start('new_category');release!(new Response(JSON.stringify(home)));
 await request;assert.equal(x.tracker.snapshot()?.reads.length,0);
});
test('a stale scheduled completion cannot consume the new action',()=>{
 const tracker=createActionTracker((()=>{let i=0;return()=>String(++i);})(),()=>0);
 const old=tracker.start('old').current;const next=tracker.start('new').current;
 assert.equal(tracker.finish(old.id),undefined);assert.equal(tracker.finish(next.id)?.name,'new');
});
test('LAN HTTP identifiers do not require crypto.randomUUID or subtle',()=>{
 const fake={getRandomValues<T extends ArrayBufferView|null>(array:T):T{(array as Uint8Array).fill(17);return array;}};
 assert.equal(newId(fake),'11111111111111111111111111111111');assert.match(newId(),/^[a-f0-9]{32}$/);
});
test('timeout is reported separately from user navigation cancellation',async()=>{
 const x=setup({timeoutMs:5,fetcher:async(_url,init)=>new Promise((_resolve,reject)=>{
  init?.signal?.addEventListener('abort',()=>reject(init.signal?.reason),{once:true});
 })});
 // Keep the test alive because AbortSignal.timeout uses an unreferenced timer in Node.
 const keepAlive=setTimeout(()=>{},100);
 try{await assert.rejects(x.reader.request('/home',parseHome,new AbortController().signal),/15초/);}
 finally{clearTimeout(keepAlive);}
 assert.equal(x.events[0].outcome,'timeout');assert.equal(x.tracker.snapshot()?.reads.length,0);
});
test('manual health probe bypasses application cache and does not claim a read trace',async()=>{
 let header:HeadersInit|undefined;let calls=0;
 const x=setup({fetcher:async(_url,init)=>{header=init?.headers;calls++;return new Response('{"status":"ok","version":"0.16.63"}');}});
 const parse=(x:unknown)=>x;
 await x.reader.request('/health',parse,new AbortController().signal,true);
 await x.reader.request('/health',parse,new AbortController().signal,true);
 assert.equal(calls,2);assert.deepEqual(header,{});assert.ok(x.events.every(e=>!e.trace_sent));
});
