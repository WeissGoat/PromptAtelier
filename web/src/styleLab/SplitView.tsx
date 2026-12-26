import { Eraser, Lock, Sparkles } from "lucide-react";
import { memo, useCallback, useEffect, useMemo, useRef, useState } from "react";

import type { CharCaption, Recipe, TagCategory } from "./api";
import { activeScope, HeatBar, heatStyle, HeatTooltip, scopeLabels, type HeatHover, type HeatScope } from "./RecipeHeat";
import {
  commitRecipeSplit,
  isGirlCaptionText,
  markRange,
  markTokens,
  recipeSplitOf,
  snapRange,
  suggestRecipeSplit,
  textSegments,
  tokenFrequency,
  tokenSpans,
  tokensToText,
  type RecipeSplitDraft,
  type TextSplit,
  type Zone,
} from "./recipeModel";
import { useTranslations } from "./translations";

const KEY_ZONES: Record<string, Zone> = {
  "1": "prefix",
  s: "prefix",
  "2": "subject",
  "3": "suffix",
  S: "suffix",
  "4": "character_style",
  c: "character_style",
  x: "dropped",
  X: "dropped",
  Delete: "dropped",
};

const ZONE_ACTIONS: Array<{ zone: Zone; label: string; key: string }> = [
  { zone: "prefix", label: "前缀", key: "1" },
  { zone: "suffix", label: "后缀", key: "3" },
  { zone: "character_style", label: "画风角色块", key: "4" },
  { zone: "subject", label: "主体", key: "2" },
  { zone: "dropped", label: "丢弃", key: "X" },
];

type SplitTarget = "main" | number;
type PendingSelection = { target: SplitTarget; start: number; end: number };

type SplitViewProps = {
  recipe: Recipe;
  sourcePrompt: string | null;
  sourceCaptions?: CharCaption[];
  categories: Record<string, TagCategory>;
  frequency?: Map<string, number>;
  heat?: HeatScope[];
  analysisReady: boolean;
  translateOn: boolean;
  onCommit: (recipe: Recipe) => void;
};

/** 选区端点换算成整段原文里的字符位置：容器里只有原文文字，数前面的字数就行。 */
function textOffset(root: HTMLElement, node: Node, offset: number): number {
  const range = document.createRange();
  range.selectNodeContents(root);
  range.setEnd(node, offset);
  return range.toString().length;
}

function buildSplitPieces(
  split: TextSplit,
  pending: [number, number] | null,
  lookup: (text: string) => string | undefined,
  active?: HeatScope,
) {
  const segments = textSegments(split);
  const spans = tokenSpans(split.text);
  const zhAt = new Map<number, string>();
  spans.forEach((span) => {
    const zh = lookup(span.text);
    if (zh) zhAt.set(span.end, zh);
  });
  const heatSpans = active ? spans.map((span) => ({ ...span, value: tokenFrequency(span.text, active.frequency) })) : [];
  const cuts = [
    ...(pending ? [pending[0], pending[1]] : []),
    ...zhAt.keys(),
    ...heatSpans.flatMap((span) => [span.start, span.end]),
  ];
  return segments.flatMap((segment) => {
    const inner = [...new Set(cuts.filter((cut) => cut > segment.start && cut < segment.end))].sort((a, b) => a - b);
    const points = [segment.start, ...inner, segment.end];
    return points.slice(1).map((end, index) => {
      const start = points[index];
      return {
        start,
        end,
        zone: segment.zone,
        zh: zhAt.get(end),
        heat: heatSpans.find((span) => span.start <= start && end <= span.end),
        pending: Boolean(pending && start >= pending[0] && end <= pending[1]),
      };
    });
  });
}

