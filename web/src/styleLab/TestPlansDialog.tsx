import { useEffect, useState } from "react";
import { errorMessage } from "../api/client";
import type { AnlasRange, MaterialGroup, MaterialSelection, MaterialSize, RecipeSummary, TestPlan, TestPlanItem } from "./api";
import { cancelJob, listMaterialGroups, previewMaterialPlan, getTestPlan, listTestPlans, runImageUrl, startTestPlan } from "./api";
import { verdictLabels } from "./format";
import { canTestRecipe, preparationLabels } from "./customGroups";

type Props = { workspaceId: string; recipes: RecipeSummary[]; initialIds: string[]; onClose: () => void };
const labels: Record<string, string> = { draft: "待开始", awaiting_content: "待准备测试内容", queued: "排队中", running: "测试中", succeeded: "完成", partial: "部分完成，需检查", failed: "失败", cancelled: "已取消", interrupted: "已中断", pending: "待执行", skipped: "已跳过" };

function anlasText({ min_anlas, max_anlas }: AnlasRange) {
  return (min_anlas === max_anlas ? String(min_anlas) : `${min_anlas}–${max_anlas}`) + " 点";
}

function imageSettings(item: TestPlanItem) {
  const seeds = item.seeds?.length ? item.seeds : [item.preview.seed];
  const sizes = item.sizes?.length ? item.sizes : [item.preview.size];
  const labels = sizes.map(size => `${size.width}×${size.height}`);
  if (new Set(labels).size === 1) return `种子 ${seeds.join("、")} · ${labels[0]}`;
  return seeds.map((seed, i) => `种子 ${seed} · ${labels[i]}`).join("，");
}

