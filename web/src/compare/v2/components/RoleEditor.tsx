import { useState } from "react";
import { tokenizePrompt } from "../../tagDiff";
import { previewPositions, type PositionPreview } from "../api";
import { describeRole, plainRole } from "../roles";
import type { CompareExperiment, RoleBinding, RoleEdit, RoleSlot, SourceCase, VariantSpec } from "../types";

export type BindRole = (id: string, binding: RoleBinding | null) => void;
type Props = {
  experiment: CompareExperiment;
  variant: VariantSpec;
  onBind?: BindRole;
  onUpdate: (edit?: RoleEdit) => void;
};

const roleChoices = [
  ["普通", "<name>"], ["1.25 倍", "1.25::<name>::"], ["1.5 倍", "1.5::<name>::"],
  ["2 倍", "2.0::<name>::"], ["三层花括号", "{{{<name>}}}"],
  ["含作品名", "<name>_(<work>)"], ["角色 2 倍，内嵌作品 0.1 倍", "2.0::<name>_(0.1::<work>::)::"],
];
const workChoices = [
  ["无独立作品词", ""], ["普通作品词", "<work>"], ["作品词末尾闭合", "<work>::"],
  ["三层方括号", "[[[<work>]]]"], ["单层方括号", "[<work>]"],
];

function Slot({ title, slot, set }: { title: string; slot: RoleSlot; set: (s: RoleSlot) => void }) {
  return <div>
    <b>{title}</b>
    {(["role", "work"] as const).map(key => {
      const choices = key === "role" ? roleChoices : workChoices;
      const label = title + (key === "role" ? "角色" : "独立作品");
      return <div className="cv2-position-line" key={key}>
        <select className="cv2-input compact" aria-label={label + "预设"}
          value={choices.some(([, value]) => value === slot[key]) ? slot[key] : "custom"}
          onChange={e => set({ ...slot, [key]: e.target.value })}>
          {choices.map(([name, value]) => <option key={value} value={value}>{name}</option>)}
          <option disabled value="custom">自定义</option>
        </select>
        <input className="cv2-input compact" aria-label={label + "模板"} value={slot[key]}
          placeholder={key === "work" ? "留空即无" : "<name>"} onChange={e => set({ ...slot, [key]: e.target.value.trim() })} />
      </div>;
    })}
  </div>;
}

function BindRow({ row, binding, onBind }: { row: SourceCase; binding?: RoleBinding | null; onBind: BindRole }) {
  const words = tokenizePrompt(row.template.prompt);
  const [index, setIndex] = useState(binding?.at ?? words.findIndex(w => plainRole(w) === binding?.name));
  const [work, setWork] = useState(binding?.work ?? "");
  return <details>
    <summary>手动指定本行角色和作品</summary>
    <small>选择完整角色词。独立作品词应紧随角色词，作品名填写无权重的原词。保存后本行所有变体共用。</small>
    <select className="cv2-input compact" aria-label="本行角色词" value={index} onChange={e => setIndex(Number(e.target.value))}>
      <option disabled value={-1}>选择底图中的角色词</option>
      {words.map((word, i) => <option value={i} key={i}>{i+1} · {word}</option>)}
    </select>
    <input className="cv2-input compact" aria-label="本行作品名" placeholder="作品名（按需填写）"
      value={work} onChange={e => setWork(e.target.value)} />
    <div className="cv2-position-line">
      <button className="cv2-btn secondary compact" type="button" disabled={!words[index] || /[,，]/.test(work)}
        onClick={() => onBind(row.id, { name: plainRole(words[index]), work: work.trim(), at: index, source: "manual" })}>保存本行绑定</button>
      {binding && <button className="cv2-link-btn" type="button" onClick={() => onBind(row.id, null)}>重新读取节点</button>}
    </div>
  </details>;
}

export function RoleEditor(props: Props) {
  const current = props.variant.roleEdit;
  return <details className="cv2-editor-block cv2-position">
    <summary>跨角色配方 <span>{current ? describeRole(current).label : "角色权重 / 作品词"}</span></summary>
    <RoleDraft key={JSON.stringify(current)} {...props} />
  </details>;
}