// 打开或移走提示框时，保留原文节点和选区。
const SplitPieces = memo(function SplitPieces({ text, pieces, onHover }: {
  text: string;
  pieces: ReturnType<typeof buildSplitPieces>;
  onHover: (hover?: HeatHover) => void;
}) {
  return pieces.map((piece) => (
    <span
      className={`sl-mark zone-${piece.zone} ${piece.pending ? "pending" : ""} ${piece.heat?.value ? "hot" : ""}`}
      data-start={piece.start}
      data-zh={piece.zh}
      key={`${piece.start}-${piece.end}`}
      aria-description={piece.heat && `投稿出现率 ${Math.round(piece.heat.value * 1000) / 10}%`}
      onMouseEnter={(event) => {
        if (piece.heat && !event.buttons) onHover({ text: piece.heat.text, x: event.clientX, y: event.clientY });
      }}
      onMouseDown={() => onHover()}
      onMouseLeave={() => onHover()}
      style={piece.heat?.value ? heatStyle(piece.heat.value) : undefined}
    >
      {text.slice(piece.start, piece.end)}
    </span>
  ));
});

/**
 * 划分阶段：原图主提示词与角色提示词整段按原文显示。在文字上拖选一段，标成前缀、后缀或画风角色块（也可以丢弃），
 * 没标的留在主体或角色块内容里。点已标的一段可以改标或清掉。
 */
