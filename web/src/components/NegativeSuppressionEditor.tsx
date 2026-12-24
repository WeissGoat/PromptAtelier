import { Plus, X } from "lucide-react";
import { useState } from "react";

const fields = [
  ["when_any", "正向任一命中", "motion_blur, depth_of_field"],
  ["when_all", "正向全部命中", "running, outdoors"],
  ["unless_any", "命中则跳过", "sharp_focus"],
  ["remove_artist_positive", "移除画风正向词", "no_text"],
  ["remove", "移除负面词", "blur, blurry"],
] as const;

type Rule = { id: string } & Partial<Record<typeof fields[number][0], string[]>>;

function TagList({ tags, label, placeholder, onChange }: {
  tags: string[];
  label: string;
  placeholder: string;
  onChange: (tags: string[]) => void;
}) {
  // 编辑时保留末尾逗号和空格，保存到工作区的始终是完整标签列表。
  const [draft, setDraft] = useState<string | null>(null);
  return (
    <label className="field">
      <span>{label}</span>
      <input
        placeholder={placeholder}
        value={draft ?? tags.join(", ")}
        onBlur={() => setDraft(null)}
        onChange={(event) => {
          const text = event.target.value;
          setDraft(text);
          onChange(text.split(/[,，]/).map((tag) => tag.trim()).filter(Boolean));
        }}
      />
    </label>
  );
}

export function NegativeSuppressionEditor({ rules, onChange }: {
  rules: unknown;
  onChange: (rules: Rule[] | undefined) => void;
}) {
  const items: Rule[] = Array.isArray(rules) ? rules : [];
  function addRule() {
    let n = items.length + 1;
    while (items.some((item) => item.id === `rule_${n}`)) n++;
    onChange([...items, { id: `rule_${n}`, when_any: [], remove: [] }]);
  }

  return (
    <div style={{ gridColumn: "1 / -1", display: "grid", gap: 8, minWidth: 0 }}>
      <small className="field-hint">
        {items.length
          ? "自定义列表会替换项目规则。多个标签用逗号分隔，两种正向条件都填写时需同时满足。"
          : "沿用项目规则。项目未配置时，可在这里添加规则。"}
      </small>
      {items.map((item, index) => {
        const update = (patch: Partial<Rule>) =>
          onChange(items.map((rule, i) => i === index ? { ...rule, ...patch } : rule));
        const duplicate = items.some((other, i) => i !== index && other.id.trim() === item.id.trim());
        return (
          <div key={index} className="behavior-section">
            <div className="inline-input-row">
              <input
                aria-label={`规则 ID ${index + 1}`}
                value={item.id}
                onChange={(event) => update({ id: event.target.value })}
              />
              <button
                type="button"
                aria-label={`删除规则 ${index + 1}`}
                onClick={() => onChange(items.length === 1 ? undefined : items.filter((_, i) => i !== index))}
              ><X size={14} /></button>
            </div>
            {fields.map(([key, label, placeholder]) => (
              <TagList key={key} tags={item[key] ?? []} label={label} placeholder={placeholder}
                onChange={(tags) => update({ [key]: tags })} />
            ))}
            {!item.id.trim() || duplicate
              ? <small role="alert">请填写唯一的规则 ID。</small>
              : (!item.when_any?.length && !item.when_all?.length) ||
                (!item.remove?.length && !item.remove_artist_positive?.length)
                ? <small role="alert">请填写正向条件，并指定要移除的画风正向词或负面词。</small>
                : null}
          </div>
        );
      })}
      <button type="button" className="inline-input-row" onClick={addRule}>
        <Plus size={14} /> 添加过滤规则
      </button>
    </div>
  );
}
