import type {Opinion} from '../types';
export function commentAnalysisPending(opinion?:Opinion|null):boolean {
  return opinion?.status==='article_ready';
}
export function CommentStatus() {
  return <section className="panel" role="status"><h2>댓글 반응</h2><p>기사 분석은 완료되었습니다. 댓글 반응은 아직 집계하지 않았으며, 분석을 마치면 분포와 키워드를 표시합니다.</p></section>;
}