export function SplitView({
  recipe,
  sourcePrompt,
  sourceCaptions,
  categories,
  frequency,
  heat = [],
  analysisReady,
  translateOn,
  onCommit,
}: SplitViewProps) {
  const [split, setSplit] = useState<RecipeSplitDraft>(() => recipeSplitOf(recipe, sourcePrompt, sourceCaptions));
  const [pending, setPending] = useState<PendingSelection | null>(null);
  const [note, setNote] = useState<string | null>(null);
  // 默认选中的一段整体成块；勾上时按 tag 拆开，每个 tag 各成一块。
  const [perTag, setPerTag] = useState(false);
  const [showHeat, setShowHeat] = useState(true);
  const [scopeId, setScopeId] = useState<HeatScope["id"]>();
  // 连续切换范围再采用时，从同一份标记重新计算，避免沿用上一次的高频词。
  const suggestionBase = useRef<RecipeSplitDraft | null>(null);
  const [hover, setHover] = useState<HeatHover>();
  const hideTooltip = useCallback(() => setHover(undefined), []);
  const markSelection = perTag ? markTokens : markRange;
  const mainRef = useRef<HTMLDivElement>(null);
  const captionRefs = useRef<Record<number, HTMLDivElement | null>>({});

  useEffect(() => {
    setSplit(recipeSplitOf(recipe, sourcePrompt, sourceCaptions));
    setPending(null);
    setScopeId(undefined);
    suggestionBase.current = null;
    setNote(null);
    setHover(undefined);
    // 只在切换配方时重置；同一配方的划分是本组件自己的草稿。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [recipe.id]);

  const applyToTarget = (sel: PendingSelection, zone: Zone) => {
    const mark = (current: RecipeSplitDraft) => {
      if (sel.target === "main") {
        return { ...current, main: markSelection(current.main, sel.start, sel.end, zone) };
      }
      const targetIndex = sel.target;
      return {
        ...current,
        captions: current.captions.map((cap, idx) =>
          idx === targetIndex ? markSelection(cap, sel.start, sel.end, zone) : cap,
        ),
      };
    };
    if (suggestionBase.current) suggestionBase.current = mark(suggestionBase.current);
    setSplit(mark);
    setPending(null);
  };

  const apply = (zone: Zone) => {
    if (!pending) return;
    applyToTarget(pending, zone);
  };

  useEffect(() => {
    function onKey(event: KeyboardEvent) {
      const target = event.target as HTMLElement | null;
      if (target && ["INPUT", "TEXTAREA", "SELECT"].includes(target.tagName)) return;
      if (event.key === "Escape") {
        setPending(null);
        setHover(undefined);
        return;
      }
      const zone = KEY_ZONES[event.key];
      if (!zone || !pending || event.ctrlKey || event.metaKey || event.altKey) return;
      event.preventDefault();
      applyToTarget(pending, zone);
    }
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [pending, markSelection]);

  const handleMouseUp = (target: SplitTarget, root: HTMLDivElement | null, targetSplit: TextSplit) => {
    const selection = window.getSelection();
    if (!root || !selection || !selection.rangeCount) return;
    const range = selection.getRangeAt(0);
    if (!root.contains(range.startContainer) || !root.contains(range.endContainer)) return;
    const start = textOffset(root, range.startContainer, range.startOffset);
    const end = textOffset(root, range.endContainer, range.endOffset);
    if (start === end) {
      // 单击：选中点到的那一段标记，方便改标或清掉。
      const mark = targetSplit.marks.find((item) => item.start <= start && start < item.end);
      setPending(mark ? { target, start: mark.start, end: mark.end } : null);
      return;
    }
    const snapped = snapRange(targetSplit.text, start, end);
    setPending(snapped ? { target, start: snapped[0], end: snapped[1] } : null);
    selection.removeAllRanges();
  };

  const result = useMemo(() => commitRecipeSplit(recipe, split), [recipe, split]);
  const allTokenTexts = useMemo(
    () => [split.main.text, ...split.captions.map((c) => c.text)].flatMap((text) => tokenSpans(text).map((s) => s.text)),
    [split],
  );
  const { lookup } = useTranslations(allTokenTexts, translateOn);
  const scope = activeScope(heat, scopeId);
  const activeHeat = showHeat ? scope : undefined;
  // 隐藏色条不改变范围。只有一份投稿时仍可按类别给出建议。
  const suggestionScope = scope ?? heat.find((item) => item.posts > 0);
  const suggestionFrequency = suggestionScope?.frequency ?? frequency;
  const scopeLabel = suggestionScope && scopeLabels[suggestionScope.id];
  const mainPieces = useMemo(
    () =>
      buildSplitPieces(
        split.main,
        pending?.target === "main" ? [pending.start, pending.end] : null,
        lookup,
        activeHeat,
      ),
    [split.main, pending, lookup, activeHeat],
  );
  const captionPiecesList = useMemo(
    () =>
      split.captions.map((capSplit, idx) =>
        buildSplitPieces(
          capSplit,
          pending?.target === idx ? [pending.start, pending.end] : null,
          lookup,
          activeHeat,
        ),
      ),
    [split.captions, pending, lookup, activeHeat],
  );

  const adopt = () => {
    if (!suggestionFrequency) return;
    suggestionBase.current ??= split;
    const suggested = suggestRecipeSplit(suggestionBase.current, categories, suggestionFrequency, perTag);
    setSplit(suggested.split);
    setPending(null);
    const applied = scopeLabel ? `已按${scopeLabel}划分` : "已采用建议";
    setNote(suggested.unsure ? `${applied}，${suggested.unsure} 个拿不准的保持原样` : applied);
  };

  const activeText = pending
    ? pending.target === "main"
      ? split.main.text
      : split.captions[pending.target]?.text ?? ""
    : "";
  const excerpt = pending ? activeText.slice(pending.start, pending.end) : "";
  const hasMarks = split.main.marks.length > 0 || split.captions.some((cap) => cap.marks.length > 0);
  const charStyleTokens = result.character_style ?? [];

  return (
    <section className="sl-split">
      <header className="sl-split-bar">
        <div className="sl-split-legend">
          <span className="sl-legend prefix">前缀 {result.prefix.length}</span>
          <span className="sl-legend subject">主体 {result.subject.length}</span>
          <span className="sl-legend suffix">后缀 {result.suffix.length}</span>
          <span className="sl-legend character_style">画风角色块 {charStyleTokens.length}</span>
          <span className="sl-legend dropped">丢弃 {result.dropped.length}</span>
        </div>
        <span className="sl-bar-spacer" />
        <button
          aria-description={scopeLabel && `按${scopeLabel}出现率划分`}
          className="sl-ghost"
          disabled={!analysisReady || !suggestionFrequency}
          onClick={adopt}
          title={!analysisReady ? "tag 分类还没完成" : !suggestionFrequency ? "等待投稿词频统计"
            : `按 tag 类别和${scopeLabel ?? "同组"}出现率划分主提示词和角色提示词，切换范围后可重新采用`}
          type="button"
        >
          <Sparkles size={14} aria-hidden="true" />
          采用建议{scopeLabel && <span className="sl-muted" aria-hidden="true">· {scopeLabel}</span>}
        </button>
        <button
          className="sl-ghost"
          disabled={!hasMarks}
          onClick={() => {
            suggestionBase.current = null;
            setNote(null);
            setSplit((current) => ({
              main: { ...current.main, marks: [] },
              captions: current.captions.map((cap) => ({ ...cap, marks: [] })),
            }));
            setPending(null);
          }}
          type="button"
        >
          <Eraser size={14} aria-hidden="true" />
          清空标记
        </button>
        <button className="sl-primary small" onClick={() => onCommit(result)} type="button">
          <Lock size={14} aria-hidden="true" />
          锁定画风
        </button>
      </header>
      <div className="sl-mark-bar" role="toolbar" aria-label="标记选中的文字">
        {pending ? (
          <>
            <span className="sl-mark-excerpt" title={excerpt}>
              已选「{excerpt}」
            </span>
            {ZONE_ACTIONS.map((action) => (
              <button className={`sl-mark-btn zone-${action.zone}`} key={action.zone} onClick={() => apply(action.zone)} type="button">
                {action.zone === "subject"
                  ? pending.target === "main"
                    ? "清除标记（回主体）"
                    : "清除标记（回角色块）"
                  : `标为${action.label}`}
                <kbd>{action.key}</kbd>
              </button>
            ))}
          </>
        ) : (
          <span className="sl-muted">
            拖选主提示词或角色提示词来标记画风。默认整段成块，点已标记的片段可修改。
            {note ? `（${note}）` : ""}
          </span>
        )}
        <label className="sl-check sl-mark-pertag" title="勾上后，选中的一段按 tag 拆开，每个 tag 各成一块">
          <input checked={perTag} onChange={(event) => setPerTag(event.target.checked)} type="checkbox" />
          按 tag 拆开
        </label>
      </div>
      <div className="sl-split-main">
        {heat.length > 0 && (
          <HeatBar scopes={heat} active={scope} enabled={showHeat} onToggle={() => setShowHeat(!showHeat)} onSelect={setScopeId} />
        )}
        <div
          className={`sl-mark-text ${activeHeat ? "heat" : ""}`}
          data-testid="split-text"
          onMouseUp={() => handleMouseUp("main", mainRef.current, split.main)}
          ref={mainRef}
        >
          <SplitPieces text={split.main.text} pieces={mainPieces} onHover={setHover} />
        </div>
      </div>
      {split.captions.length ? (
        <div className="sl-split-captions">
          {split.captions.map((capSplit, idx) => {
            const isGirl = isGirlCaptionText(capSplit.text);
            const pieces = captionPiecesList[idx] ?? [];
            return (
              <div className="sl-split-caption" key={idx}>
                <div className="sl-split-caption-head">
                  <strong>角色提示词 #{idx + 1}</strong>
                  <span className="sl-muted">
                    {isGirl ? "girl 块 · 拖选可标为画风角色块" : "boy 块 · 仅保留内容或丢弃"}
                  </span>
                </div>
                <div
                  className={`sl-mark-text ${activeHeat ? "heat" : ""}`}
                  data-testid={`split-caption-${idx}`}
                  onMouseUp={() => handleMouseUp(idx, captionRefs.current[idx] ?? null, capSplit)}
                  ref={(el) => {
                    captionRefs.current[idx] = el;
                  }}
                >
                  <SplitPieces text={capSplit.text} pieces={pieces} onHover={setHover} />
                </div>
              </div>
            );
          })}
        </div>
      ) : null}
      {hover && activeHeat && <HeatTooltip hover={hover} scopes={heat} active={activeHeat} onClose={hideTooltip} />}
      <dl className="sl-split-result">
        <dt>前缀</dt>
        <dd>{tokensToText(result.prefix) || <span className="sl-muted">（空）</span>}</dd>
        <dt>后缀</dt>
        <dd>{tokensToText(result.suffix) || <span className="sl-muted">（空）</span>}</dd>
        {charStyleTokens.length || split.captions.length ? (
          <>
            <dt>画风角色块</dt>
            <dd>
              {charStyleTokens.length ? (
                `::character: ${tokensToText(charStyleTokens)}::`
              ) : (
                <span className="sl-muted">（空）</span>
              )}
            </dd>
          </>
        ) : null}
      </dl>
    </section>
  );
}
