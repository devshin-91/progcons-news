export type Issue = { topic_id: number; label: string; category: string; brief?: string; published_at?: string; article_count?: number; publisher_count?: number; comment_count?: number; keywords?: string[] };
export type Edition = { top_issues?: Issue[]; summary?: string; status?: string; available?: boolean; updated_at?: string; opens_at?: string; delayed?: boolean; partial?: boolean };
export type Home = { feed_date?: string; updated_at?: string; top_issues: Issue[]; categories: Record<string, Issue[]>; all_categories?: Record<string, Issue[]>; briefings?: Record<string, Edition>; category_has_more?: Record<string, boolean>; category_briefings?: Record<string, { summary?: string; updated_at?: string }> };
export type Claim = { claim: string; explanation?: string; evidence_ids?: string[] };
export type Keyword = { keyword: string; orientation: string; impact_score: number; frequency?: number };
export type Opinion = { status?: string; framing?: { neutral_claims?: Claim[]; progressive_claims?: Claim[]; conservative_claims?: Claim[]; unmapped_claims?: Claim[]; comparison_summary?: string; limitations?: string[] }; citations?: { evidence_id: string; publisher?: string; url?: string }[]; warnings?: string[]; comment_orientation_counts?: Record<string, number>; comment_exclusion_counts?: Record<string, number>; comment_analysis_count?: number; keyword_impacts?: Keyword[]; keyword_relations?: { source: string; target: string; orientation: string; weight: number }[] };
export type Page = { topic: Issue & { articles?: { article_id: number; publisher: string; title: string; url?: string; published_at?: string; comment_count?: number }[] }; opinion?: Opinion | null };
export const CATEGORIES: Record<string, string> = { politics: '정치', international: '국제', society: '사회', economy: '경제', culture: '문화', sports: '스포츠', tech_science: 'IT·과학' };
export const GROUPS: Record<string, string> = { progressive: '진보적 관점', conservative: '보수적 관점', neutral: '중립', mixed: '혼합', unclear: '판단 유보' };
export const SLOTS: Record<string, string> = { dawn: '새벽', morning: '아침', afternoon: '오후', evening: '저녁' };
export function safeUrl(value?: string): string | undefined { try { const u = new URL(value || ''); return ['http:', 'https:'].includes(u.protocol) ? u.href : undefined; } catch { return undefined; } }
export function parseHome(raw: unknown): Home {
  const x = raw as Home;
  if (!x || typeof x !== 'object' || !Array.isArray(x.top_issues) || !x.categories || typeof x.categories !== 'object') throw new Error('홈 API 응답 형식이 다릅니다. API 계약을 확인하세요.');
  return x;
}
export function parsePage(raw: unknown): Page {
  const x = raw as Page;
  if (!x?.topic || !Number.isInteger(x.topic.topic_id) || typeof x.topic.label !== 'string') throw new Error('상세 API 응답 형식이 다릅니다.');
  return x;
}
export function selectIssues(home: Home, category: string, slot: string): Issue[] {
  if (category === 'top') return home.briefings ? home.briefings[slot]?.top_issues || [] : home.top_issues;
  return (home.all_categories || home.categories)[category] || [];
}
