import { useEffect, useState } from "react";
import { fetchPositionSpan, previewPositions, type PositionPreview } from "../api";
import { applyVariantTagDiff, resolveCellEffective } from "../diffEngine";
import { caption, positionLabel, positionWords, sectionNames, sameEdits } from "../positions";
import type { CellOverride, CompareExperiment, PositionAnchor, PositionChannel, PositionEdit, SourceCase, VariantSpec } from "../types";

export type PatchCell = (caseId: string, variantId: string, override: CellOverride | null) => Promise<void>;
type Props = {
  experiment: CompareExperiment; variant: VariantSpec; onUpdate: (patch: Partial<VariantSpec>) => void; onPatchCell?: PatchCell;
};

const anchorName = (a: PositionAnchor) => a.section === "artist" ? "artist." + a.index : a.section;
function anchorFor(key: string): PositionAnchor {
  return key.startsWith("artist.") ? { section: "artist", index: Number(key.slice(-1)) } : { section: key as PositionAnchor["section"] };
}

function AnchorFields({ title, value, set, channel, row, expId }: {
  title: string; value: PositionAnchor; set: (a: PositionAnchor) => void; channel: PositionChannel;
  row?: SourceCase; expId: string;
}) {
  const scope = anchorName(value);
  const internal = scope === "phrase" || !value.edge;
  const [revision, refreshInputs] = useState(0);
  const [range, setRange] = useState<[number, number] | null>();
  const known = row?.positionLayout?.[scope];
  const seq = positionWords(row?.template[channel] ?? "");
  const [lo, hi] = scope === "phrase" ? [0, seq.length] : known ?? range ?? [0, 0];
  useEffect(() => {
    setRange(undefined);
    if (!row || known || !internal || scope === "phrase") return;
    let active = true;
    fetchPositionSpan(expId, row.id, scope).then(({ span }) => {
      if (active) setRange(span);
    }).catch(() => { if (active) setRange(null); });
    return () => { active = false; };
  }, [expId, row?.id, known, internal, scope]);
  return <>
    <div className="cv2-position-line">
      <select aria-label={title} className="cv2-input compact" value={scope}
        onChange={e => set({ ...anchorFor(e.target.value), ...(e.target.value === "phrase" ? {} : { edge: "after" }) })}>
        {Object.entries(sectionNames).filter(([key]) => channel === "prompt" || ["phrase", "prompt"].includes(key))
          .map(([k, name]) => <option key={k} value={k}>{name}</option>)}
      </select>
      {scope !== "phrase" && <select className="cv2-input compact" aria-label={title + "方向"} value={value.edge ?? "inside"}
        onChange={e => set({ ...anchorFor(scope), ...(e.target.value === "inside" ? {} : { edge: e.target.value as "before" | "after" }) })}>
        <option value="before">{scope === "prompt" ? "开头" : "整段前"}</option>
        <option value="after">{scope === "prompt" ? "末尾" : "整段后"}</option>
        {scope !== "prompt" && <option value="inside">段内定位</option>}
      </select>}
    </div>
    {internal && hi > lo+1 && <select aria-label={title + "词间位置"} className="cv2-input compact" value=""
      onChange={e => {
        const i = Number(e.target.value);
        set({ ...anchorFor(scope), after: [seq[i-1]], before: [seq[i]] });
        refreshInputs(n => n+1);
      }}>
      <option value="" disabled>从本行选词间位置</option>
      {seq.slice(lo, hi-1).map((w, i) => <option key={i} value={lo+i+1}>{lo+i+1} · {w} │ {seq[lo+i+1]}</option>)}
    </select>}
    {internal && range === null && scope !== "phrase" && <small>本行无法确定整段范围，可切换底图或选择“指定短语”。</small>}
    {internal && <div key={scope + revision} className="cv2-position-line">
      <input className="cv2-input compact" placeholder="左侧参照词" aria-label={title + "左侧参照词"}
        defaultValue={value.after?.join(", ")} onChange={e => set({ ...value, after: positionWords(e.target.value) })} />
      <span>│</span>
      <input className="cv2-input compact" placeholder="右侧参照词" aria-label={title + "右侧参照词"}
        defaultValue={value.before?.join(", ")} onChange={e => set({ ...value, before: positionWords(e.target.value) })} />
    </div>}
  </>;
}

