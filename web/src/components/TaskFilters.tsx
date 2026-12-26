import { CalendarDays, Search } from "lucide-react";
import { useState } from "react";
import { BACKGROUND_BATCH_JOB, type BackgroundBatchJob } from "../generation/backgroundRun";

const scopes = [
  ["all", "全部", "显示所有状态的出图任务"],
  ["failed", "有失败", "包含整批失败和部分失败的任务"],
  ["resumable", "可继续", "有剩余项且保留了原始请求的任务，包括停止和中断的任务"],
  ["active", "进行中", "排队中、运行中和正在停止的任务"],
] as const;
type Scope = typeof scopes[number][0];
type Filters = { scope: Scope; text: string; start: string; end: string; sort: "updated" | "newest" | "oldest" };
export const defaultFilters: Filters = { scope: "all", text: "", start: "", end: "", sort: "updated" };
export type TaskPage = {
  jobs: BackgroundBatchJob[];
  contract_id?: string | null;
  counts?: Record<Scope, number>;
  oldest_at?: number | null;
  has_active?: boolean;
};

export function taskQuery(filters: Filters, page: number, size: number, contractId?: string) {
  const query = new URLSearchParams({
    name: BACKGROUND_BATCH_JOB, batch_filter: filters.scope, limit: String(size), offset: String(page * size),
    sort_by: filters.sort === "updated" ? "updated_at" : "created_at",
  });
  if (contractId) query.set("contract_id", contractId);
  if (filters.text.trim()) query.set("q", filters.text.trim());
  if (filters.sort === "oldest") query.set("oldest", "true");
  if (filters.start) query.set("since", String(new Date(filters.start + "T00:00").getTime() / 1000));
  if (filters.end) {
    const nextDay = new Date(filters.end + "T00:00");
    nextDay.setDate(nextDay.getDate() + 1);
    query.set("before", String(nextDay.getTime() / 1000));
  }
  return `/jobs?${query}`;
}

export function TaskFilters({ value, counts, onChange }: {
  value: Filters;
  counts?: TaskPage["counts"];
  onChange(value: Filters): void;
}) {
  const [showDates, setShowDates] = useState(false);
  const hasDates = Boolean(value.start || value.end);
  return (
    <div className="task-filters">
      <div className="task-scopes" role="group" aria-label="任务状态">
        {scopes.map(([scope, label, hint]) => (
          <button type="button" key={scope} title={hint} aria-pressed={scope === value.scope}
            onClick={() => onChange({ ...value, scope })}>
            {label}{counts && <span>{counts[scope]}</span>}
          </button>
        ))}
      </div>
      <div className="task-search-row">
        <label className="task-search">
          <Search size={15} />
          <input type="search" value={value.text} aria-label="搜索出图任务" placeholder="任务名、帧号、Seed、报错或 ID"
            onChange={(event) => onChange({ ...value, text: event.target.value })} />
        </label>
        <button type="button" className="btn-sm" aria-expanded={showDates} aria-pressed={hasDates}
          onClick={() => setShowDates(!showDates)}>
          <CalendarDays size={14} /> {hasDates && !showDates ? `${value.start || "最早"} 至 ${value.end || "今天"}` : "日期"}
        </button>
        <select aria-label="任务排序" value={value.sort}
          onChange={(event) => onChange({ ...value, sort: event.target.value as Filters["sort"] })}>
          <option value="updated">最近更新</option>
          <option value="newest">最新提交</option>
          <option value="oldest">最早提交</option>
        </select>
      </div>
      {showDates && (
        <div className="task-search-row">
          提交日期
          <input type="date" aria-label="开始日期" value={value.start} max={value.end}
            onChange={(event) => onChange({ ...value, start: event.target.value })} />
          至
          <input type="date" aria-label="结束日期" value={value.end} min={value.start}
            onChange={(event) => onChange({ ...value, end: event.target.value })} />
          {hasDates && <button type="button" className="btn-sm btn-ghost" onClick={() => onChange({ ...value, start: "", end: "" })}>清除日期</button>}
        </div>
      )}
    </div>
  );
}
