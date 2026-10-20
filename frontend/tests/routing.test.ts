import {test} from 'node:test';
import assert from 'node:assert/strict';
import {readRoute,routeQuery,resolveSlot,validDay} from '../src/routing.ts';
import type {Home} from '../src/types.ts';
const today='2026-10-17';
test('completed backend menu/date/topic/theme links preserve screen state',()=>{
 const r=readRoute('?menu=society&date=2026-10-10&topic=56&slot=evening&theme=dark',today,false);
 assert.deepEqual(r,{category:'society',date:'2026-10-10',datePinned:true,topic:56,slot:'evening',theme:'dark'});
 assert.deepEqual(readRoute(routeQuery(r),today,false),r);
});
test('legacy category accepted, emitted URL uses canonical menu',()=>{
 const r=readRoute('?category=economy',today,false);
 assert.equal(r.category,'economy');assert.ok(routeQuery(r).includes('menu=economy'));assert.ok(!routeQuery(r).includes('category='));
});
test('invalid and future dates fall back to unpinned Seoul today',()=>{
 for(const day of ['2026-02-30','2026-13-01','2026-10-18','bad']) {
  const r=readRoute(`?date=${day}`,today,false);assert.equal(r.date,today);assert.equal(r.datePinned,false);
 }
 assert.equal(validDay('2024-02-29'),true);assert.equal(validDay('2026-02-29'),false);
});
test('missing date stays implicit, explicit historical date stays pinned',()=>{
 assert.ok(!routeQuery(readRoute('',today,false)).includes('date='));
 assert.ok(routeQuery(readRoute('?date=2026-10-10',today,false)).includes('date=2026-10-10'));
});
test('invalid topic and theme do not propagate; mock day fixed',()=>{
 assert.equal(readRoute('?topic=9007199254740993&theme=wrong',today,false).topic,undefined);
 assert.equal(readRoute('?topic=0',today,false).topic,undefined);
 assert.equal(readRoute('?theme=dark',today,false).theme,'dark');
 assert.equal(readRoute('?date=2026-10-10',today,true).date,'2026-09-20');
});
test('default slot follows latest available, not hardcoded morning or future edition',()=>{
 const home:Home={top_issues:[],categories:{},briefings:{
  dawn:{opens_at:'2026-10-10T00:00:00+09:00',available:true},morning:{opens_at:'2026-10-10T06:00:00+09:00',available:false},
  afternoon:{opens_at:'2026-10-10T12:00:00+09:00',available:true},evening:{opens_at:'2026-10-10T18:00:00+09:00',available:false,status:'scheduled'}
 }};
 assert.equal(resolveSlot(home,'','top',Date.parse('2026-10-10T15:00:00+09:00')),'afternoon');
 assert.equal(resolveSlot(home,'','society',Date.parse('2026-10-10T10:00:00+09:00')),'morning');
 assert.equal(resolveSlot(home,'dawn','top'),'dawn');
});

test('A/B run label survives menu and history URL roundtrip',()=>{
 const r=readRoute('?menu=society&date=2026-10-10&ab_run=B1',today,false);
 assert.equal(r.run,'B1');assert.equal(readRoute(routeQuery(r),today,false).run,'B1');
});
test('invalid metric run labels are not propagated',()=>{
 assert.equal(readRoute('?ab_run=bad%20label',today,false).run,undefined);
});
