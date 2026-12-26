import { CircleCheck, Star } from "lucide-react";
import { useEffect, useState, type ComponentPropsWithoutRef } from "react";

import type { GroupChild, StyleGroup } from "./api";

// 自动组的 g1、g2 会随分析结果重新编号。按层级和成员识别，避免把标记留给别的组。
export function styleGroupKey(group: StyleGroup | GroupChild): string {
  if (group.id.startsWith("cg_")) return group.id;
  return `${"variant" in group ? "variant" : "style"}:${[...group.image_ids].sort().join(",")}`;
}

function readMarks(key: string): Set<string> {
  try {
    const data: unknown = JSON.parse(window.localStorage.getItem(key) ?? "[]");
    if (Array.isArray(data)) return new Set(data.filter((item) => typeof item === "string"));
  } catch {
    // 浏览器禁用存储或旧数据损坏时仍可使用列表。
  }
  return new Set();
}

/** 标记是工作区内的个人记录，独立于配方版本、草稿和自定义分组的 revision。 */
export function useItemMarks(workspaceId?: string) {
  const key = `promptatelier.style-lab.marks/v1/${workspaceId}`;
  const [state, setState] = useState(() => ({ key, values: readMarks(key), failed: false }));
  if (state.key !== key) setState({ key, values: readMarks(key), failed: false });

  useEffect(() => {
    function sync(event: StorageEvent) {
      if (event.key === key || event.key === null) setState({ key, values: readMarks(key), failed: false });
    }
    window.addEventListener("storage", sync);
    return () => window.removeEventListener("storage", sync);
  }, [key]);

  function toggle(id: string) {
    const values = state.failed ? new Set(state.values) : readMarks(key);
    if (state.values.has(id)) values.delete(id);
    else values.add(id);
    try {
      if (values.size) window.localStorage.setItem(key, JSON.stringify([...values]));
      else window.localStorage.removeItem(key);
      setState({ key, values, failed: false });
    } catch {
      setState({ key, values, failed: true });
    }
  }

  return workspaceId ? { values: state.values, toggle, failed: state.failed } : null;
}

type MarkProps = {
  marks: ReturnType<typeof useItemMarks>;
  itemKey: string;
  label: string;
};

export function ItemMarks({ marks, itemKey, label, showText }: MarkProps & { showText?: boolean }) {
  if (!marks) return null;
  const favorite = marks.values.has(`favorite:${itemKey}`);
  const adopted = marks.values.has(`adopted:${itemKey}`);
  return (
    <span className={`sl-item-marks${showText ? " labeled" : ""}`}>
      <button
        aria-label={`收藏${label}`}
        aria-pressed={favorite}
        className="sl-favorite"
        onClick={() => marks.toggle(`favorite:${itemKey}`)}
        title={favorite ? "已收藏，点击取消收藏" : "收藏"}
        type="button"
      >
        <Star aria-hidden="true" fill={favorite ? "currentColor" : "none"} size={15} />
        {showText && (favorite ? "已收藏" : "收藏")}
      </button>
      <button
        aria-label={`标记${label}为已采用`}
        aria-pressed={adopted}
        className="sl-adopted"
        onClick={() => marks.toggle(`adopted:${itemKey}`)}
        title={adopted ? "已采用，点击取消采用标记" : "标记为已采用"}
        type="button"
      >
        <CircleCheck aria-hidden="true" size={16} />
        {showText && (adopted ? "已采用" : "采用")}
      </button>
    </span>
  );
}

/** 行和标记是独立按钮，点标记不会跳转或改变当前筛选。 */
export function MarkableRow({ marks, itemKey, label, ...props }: MarkProps & ComponentPropsWithoutRef<"button">) {
  const row = <button type="button" {...props} />;
  if (!marks) return row;
  return (
    <div className="sl-markable-row">
      {row}
      <ItemMarks marks={marks} itemKey={itemKey} label={label} />
    </div>
  );
}