function RoleDraft({ experiment, variant, onBind, onUpdate }: Props) {
  const [edit, setEdit] = useState<RoleEdit>(variant.roleEdit ?? {
    source: { role: "<name>", work: "" }, target: { role: "2.0::<name>::", work: "" },
  });
  const [caseId, setCaseId] = useState("");
  const row = experiment.cases.find(c => c.id === caseId) ?? experiment.cases[0];
  const [preview, setPreview] = useState<{ key: string; data: PositionPreview }>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const key = JSON.stringify([experiment.id, experiment.updatedAt, row?.id, row?.roleBinding, variant, edit]);
  const result = preview?.key === key ? preview.data : undefined;
  const sample = result?.sample;
  const binding = sample?.roleBinding ?? row?.roleBinding;
  const counts = result?.counts;
  const unchanged = JSON.stringify(variant.roleEdit) === JSON.stringify(edit);
  async function check() {
    setBusy(true);
    setError("");
    setPreview(undefined);
    try {
      const data = await previewPositions(experiment.id, { ...variant, roleEdit: edit }, row?.id);
      if (!data.rolePreview) throw Error("当前后端尚未加载跨角色配方，请更新后端后重新预览。");
      setPreview({ key, data });
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(false);
    }
  }
  return <div className="cv2-position-form">
    <small>每行从角色节点读取 &lt;name&gt; 和 &lt;work&gt;。先改角色与作品，再应用普通提示词差异。起点不符会暂停该格。</small>
    <Slot title="底图" slot={edit.source} set={source => setEdit({ ...edit, source })} />
    <Slot title="变体" slot={edit.target} set={target => setEdit({ ...edit, target })} />
    {edit.edit?.map(([before, after], i) => <div key={i}>
      同步修改 {before.join(", ")} → {after.join(", ") || "删除"}
      <button type="button" className="cv2-link-btn" onClick={() => setEdit({ ...edit, edit: edit.edit?.filter((_, k) => k !== i) })}>移除</button>
    </div>)}
    {row && <>
      <select className="cv2-input compact" aria-label="跨角色预览底图" value={row.id} onChange={e => setCaseId(e.target.value)}>
        {experiment.cases.map(c => <option value={c.id} key={c.id}>{c.name} · {c.character || "未标角色"}</option>)}
      </select>
      {binding && <div>{binding.source === "manual" ? "手动" : "节点"} · {binding.name} {binding.work && " / " + binding.work}</div>}
      {onBind && <BindRow key={row.id + JSON.stringify(binding)} row={row} binding={binding} onBind={onBind} />}
      {experiment.cells[row.id]?.[variant.id]?.cellOverride?.prompt != null &&
        <div className="cv2-position-alert">本格有全文修正，优先保留原文。</div>}
    </>}
    <div className="cv2-position-line">
      <button type="button" className="cv2-btn secondary compact" disabled={busy} onClick={check}>{busy ? "核对中…" : "预览跨角色配方"}</button>
      <button type="button" className="cv2-btn primary compact" disabled={!result || busy || unchanged}
        onClick={() => onUpdate(edit)}>应用角色配方</button>
    </div>
    {error && <span role="alert" className="cv2-position-alert">{error}</span>}
    {counts && <div className="cv2-position-summary">
      <b>共 {counts.total} 行 · 可运行 {counts.ready} · 待确认 {counts.pending}</b>
      <div>无变化 {counts.noop} · 重复 {counts.duplicate} · 已完成 {counts.done}</div>
      {sample && (sample.diff.positionIssue ? <div className="cv2-position-alert">{sample.diff.positionIssue}</div>
        : <div>本行正面词差<br />{sample.diff.promptRemoved.join(", ") || "无删除"} → {sample.diff.promptAdded.join(", ") || "无新增"}</div>)}
      {!!result?.issues.length && <details><summary>待确认样本（最多 12 行）</summary>
        {result.issues.map(i => <div key={i.id}>{i.name} · {i.reason}</div>)}
      </details>}
    </div>}
    {variant.roleEdit && <button type="button" className="cv2-link-btn" onClick={() => onUpdate()}>移除跨角色配方</button>}
  </div>;
}
