import { useEffect, useRef, useState } from "react";
import type { ExperimentPage, ExperimentPageRequest } from "../types";

type Props = {
  page: ExperimentPage;
  busy: boolean;
  onPage: (page: ExperimentPageRequest) => void;
};

export function ExperimentPager({ page, busy, onPage }: Props) {
  const { total, caseCount, limit, query, offset } = page;
  const current = Math.floor(offset / limit) + 1;
  const pages = Math.max(1, Math.ceil(total / limit));
  const [search, setSearch] = useState(query);
  const [number, setNumber] = useState(String(current));
  const request = useRef(onPage);
  useEffect(() => { request.current = onPage; }, [onPage]);
  useEffect(() => { setNumber(String(current)); }, [current]);
  useEffect(() => {
    if (search.trim() === query) return;
    const timer = window.setTimeout(() => {
      request.current({ query: search.trim(), offset: 0, limit });
    }, 300);
    return () => window.clearTimeout(timer);
  }, [search, limit, query]);

  function go(n: number) {
    const target = Math.max(1, Math.min(n || current, pages));
    setNumber(String(target));
    if (target !== current) onPage({ query, offset: (target - 1) * limit, limit });
  }
  return (
    <div className="cv2-view-bar" aria-label="实验分页" aria-busy={busy}>
      <div className="cv2-view-bar-group">
        <input type="search" className="cv2-input compact" placeholder="搜索底图 / 角色 / Seed..."
          value={search} onChange={e => setSearch(e.target.value)} aria-label="搜索全部底图" />
        <span className="cv2-hint">{query ? `匹配 ${total} / ${caseCount} 行` : `共 ${caseCount} 行`}</span>
        {busy && <span className="cv2-hint">加载中…</span>}
      </div>
      <form className="cv2-view-bar-group" onSubmit={e => { e.preventDefault(); go(Number(number)); }}>
        <select className="cv2-input compact" value={limit} disabled={busy} aria-label="每页行数"
          onChange={e => onPage({ query, offset: 0, limit: Number(e.target.value) })}>
          {[20, 50, 100].map(n => <option value={n} key={n}>每页 {n} 行</option>)}
        </select>
        <button className="cv2-btn secondary compact" type="button" disabled={busy || current <= 1}
          onClick={() => go(current - 1)}>上一页</button>
        <input className="cv2-input compact" style={{ width: 65 }} type="number" aria-label="跳转页码"
          min={1} max={pages} value={number} onChange={e => setNumber(e.target.value)} disabled={busy} />
        <span>/ {pages} 页</span>
        <button className="cv2-btn secondary compact" type="button" disabled={busy || current >= pages}
          onClick={() => go(current + 1)}>下一页</button>
      </form>
    </div>
  );
}