export function TestPlansDialog({ workspaceId, recipes, initialIds, onClose }: Props) {
  const [pickedIds, setPickedIds] = useState(initialIds);
  const testable = new Set(recipes.filter(canTestRecipe).map(recipe => recipe.id));
  const selected = pickedIds.filter(id => testable.has(id));
  const [includeRegenerate, setIncludeRegenerate] = useState(true);
  const [includeBaseline, setIncludeBaseline] = useState(true);
  const [materialSize, setMaterialSize] = useState<MaterialSize>("source");
  const [includeMaterials, setIncludeMaterials] = useState(true);
  const [selection, setSelection] = useState<MaterialSelection>({});
  const [limit, setLimit] = useState("3");
  const [perCombination, setPerCombination] = useState("1");
  const [groups, setGroups] = useState<{ character: MaterialGroup[]; action: MaterialGroup[] }>({ character: [], action: [] });
  const [groupError, setGroupError] = useState("");
  useEffect(() => {
    let active = true;
    Promise.all([listMaterialGroups("character"), listMaterialGroups("action")]).then(([characters, actions]) => {
      if (active) setGroups({ character: characters.groups, action: actions.groups });
    }).catch((err) => { if (active) setGroupError(errorMessage(err)); });
    return () => { active = false; };
  }, []);
  const [plan, setPlan] = useState<TestPlan | null>(null);
  const [plans, setPlans] = useState<TestPlan[]>([]);
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const noTests = !includeRegenerate && !includeBaseline &&
    (!includeMaterials || (limit !== "" && +limit === 0) ||
      (selection.character_count === 0 && selection.action_count === 0));
  useEffect(() => {
    let cancelled = false;
    void listTestPlans(workspaceId).then((result) => { if (!cancelled) setPlans(result.plans); }).catch((exc) => { if (!cancelled) setError(errorMessage(exc)); });
    const escape = (event: KeyboardEvent) => { if (event.key === "Escape") onClose(); };
    window.addEventListener("keydown", escape);
    return () => { cancelled = true; window.removeEventListener("keydown", escape); };
  }, [workspaceId, onClose]);
  useEffect(() => {
    if (!plan || !["queued", "running", "cancelling"].includes(plan.status)) return;
    let cancelled = false;
    const timer = window.setInterval(() => void getTestPlan(workspaceId, plan.id).then((next) => { if (!cancelled) setPlan(next); }).catch((exc) => { if (!cancelled) setError(errorMessage(exc)); }), 1500);
    return () => { cancelled = true; window.clearInterval(timer); };
  }, [workspaceId, plan?.id, plan?.status]);
  const completedImages = plan?.items.reduce((total, item) =>
    total + (item.results?.filter((r) => r.status === "succeeded" && r.image_path).length ?? 0), 0);
  const submit = async (start: boolean) => {
    setBusy(true); setError(null);
    try {
      if (start && plan) {
        setPlan(await startTestPlan(workspaceId, plan.id));
      } else {
        setPlan(null);
        const variantLimit = !includeMaterials ? 0 : limit === "" ? null : Number(limit);
        setPlan(await previewMaterialPlan(workspaceId, selected, variantLimit, selection,
          includeMaterials ? Number(perCombination) : 1, {
            include_regenerate: includeRegenerate,
            include_baseline: includeBaseline,
            material_size: includeMaterials ? materialSize : "source",
          }));
      }
    }
    catch (exc) { setError(errorMessage(exc)); }
    finally { setBusy(false); }
  };

  return <div className="sl-workflow-overlay"><section aria-label="测试选定配方" aria-modal="true" className="sl-workflow-dialog" role="dialog">
    <header><h2>第二步：测试选定配方</h2><button onClick={onClose} type="button">关闭</button></header>
    <p>选择配方和测试项，预览张数与点数后再开始出图。</p>
    {error ? <p className="sl-error" role="alert">{error}</p> : null}
    <div className="sl-test-picks">{recipes.map((recipe) => <label className="sl-check" key={recipe.id}>
      <input checked={selected.includes(recipe.id)} disabled={busy || !testable.has(recipe.id)} onChange={(event) => {
        setPickedIds((current) => event.target.checked ? [...current, recipe.id] : current.filter((id) => id !== recipe.id)); setPlan(null);
      }} type="checkbox" />{recipe.name} · {recipe.preparation ? preparationLabels[recipe.preparation.status] : `v${recipe.version}`} {recipe.preparation?.reason}
      {recipe.preparation?.warnings?.map(warning => <span className="sl-hint warn" key={warning}>{warning}</span>)}
    </label>)}</div>
    <div className="sl-workflow-actions" role="group" aria-label="测试项">
      <label className="sl-check"><input type="checkbox" checked={includeRegenerate} disabled={busy}
        onChange={e => { setIncludeRegenerate(e.target.checked); setPlan(null); }} />原参重生</label>
      <label className="sl-check"><input type="checkbox" checked={includeBaseline} disabled={busy}
        onChange={e => { setIncludeBaseline(e.target.checked); setPlan(null); }} />配方原图测试</label>
      <label className="sl-check"><input type="checkbox" checked={includeMaterials} disabled={busy}
        onChange={e => { setIncludeMaterials(e.target.checked); setPlan(null); }} />素材测试</label>
    </div>
    {includeMaterials ? <fieldset className="sl-material-range" disabled={busy}>
      <legend>素材测试范围</legend>
      <p>清空主体和角色框内容，再填当前角色和动作。每组从原图种子开始，后续每张加一。</p>
      {groupError ? <p role="alert">加载素材组失败 · {groupError}</p> : null}
      {(["character", "action"] as const).map((role) => {
        const label = role === "character" ? "人物" : "动作";
        const groupKey = `${role}_group` as const;
        const countKey = `${role}_count` as const;
        return <div className="sl-workflow-actions" key={role}>
          <label>{label}组 <select value={selection[groupKey] ?? ""} onChange={(e) => {
            setSelection({ ...selection, [groupKey]: e.target.value || undefined }); setPlan(null);
          }}><option value="">当前素材架</option>
            {groups[role].map((g) => <option key={g.id} value={g.id}>{g.id === "." ? "整个素材库" : g.id}（{g.count}）</option>)}
          </select></label>
          <label>取{label}数 <input type="number" min="0" step="1" placeholder="全部" value={selection[countKey] ?? ""} onChange={(e) => {
            setSelection({ ...selection, [countKey]: e.target.value === "" ? undefined : Number(e.target.value) }); setPlan(null);
          }} /></label>
        </div>;
      })}
      <label>每配方组合数上限 <input placeholder="覆盖一轮" type="number" min="0" max="30" step="1" value={limit}
        onChange={(e) => { setLimit(e.target.value); setPlan(null); }} /></label>
      <button type="button" onClick={() => { setLimit(""); setPlan(null); }}>覆盖一轮</button>
      <label>每组出图张数 <input type="number" min="1" max="8" step="1" value={perCombination}
        onChange={(e) => { setPerCombination(e.target.value); setPlan(null); }} /></label>
      <div className="sl-workflow-actions">
        <label>素材分辨率 <select value={materialSize}
          onChange={e => { setMaterialSize(e.target.value as MaterialSize); setPlan(null); }}>
          <option value="source">沿用原图</option>
          <option value="random">每张随机（竖、横、方）</option>
          <option value="portrait">竖图 832×1216</option>
          <option value="landscape">横图 1216×832</option>
          <option value="square">方图 1024×1024</option>
        </select></label>
      </div>
      <p>覆盖一轮时按较多的一侧取组合，另一侧轮换。原参重生和配方原图测试始终使用原图尺寸。</p>
    </fieldset> : null}
    {noTests ? <p role="alert">请至少选择一项测试，并确保素材测试有可用组合。</p> : null}
    <div className="sl-workflow-actions"><button disabled={busy || !selected.length || noTests || (includeMaterials && (!Number.isInteger(+perCombination) || +perCombination < 1 || +perCombination > 8 || !Number.isInteger(+limit) || +limit < 0 || +limit > 30 ||
      [selection.character_count, selection.action_count].some((n) => n !== undefined && (!Number.isInteger(n) || n < 0))))} onClick={() => void submit(false)} type="button">预览测试计划</button></div>
    {plan ? <section aria-label="测试计划预览">
      <h3>{labels[plan.status] ?? plan.status} · {plan.status === "succeeded" ? `已出 ${completedImages} 张` : `预计 ${plan.estimated_count} 张 / 可复用 ${plan.reuse_count} 张`}</h3>
      {plan.anlas_estimate ? <section aria-label="Anlas 点数估算">
        <strong>计划预计 {anlasText(plan.anlas_estimate)} Anlas</strong>
        <p>预览时账号 · {plan.anlas_estimate.tier ?? "档位未知"}{plan.anlas_estimate.tier === "Opus" && !plan.anlas_estimate.is_opus ? "（未生效）" : ""} · 已扣除可复用结果</p>
        <ul>{plan.anlas_estimate.recipes.map((row) =>
          <li key={row.recipe_id}>{row.name} · {anlasText(row)}</li>
        )}</ul>
        {plan.anlas_estimate.notes.map((note) => <p key={note}>{note}</p>)}
      </section> : <p>此计划没有点数记录，重新预览可查看估算。</p>}
      <p>素材快照：{plan.shelf.materials.slice(0, 12).map((material) => material.name).join("、") || "未选素材"}{plan.shelf.materials.length > 12 ? ` 等 ${plan.shelf.materials.length} 个` : ""}</p>
      {plan.status === "awaiting_content" ? <p className="sl-banner">此计划缺少素材测试词。点击「预览测试计划」可按当前素材选择建立新计划。</p> : null}
      {plan.items.map((item) => <section className="sl-plan-item" key={item.id}>
        <details>
        <summary>{plan.recipes[item.recipe_id]?.name} · {item.label} · {labels[item.status] ?? item.status}{item.results?.length ? ` · ${item.results.filter((r) => r.status === "succeeded" && r.image_path).length} 张` : ` · 预计 ${item.seeds?.length || 1} 张`}{item.reused ? " · 复用已有结果" : ""}</summary>
        <p>{imageSettings(item)} · {item.preview.model}</p>
        <pre>{item.preview.prompt}</pre>
        {item.preview.char_captions?.map((caption, index) => <p key={index}>角色提示词 #{index + 1}：{caption.char_caption}</p>)}
        <p>负面：{item.preview.negative_prompt}</p>
        {item.matching_variants?.length ? <p>相同提示词和参数的素材组合同用此项：{item.matching_variants.join("、")}</p> : null}
        {item.error ? <p role="alert">{item.error}</p> : null}
        {item.blocks_following ? <p>原参对照有差异，已暂停该源图的后续测试。</p> : null}
        </details>
        {item.warnings?.map(warning => <p className="sl-hint warn" key={warning}>{warning}</p>)}
        {item.role === "regenerate" && item.results?.map((r) =>
          r.status === "succeeded" && r.compare && ["param_diff", "drift"].includes(r.compare.verdict)
            ? <p key={r.index}>原参对照 · {verdictLabels[r.compare.verdict]}{r.compare.similarity != null ? ` · 灰度相似度 ${(r.compare.similarity * 100).toFixed(2)}%` : ""}</p>
            : null)}
        {item.results?.map((result) => result.status === "succeeded" && result.image_path ? <a href={runImageUrl(workspaceId, result.image_path)} key={result.index} rel="noreferrer" target="_blank"><img alt={`${item.label} · 第 ${result.index + 1} 张`} title={`种子 ${result.seed}`} src={runImageUrl(workspaceId, result.image_path, 320)} /></a> : <p key={result.index}>{result.error}</p>)}
      </section>)}
      <button className="sl-primary" disabled={busy || ["awaiting_content", "queued", "running", "succeeded"].includes(plan.status)} onClick={() => void submit(true)} type="button">{["partial", "failed", "interrupted", "cancelled"].includes(plan.status) ? "继续未完成的测试" : "开始测试生图"}</button>
      {plan.job_id && ["queued", "running"].includes(plan.status) ? <button onClick={() => void cancelJob(plan.job_id!).catch((exc) => setError(errorMessage(exc)))} type="button">停止测试</button> : null}
    </section> : null}
    {plans.length ? <section><h3>已有测试计划</h3>{plans.map((item) => <button className="sl-group-row" disabled={busy} key={item.id} onClick={() => {
      setPlan(item); setPickedIds(item.recipe_ids);
      setIncludeRegenerate(item.include_regenerate ?? true);
      setIncludeBaseline(item.include_baseline ?? true);
      setMaterialSize(item.material_size ?? "source");
      setSelection(item.selection ?? {});
      setLimit(item.one_round ? "" : String(item.variant_limit ?? 3));
      setPerCombination(String(item.images_per_combination ?? 1));
      setIncludeMaterials(item.include_materials ?? (item.missing_variants.length > 0 || item.items.some((row) => row.role === "variant")));
    }} type="button">{item.id} · {labels[item.status] ?? item.status}</button>)}</section> : null}
  </section></div>;
}