export function PositionContext({ text, index, size }: { text: string; index: number; size: number }) {
  const seq = positionWords(text);
  return <div className="cv2-position-context">
    <small>第 {index + 1} 词</small>{" "}{seq.slice(Math.max(0, index-2), index).join(", ")}
    {" "}<mark>{seq.slice(index, index+size).join(", ")}</mark>{" "}{seq.slice(index+size, index+size+2).join(", ")}
  </div>;
}

export function PositionEditor(props: Props) {
  const { variant } = props;
  const [channel, changeChannel] = useState<PositionChannel>(
    variant.negativeDiff?.positionEdits?.length && !variant.promptDiff?.positionEdits?.length ? "negative" : "prompt");
  const [caseId, setCaseId] = useState("");
  const [opened, setOpened] = useState(false);
  const count = (variant.promptDiff?.positionEdits?.length ?? 0) + (variant.negativeDiff?.positionEdits?.length ?? 0);
  return <details className="cv2-editor-block cv2-position" onToggle={e => { if (e.currentTarget.open) setOpened(true); }}>
    <summary>提示词位置 <span>{count ? count + " 条操作" : "插入 / 移动词块"}</span></summary>
    <div className="cv2-position-line">
      <select className="cv2-input compact" value={channel} aria-label="位置通道" onChange={e => changeChannel(e.target.value as PositionChannel)}>
        <option value="prompt">正面</option><option value="negative">负面</option>
      </select>
      <select className="cv2-input compact" value={caseId} aria-label="定位底图" onChange={e => setCaseId(e.target.value)}>
        {props.experiment.cases.map(c => <option key={c.id} value={c.id}>{c.name}</option>)}
      </select>
    </div>
    {opened && <PositionDraft {...props} channel={channel} caseId={caseId} setCaseId={setCaseId}
      key={channel + JSON.stringify((channel === "prompt" ? variant.promptDiff : variant.negativeDiff)?.positionEdits)} />}
  </details>;
}

