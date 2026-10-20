import { useLayoutEffect, useState } from 'react';
import { rendered, startAction } from '../metrics';
import { GROUPS, type Opinion } from '../types';
export default function Keywords({ opinion }: { opinion: Opinion }) {
  const [view, setView] = useState('cloud'); const [group, setGroup] = useState('all');
  useLayoutEffect(()=>rendered(),[view,group,opinion]);
  const rows = (opinion.keyword_impacts || []).filter(k => group === 'all' || k.orientation === group).sort((a,b) => b.impact_score-a.impact_score).slice(0, 30);
  const nodes = rows.map((k,i) => ({ ...k, x: 350 + 255 * Math.cos(i * 2 * Math.PI / rows.length), y: 210 + 155 * Math.sin(i * 2 * Math.PI / rows.length) }));
  return <section className="panel" data-testid="keywords"><div className="section-title"><h2>댓글의 핵심 키워드</h2><div className="controls"><button aria-pressed={view==='cloud'} onClick={() => { if(view!=='cloud'){ startAction('keyword_cloud'); setView('cloud'); } }}>워드클라우드</button><button aria-pressed={view==='graph'} onClick={() => { if(view!=='graph'){ startAction('keyword_graph'); setView('graph'); } }}>관계 그래프</button><select aria-label="키워드 관점" value={group} onChange={e=>{ startAction('keyword_filter'); setGroup(e.target.value); }}><option value="all">전체 관점</option>{Object.entries(GROUPS).map(([key,label])=><option key={key} value={key}>{label}</option>)}</select></div></div>
    {!rows.length ? <p>저장된 키워드가 없습니다.</p> : view==='cloud' ? <div className="cloud" data-progcons-visual-mode="cloud">{rows.map((k,i)=><span key={i} className={k.orientation} style={{fontSize: `${16+Math.max(0,Math.min(1,k.impact_score))*22}px`}} title={`빈도 ${k.frequency ?? '미제공'} · 임팩트 ${k.impact_score.toFixed(2)}`}>{k.keyword}</span>)}</div> : <svg data-progcons-visual-mode="graph" className="graph" viewBox="0 0 700 420" role="img" aria-label="관점별 키워드 동시출현 관계. 아래에 관계 목록 제공">
    {(opinion.keyword_relations||[]).map((r,i)=>{ const a=nodes.find(n=>n.keyword===r.source&&n.orientation===r.orientation);const b=nodes.find(n=>n.keyword===r.target&&n.orientation===r.orientation);return a&&b?<line key={i} x1={a.x} y1={a.y} x2={b.x} y2={b.y} stroke="currentColor" strokeOpacity=".18" strokeWidth={1+Math.max(0,Math.min(1,r.weight))*4}/>:null; })}
    {nodes.map((n,i)=><g key={i} className={n.orientation}><circle cx={n.x} cy={n.y} r={8+Math.max(0,Math.min(1,n.impact_score))*14} fill="currentColor" opacity=".25"/><text x={n.x} y={n.y-23} textAnchor="middle" fill="currentColor" fontSize="12">{n.keyword}</text><title>{n.keyword}: {n.impact_score.toFixed(2)}</title></g>)}</svg>}
    <p className="muted">상위 30개 · 색상은 관점, 크기는 임팩트 점수입니다. 관계는 단어의 동시출현이며 인과관계가 아닙니다.</p>
    {view==='graph'&&<details><summary>관계 목록</summary><ul>{(opinion.keyword_relations||[]).filter(r=>group==='all'||r.orientation===group).map((r,i)=><li key={i}>{r.source} ↔ {r.target} · {GROUPS[r.orientation]||r.orientation} · {r.weight.toFixed(2)}</li>)}</ul></details>}
  </section>;
}
