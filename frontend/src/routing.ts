import { CATEGORIES, SLOTS, type Home } from './types.ts';
export type Route = { date: string; datePinned: boolean; topic?: number; category: string; slot: string; theme: 'light'|'dark'; run?: string };
export function validDay(value: string): boolean {
  if(!/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const parsed = new Date(`${value}T00:00:00Z`);
  return Number.isFinite(+parsed) && parsed.toISOString().slice(0,10) === value;
}
export function readRoute(search: string, today: string, mock: boolean, preferredTheme = 'light'): Route {
  const q = new URLSearchParams(search); const requested = q.get('date') || '';
  const pinned = validDay(requested) && requested <= today;
  const category = q.get('menu') || q.get('category') || 'top';
  const raw = q.get('topic') || ''; const id = /^\d+$/.test(raw) ? Number(raw) : 0;
  const theme = q.get('theme') || preferredTheme;
  return { date: mock ? '2026-09-20' : pinned ? requested : today, datePinned: mock || pinned,
    topic: Number.isSafeInteger(id) && id > 0 ? id : undefined,
    category: CATEGORIES[category] ? category : 'top', slot: SLOTS[q.get('slot')||''] ? q.get('slot')! : '', theme: theme==='dark'?'dark':'light', ...(q.get('ab_run')&&/^[A-Za-z0-9._-]{1,64}$/.test(q.get('ab_run')!)?{run:q.get('ab_run')!}:{}) };
}
export function routeQuery(route: Route): string {
  const q = new URLSearchParams({menu:route.category,theme:route.theme});
  if(route.run) q.set('ab_run',route.run);
  if(route.datePinned) q.set('date',route.date);
  if(route.slot) q.set('slot',route.slot);
  if(route.topic) q.set('topic',String(route.topic));
  return `?${q}`;
}
export function resolveSlot(home: Home, slot: string, menu: string, now = Date.now()): string {
  const editions = home.briefings;
  if(!editions) return slot || 'morning';
  if(slot && editions[slot]) return slot;
  const keys = Object.keys(SLOTS).filter(key=>!!editions[key]);
  const opened = keys.filter(key=>editions[key].opens_at && Date.parse(editions[key].opens_at!)<=now);
  const available = menu==='top' ? keys.filter(key=>editions[key].available) : opened;
  const choices = available.length ? available : opened;
  return choices.sort((a,b)=>Date.parse(editions[b].opens_at||'')-Date.parse(editions[a].opens_at||''))[0] || 'dawn';
}
