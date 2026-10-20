"""Read-only operations dashboard protected by the password in .env."""
from __future__ import annotations

import base64
import secrets

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import HTMLResponse
from fastapi.security import HTTPBasic, HTTPBasicCredentials

PAGE = r"""<!doctype html><html lang="ko"><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>ProgCons Manager</title><style>
body{font:15px system-ui,sans-serif;background:#f1f5f9;color:#0f172a;margin:0}
main{max-width:1150px;margin:auto;padding:32px 20px}h1{margin:0 0 12px}
.grid{display:grid;grid-template-columns:repeat(auto-fit,minmax(280px,1fr));gap:12px}
article,section{background:white;border:1px solid #cbd5e1;border-radius:10px;padding:16px;margin:12px 0}
.status{font-weight:700;color:#2563eb}pre{white-space:pre-wrap;overflow-wrap:anywhere;font-size:12px;max-height:480px;overflow:auto}
summary{cursor:pointer}small{color:#475569}.error{color:#b91c1c}
</style><main><h1>Manager 대시보드</h1><small>보고서 60초 · 실행 중 상태 5초마다 갱신 · 한국시간</small>
<p><button id="refresh" type="button">지금 갱신</button> <label><input id="auto" type="checkbox" checked>60초 자동 갱신</label> <small id="updated"></small></p>
<p id="error" class="error"></p><div id="cycles"></div></main><script>
const labels={waiting:'대기 중',running:'작업 중',completed:'완료',completed_with_errors:'완료 · 특이사항',
failed:'실패',timeout:'시간초과',interrupted:'중단',deferred:'다음 회차 대기'};
const phases={planning:'이슈 탐색',search:'이슈 탐색',collection:'기사 수집',comments:'댓글 수집',
discovery:'이슈 탐지',waiting_for_family_registration:'분야 간 중복 확인 대기',waiting_for_turn:'실행 순서 대기',stage_done:'분야 실행 단계 완료',analysis:'분석·게시',
collection_and_discovery:'분야별 수집·탐지',listening:'분야 보고 수신',category_briefing:'Manager 분야 브리핑 편집',main_editing:'Manager 주요 이슈 편집',done:'완료',stopped:'종료',failed:'실패'};
function el(tag,text,cls){const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(cls)n.className=cls;return n}
let reportNodes=new Map(),statusNodes=new Map();let refreshing=false,checking=false,hasRunning=false;
function details(title,data,key){
 const d=reportNodes.get(key)||el('details');d.dataset.key=key;
 if(!d.firstChild)d.append(el('summary',title),el('pre'));
 const pre=d.querySelector('pre'),text=JSON.stringify(data,null,2),top=pre.scrollTop,left=pre.scrollLeft;
 if(pre.textContent!==text)pre.textContent=text;pre.scrollTop=top;pre.scrollLeft=left;return d
}
function stamp(x){if(!x)return '—';return new Intl.DateTimeFormat('ko-KR',{timeZone:'Asia/Seoul',dateStyle:'short',timeStyle:'medium'}).format(new Date(x))}
async function refresh(){if(refreshing)return;refreshing=true;document.getElementById('refresh').disabled=true;
 const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),20000);try{
 const path=location.pathname.replace(/\/$/,'')+'/status';
 const response=await fetch(path,{credentials:'same-origin',cache:'no-store',signal:controller.signal});
 if(!response.ok)throw new Error('상태 조회 실패 ('+response.status+')');const data=await response.json();
 const host=document.getElementById('cycles'),fragment=document.createDocumentFragment();
 const scrollX=window.scrollX,scrollY=window.scrollY,active=document.activeElement;
 reportNodes=new Map([...host.querySelectorAll('details[data-key]')].map(d=>[d.dataset.key,d]));
 document.getElementById('error').textContent='';
 if(!data.cycles.length)fragment.append(el('p','아직 실행 기록이 없습니다.'));
 hasRunning=data.cycles.some(c=>c.status==='running');statusNodes=new Map();
 for(const cycle of data.cycles){const section=el('section');
 const heading=el('h2','작업 #'+cycle.cycle_id+' · '+(labels[cycle.status]||cycle.status));
 const phase=el('p','구간: '+cycle.window_key+' · 단계: '+(phases[cycle.phase]||cycle.phase));
 statusNodes.set('cycle-'+cycle.cycle_id,{heading,phase,window:cycle.window_key});
 section.append(heading,phase,
 el('p','시작 '+stamp(cycle.started_at)+' · 완료 '+stamp(cycle.finished_at)+' · 주요 이슈 공개 '+stamp(cycle.main_visible_at)));
 const grid=el('div',undefined,'grid');for(const a of cycle.agents){const card=el('article');
 const state=el('p',labels[a.status]||a.status,'status'),phase=el('p',phases[a.phase]||a.phase),updated=el('small','최근 상태 '+stamp(a.updated_at));
 statusNodes.set('agent-'+cycle.cycle_id+'-'+a.category,{state,phase,updated});
 card.append(el('h3',a.label),state,phase,updated,details('Agent 보고서',a.report,'agent-'+cycle.cycle_id+'-'+a.category));grid.append(card)}
 section.append(grid,details('Manager 보고서·오류·완료 보고',cycle.report,'manager-'+cycle.cycle_id));fragment.append(section)}
 host.replaceChildren(fragment);if(active&&active.isConnected)active.focus({preventScroll:true});window.scrollTo(scrollX,scrollY);
 document.getElementById('updated').textContent='갱신 '+stamp(new Date().toISOString());
 }catch(e){document.getElementById('error').textContent=e.name==='AbortError'?'상태 조회 시간이 초과되었습니다. 다음 자동 갱신에서 다시 확인합니다.':e.message}
 finally{clearTimeout(timeout);refreshing=false;document.getElementById('refresh').disabled=false}}
document.getElementById('refresh').addEventListener('click',refresh);
function autoRefresh(){if(document.getElementById('auto').checked&&!document.hidden)return refresh()}
async function heartbeat(){if(!hasRunning||checking||refreshing||document.hidden||!document.getElementById('auto').checked)return;
 checking=true;const controller=new AbortController(),timeout=setTimeout(()=>controller.abort(),4000);try{
 const response=await fetch(location.pathname.replace(/\/$/,'')+'/heartbeat',{credentials:'same-origin',cache:'no-store',signal:controller.signal});
 if(!response.ok)return;const data=await response.json();hasRunning=data.cycles.some(c=>c.status==='running');
 for(const c of data.cycles){const n=statusNodes.get('cycle-'+c.cycle_id);if(n){n.heading.textContent='작업 #'+c.cycle_id+' · '+(labels[c.status]||c.status);n.phase.textContent='구간: '+n.window+' · 단계: '+(phases[c.phase]||c.phase)}
 for(const a of c.agents){const n=statusNodes.get('agent-'+c.cycle_id+'-'+a.category);if(n){n.state.textContent=labels[a.status]||a.status;n.phase.textContent=phases[a.phase]||a.phase;n.updated.textContent='최근 상태 '+stamp(a.updated_at)}}}
 }catch(e){/* A failed heartbeat keeps reports and retries on the next timer. */}finally{clearTimeout(timeout);checking=false}}
document.addEventListener('visibilitychange',autoRefresh);
window.addEventListener('online',autoRefresh);
document.getElementById('auto').addEventListener('change',autoRefresh);
refresh();setInterval(autoRefresh,60000);setInterval(heartbeat,5000);
</script></html>"""


