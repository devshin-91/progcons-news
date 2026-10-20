import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { parseHome, parsePage, safeUrl, selectIssues } from '../src/types.ts';
const home = parseHome(JSON.parse(readFileSync(new URL('../public/fixtures/home.json', import.meta.url), 'utf8')));
test('current project fictional home contract and every detail payload', () => {
  for (const issue of home.top_issues) {
    const page = parsePage(JSON.parse(readFileSync(new URL(`../public/fixtures/topic-${issue.topic_id}.json`, import.meta.url), 'utf8')));
    assert.equal(page.topic.topic_id, issue.topic_id);
    assert.ok(page.opinion?.framing);
  }
});
test('category uses all_categories before limited legacy list', () => {
  const result = selectIssues({...home, all_categories: { society: [] }}, 'society', 'morning');
  assert.deepEqual(result, []);
});
test('scheduled/empty slot never leaks root top issues', () => {
  assert.deepEqual(selectIssues({...home, briefings: {morning: {status:'scheduled',top_issues:[]}}},'top','morning'),[]);
  assert.deepEqual(selectIssues({...home, briefings: {}},'top','evening'),[]);
});
test('legacy fictional home supports top list without slots', () => {
  assert.deepEqual(selectIssues(home, 'top', 'morning'), home.top_issues);
});
test('unsafe external links blocked', () => {
  for (const value of ['javascript:alert(1)', 'data:text/html,test', '//example.com', 'file:///tmp/test', '']) assert.equal(safeUrl(value),undefined);
  assert.equal(safeUrl('https://example.com/story'), 'https://example.com/story');
});
test('malformed API response rejected and absent opinion allowed', () => {
  assert.throws(()=>parseHome({})); assert.throws(()=>parsePage({topic:{topic_id:'1'}}));
  assert.equal(parsePage({topic:{topic_id:1,label:'이슈'},opinion:null}).opinion,null);
});
