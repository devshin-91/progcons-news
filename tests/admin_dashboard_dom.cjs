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
  querySelectorAll(selector){const matches=[];for(const n of this.children){if(selector==='pre'&&n.tagName==='pre'||selector==='details[data-key]'&&n.tagName==='details'&&n.dataset.key)matches.push(n);matches.push(...n.querySelectorAll(selector))}return matches}
  querySelector(selector){return this.querySelectorAll(selector)[0]||null}
  addEventListener(type, callback){this.listeners[type]=callback}
  focus(){this.document.activeElement=this}
}
const doc={hidden:false,listeners:{},addEventListener(type,callback){this.listeners[type]=callback},createElement(tag){return new Element(tag,this)},createDocumentFragment(){return new Element('fragment',this)},getElementById(id){return ids[id]}};
const root=new Element('root',doc),ids={};
for(const id of ['cycles','error','refresh','auto','updated']){ids[id]=new Element('div',doc);root.append(ids[id])}
ids.auto.checked=true;doc.activeElement=ids.refresh;
let fetchCount=0,fail=false,hang=false,revision=0,stopped=false;
const data=()=>({cycles:[{cycle_id:1,window_key:'18:00–21:00',status:stopped?'interrupted':'running',phase:stopped?'stopped':'listening',agents:[{category:'international',label:'국제',status:stopped?'interrupted':'running',phase:stopped?'stopped':'collection',report:{events:Array.from({length:50},(_,i)=>({i,revision}))}}],report:{revision}}]});
const intervals=[],timeouts=new Map(),win={scrollX:0,scrollY:460,listeners:{},addEventListener(type,callback){this.listeners[type]=callback},scrollTo(x,y){this.scrollX=x;this.scrollY=y}};
const context={document:doc,window:win,location:{pathname:'/admin'},Intl,Date,Map,console,AbortController,
  fetch:async(_path,options)=>{fetchCount++;if(fail)throw new Error('offline');if(hang)return new Promise((_resolve,reject)=>options.signal.addEventListener('abort',()=>reject(Object.assign(new Error('aborted'),{name:'AbortError'}))));return {ok:true,json:async()=>data()}},
  setTimeout(fn,ms){const key=Symbol();timeouts.set(key,{fn,ms});return key},clearTimeout(key){timeouts.delete(key)},
  setInterval(fn,ms){intervals.push({fn,ms})}};
vm.createContext(context);const page=fs.readFileSync(process.argv[2],'utf8');
vm.runInContext(page.match(/<script>([\s\S]*?)<\/script>/)[1],context);
const flush=()=>new Promise(resolve=>setImmediate(resolve));
(async()=>{
 await flush();assert.equal(intervals[0].ms,60000);assert.equal(fetchCount,1);
 const get=(key)=>ids.cycles.querySelectorAll('details[data-key]').find(n=>n.dataset.key===key);
 const agent=get('agent-1-international'),manager=get('manager-1');
 agent.open=manager.open=true;agent.querySelector('pre').scrollTop=180;agent.firstChild.focus();
 revision++;await context.refresh();
 assert.equal(get('agent-1-international'),agent);assert.equal(get('manager-1'),manager);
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
 console.log('dashboard state preservation passed');
})().catch(e=>{console.error(e);process.exitCode=1});