class Utf8Basic(HTTPBasic):
    async def __call__(self, request: Request) -> HTTPBasicCredentials | None:
        scheme, _, encoded = request.headers.get("authorization", "").partition(" ")
        if scheme.lower() != "basic":
            return None
        try:
            decoded = base64.b64decode(encoded, validate=True).decode("utf-8")
            username, separator, password = decoded.partition(":")
            if not separator:
                raise ValueError("Missing password separator")
        except (ValueError, UnicodeError) as exc:
            raise HTTPException(401, "운영자 인증 형식이 올바르지 않습니다.", headers={
                "WWW-Authenticate": 'Basic realm="ProgCons Admin", charset="UTF-8"'}) from exc
        return HTTPBasicCredentials(username=username, password=password)


def admin_router(settings, factory):
    router = APIRouter()
    security = Utf8Basic(auto_error=False)
    credentials_dependency = Depends(security)

    def authenticate(credentials: HTTPBasicCredentials | None = credentials_dependency):
        if not settings.admin_password:
            raise HTTPException(503, "ADMIN_PASSWORD를 설정해야 운영자 페이지를 사용할 수 있습니다.")
        valid = credentials is not None and secrets.compare_digest(
            credentials.username.encode("utf-8"), b"admin") and secrets.compare_digest(
            credentials.password.encode("utf-8"), settings.admin_password.encode("utf-8"))
        if not valid:
            raise HTTPException(401, "운영자 인증이 필요합니다.", headers={"WWW-Authenticate": 'Basic realm="ProgCons Admin", charset="UTF-8"'})

    @router.get("/admin", response_class=HTMLResponse, include_in_schema=False,
                dependencies=[Depends(authenticate)])
    def dashboard():
        return HTMLResponse(PAGE, headers={"Cache-Control": "no-store",
            "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY"})

    @router.get("/admin/status", include_in_schema=False, dependencies=[Depends(authenticate)])
    def status():
        from fastapi.encoders import jsonable_encoder
        from fastapi.responses import JSONResponse

        from .category_agents import manager_dashboard
        return JSONResponse(jsonable_encoder(manager_dashboard(factory)), headers={"Cache-Control": "no-store"})

    @router.get("/admin/heartbeat", include_in_schema=False, dependencies=[Depends(authenticate)])
    def heartbeat():
        from fastapi.encoders import jsonable_encoder
        from fastapi.responses import JSONResponse

        from .manager_runtime import manager_heartbeat
        return JSONResponse(jsonable_encoder(manager_heartbeat(factory)), headers={"Cache-Control": "no-store"})

    return router
