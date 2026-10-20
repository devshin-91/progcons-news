export type ReadRef = { trace_id: string; operation: string; duration_ms: number; cached: boolean; trace_sent: boolean };
export type Action = { id: string; name: string; start: number; reads: ReadRef[] };
export function createActionTracker(id:()=>string, now:()=>number) {
  let current: Action | undefined;
  return {
    start(name:string) { const previous=current; current={id:id(),name,start:now(),reads:[]};return {previous,current}; },
    snapshot() { return current; },
    attach(actionId:string|undefined, read:ReadRef) {
      if(actionId && current?.id===actionId && current.reads.length<32) current.reads.push(read);
    },
    finish(expectedId:string) {
      if(current?.id!==expectedId) return undefined;
      const result=current;current=undefined;return result;
    }
  };
}