function PositionDraft({ experiment, variant, channel, caseId, setCaseId, onUpdate, onPatchCell }: Props & {
  channel: PositionChannel; caseId: string; setCaseId: (id: string) => void;
}) {
  const key = channel === "prompt" ? "promptDiff" : "negativeDiff";
  const diff = variant[key];
  const saved = diff?.positionEdits ?? [];
  const [index, setIndex] = useState(0);
  const [op, setOp] = useState<PositionEdit["op"]>(saved[0]?.op ?? "insert");
  const [raw, setRaw] = useState(saved[0]?.block.join(", ") ?? "");
  const [from, setFrom] = useState(saved[0]?.from);
  const defaultTo = (): PositionAnchor => channel === "prompt" ? { section: "artist", index: 2, edge: "after" } : { section: "prompt", edge: "after" };
  const [to, setTo] = useState(saved[0]?.to ?? defaultTo());
  const [start, setStart] = useState<number>();
  const [preview, setPreview] = useState<{ signature: string; data: PositionPreview }>();
  const [error, setError] = useState("");
  const [busy, setBusy] = useState(false);
  const row = experiment.cases.find(c => c.id === caseId) ?? experiment.cases[0];
  const override = experiment.cells[row?.id]?.[variant.id]?.cellOverride;
  const base = channel === "prompt" && row && variant.roleEdit
    ? resolveCellEffective(row, { ...variant, promptDiff: undefined }).effectivePrompt
    : row?.template[channel] ?? "";
  const text = applyVariantTagDiff(base, { ...diff, positionEdits: [] });
  const seq = positionWords(text);
  const block = positionWords(raw);
  const edit: PositionEdit = { op, block, to, ...(op === "move" && from ? { from } : {}) };
  const edits = [...saved];
  if (block.length) edits[index] = edit;
  else edits.splice(index, 1);
  const patch = { [key]: { added: [], removed: [], ...diff, positionEdits: edits } };
  const draft = { ...variant, ...patch };
  const signature = JSON.stringify([draft, row?.id, row?.roleBinding, experiment.updatedAt, override]);
  const result = preview?.signature === signature ? preview.data : undefined;
  const counts = result?.counts;
  const sample = result?.sample;
  const unchanged = sameEdits(saved, edits);
  const validAnchor = (a: PositionAnchor) => a.edge || a.after?.length || a.before?.length;
  const valid = block.length ? validAnchor(to) && (op !== "move" || !from || validAnchor(from)) : Boolean(saved[index]);
  const existingPick = override?.positionPicks?.[channel];
  const [at, setAt] = useState<number>();
  const selectedAt = at ?? existingPick?.at;
  useEffect(() => { setAt(undefined); setStart(undefined); setError(""); }, [row?.id]);
  const hasBlock = op === "insert" && block.length && seq.some((_, i) => block.every((w, j) => seq[i+j] === w));
  const overlap = op === "insert" ? block.filter(w => seq.includes(w)).length : 0;
  function load(i: number) {
    setIndex(i); setOp(saved[i]?.op ?? "insert"); setRaw(saved[i]?.block.join(", ") ?? "");
    setTo(saved[i]?.to ?? defaultTo()); setFrom(saved[i]?.from); setStart(undefined);
  }
  async function check() {
    setError(""); setBusy(true);
    try {
      setPreview({ signature, data: await previewPositions(experiment.id, draft, row?.id) });
    } catch (e) { setError(String(e)); } finally { setBusy(false); }
  }
  async function patchRow(point?: number) {
    if (!row || !onPatchCell) return;
    const picks = { ...override?.positionPicks };
    if (point === undefined) delete picks[channel];
    else picks[channel] = { index: 0, text, edits: saved, at: point };
    const next = { ...override, positionPicks: picks };
    const reason = resolveCellEffective(row, variant, next).actualDiff.positionIssue;
    if (point !== undefined && reason && (channel === "prompt" ? /正面|跨角色/.test(reason) : reason.includes("负面"))) {
      setError(reason); return;
    }
    setError(""); setBusy(true);
    try {
      await onPatchCell(row.id, variant.id, next);
      setPreview(undefined); setAt(undefined);
    } catch (e) { setError(String(e)); } finally { setBusy(false); }
  }
  return <div className="cv2-position-form">
    {saved.length > 0 && <select className="cv2-input compact" aria-label="位置操作" value={index} onChange={e => load(Number(e.target.value))}>
      {saved.map((x, i) => <option key={i} value={i}>{i+1}. {x.op === "move" ? "移动" : "新增"} {x.block.length} 词 · {caption(x.to)}</option>)}
      <option value={saved.length}>＋ 添加下一步</option>
    </select>}
    <div className="cv2-position-line">
      <select className="cv2-input compact" aria-label="操作类型" value={op} onChange={e => setOp(e.target.value as PositionEdit["op"])}>
        <option value="insert">插入词块</option><option value="move">移动词块</option>
      </select>
      <span>{block.length} 词</span>
      {saved[index] && <button className="cv2-link-btn" type="button" onClick={() => setRaw("")}>移除此步</button>}
    </div>
    <textarea className="cv2-textarea" rows={2} aria-label="连续词块" placeholder="按原顺序输入，保留重复词和权重" value={raw} onChange={e => setRaw(e.target.value)} />
    {!!seq.length && <details>
      <summary>从底图选词 · 依次点击首尾词</summary>
      <div className="cv2-position-words" key={row.id}>
        {seq.map((w, i) => <button type="button" key={i} className={start === i ? "active" : ""} onClick={() => {
          if (start === undefined) { setStart(i); setRaw(w); }
          else { setRaw(seq.slice(Math.min(start,i), Math.max(start,i)+1).join(", ")); setStart(undefined); }
          setOp("move");
        }}>{i+1} {w}</button>)}
      </div>
    </details>}
    {hasBlock ? <span className="cv2-position-alert">本行已有完整词块，插入会重复。要换位置请选择移动。</span>
      : overlap > 0 && <small>本行已有 {overlap}/{block.length} 个同名词。插入会按原顺序保留重复词。</small>}
    {op === "move" && <>
      <label><input type="checkbox" checked={!!from} onChange={e => setFrom(e.target.checked ? { section: "phrase" } : undefined)} /> 限定来源位置（重复词块）</label>
      {from && <AnchorFields key={"from" + index} expId={experiment.id} row={row} channel={channel} title="原位置" value={from} set={setFrom} />}
    </>}
    <strong>目标位置</strong>
    <AnchorFields key={index} expId={experiment.id} row={row} channel={channel} title="目标位置" value={to} set={setTo} />
    {(!to.edge || (from && !from.edge)) && <small>参照词填写一侧或两侧，双侧须相邻且唯一。</small>}
    {to.section === "action.main" && <small>动作正文后位于背景前。有背景时与角色特征前不同。</small>}
    {override?.[channel] != null && <span className="cv2-position-alert">本格使用历史全文修正，不套用此通道的位置配方。</span>}
    <div className="cv2-position-line">
      <button className="cv2-btn secondary compact" type="button" onClick={check} disabled={busy || !valid}>{busy ? "核对中…" : "预览整列"}</button>
      <button className="cv2-btn primary compact" type="button" disabled={!result || busy || unchanged || !valid}
        onClick={() => onUpdate(patch)}>应用到变体</button>
    </div>
    {counts && <div className="cv2-position-summary">
      <b>共 {counts.total} 行 · 可运行 {counts.ready} · 待确认 {counts.pending}</b>
      <div>无变化 {counts.noop} · 重复 {counts.duplicate} · 已完成 {counts.done}</div>
      {!!counts.done && <small>保留已有结果和评分，应用配方不会重新出图。</small>}
      {!!counts.pending && <div className="cv2-position-alert">待确认的格子会暂停，应用后可单独修正本行。</div>}
      {!!result?.existingCount && <div className="cv2-position-alert">{result.existingCount} 行已含完整词块，插入会重复。</div>}
      {sample?.diff.positionIssue && <div className="cv2-position-alert">{sample.diff.positionIssue}</div>}
      {sample?.diff.positions?.map((c, i) => <div key={i}>
        <strong>{positionLabel(c)}</strong>
        {c.start != null && <PositionContext text={row?.template[c.channel] ?? ""} index={c.start} size={c.block.length} />}
        <PositionContext text={sample[c.channel]} index={c.at} size={c.block.length} />
      </div>)}
      {result?.issues.length ? <details><summary>查看待确认行（最多 12 行）</summary>
        {result.issues.map(issue => <button type="button" key={issue.id} className="cv2-link-btn"
          disabled={!experiment.cases.some(c => c.id === issue.id)} onClick={() => setCaseId(issue.id)}>
          {issue.name} · {issue.reason}</button>)}
      </details> : null}
    </div>}
    {row && saved.length === 1 && onPatchCell && override?.[channel] == null && unchanged && <details>
      <summary>{existingPick ? "本行已指定落点" : "仅修正本行落点"}</summary>
      <select key={row.id} className="cv2-input compact" aria-label="本行落点" value={selectedAt ?? ""} onChange={e => setAt(Number(e.target.value))}>
        <option value="" disabled>选择词间位置</option>
        {Array.from({ length: seq.length + 1 }, (_, i) => <option value={i} key={i}>{i} · {seq[i-1] ?? "开头"} │ {seq[i] ?? "末尾"}</option>)}
      </select>
      <div className="cv2-position-line">
        <button className="cv2-btn secondary compact" type="button" disabled={busy || selectedAt == null} onClick={() => patchRow(selectedAt)}>保存本行位置</button>
        {existingPick && <button type="button" className="cv2-link-btn" disabled={busy} onClick={() => patchRow()}>恢复共享位置</button>}
      </div>
    </details>}
    {error && <span role="alert" className="cv2-position-alert">{error}</span>}
  </div>;
}
