import { Flame } from "lucide-react";
import { useEffect } from "react";

import { tokenFrequency, type PostStats } from "./recipeModel";
import { innerTags } from "./tokens";

export const scopeLabels = { group: "本组", parent: "父组", workspace: "工作区" };
export type HeatScope = PostStats & { id: keyof typeof scopeLabels; name: string };

/** 范围从小到大排列。只有一个投稿时，所有原词都是 100%，自动向上找。 */
export function activeScope(scopes: HeatScope[], preferred?: HeatScope["id"]) {
  return scopes.find((scope) => scope.id === preferred && scope.posts >= 2)
    ?? scopes.find((scope) => scope.posts >= 2);
}

export function heatStyle(rate: number) {
  const [from, to, fraction]: [string, string, number] = rate < 0.5 ? ["cold", "mid", rate * 2]
    : rate < 0.75 ? ["mid", "warm", (rate - 0.5) * 4]
    : ["warm", "hot", (rate - 0.75) * 4];
  return {
    "--heat": rate.toFixed(3),
    "--heat-color": `color-mix(in srgb, var(--heat-${from}), var(--heat-${to}) ${(fraction * 100).toFixed(2)}%)`,
  } as React.CSSProperties;
}

export type HeatHover = { text: string; x: number; y: number };

/** 提示框放在选区外，避免统计文字影响按字符拖选的偏移。 */
export function HeatTooltip({ hover, scopes, active, onClose }: {
  hover: HeatHover;
  scopes: HeatScope[];
  active: HeatScope;
  onClose: () => void;
}) {
  useEffect(() => {
    window.addEventListener("scroll", onClose, true);
    return () => window.removeEventListener("scroll", onClose, true);
  }, [onClose]);
  const above = hover.y > 160;
  return (
    <div className={`sl-heat-tip ${above ? "above" : ""}`} role="tooltip" style={{ left: `clamp(138px, ${hover.x}px, 100vw - 138px)`, top: hover.y }}>
      <strong>{hover.text}</strong>
      {scopes.map((scope) => {
        if (!scope.posts) return null;
        const rate = tokenFrequency(hover.text, scope.frequency);
        const count = Math.round(rate * scope.posts);
        return (
          <div className={scope === active ? "on" : ""} key={scope.id} style={heatStyle(rate)}>
            <span>{scopeLabels[scope.id]}</span>
            <i aria-hidden="true" />
            <span>{count}/{scope.posts}</span>
            <span>{Math.round(rate * 1000) / 10}%</span>
          </div>
        );
      })}
      {innerTags(hover.text).length > 1 && <small>多词块按块内最高出现率显示</small>}
    </div>
  );
}

type HeatBarProps = {
  scopes: HeatScope[];
  active?: HeatScope;
  enabled: boolean;
  onToggle: () => void;
  onSelect: (id: HeatScope["id"]) => void;
};

export function HeatBar({ scopes, active, enabled, onToggle, onSelect }: HeatBarProps) {
  const visible = enabled && Boolean(active);
  return (
    <div className="sl-heat-bar">
      <button
        aria-pressed={visible}
        className={`sl-ghost tiny sl-toggle ${visible ? "on" : ""}`}
        disabled={!active}
        onClick={onToggle}
        title={active ? "显示或隐藏出现率色条。划分建议始终使用所选范围" : "至少需要 2 个投稿才能比较出现率"}
        type="button"
      >
        <Flame size={14} aria-hidden="true" />
        热力图
      </button>
      {scopes.length > 1 ? (
        <div aria-label="热力图和划分建议的统计范围" className="sl-segmented small sl-heat-scopes" role="group">
          {scopes.map((scope) => (
            <button
              aria-pressed={active === scope}
              className={active === scope ? "on" : ""}
              disabled={scope.posts < 2}
              key={scope.id}
              onClick={() => onSelect(scope.id)}
              title={`${scope.name} · ${scope.posts} 个投稿${scope.posts < 2 ? "，不足 2 个，无法比较" : ""}`}
              type="button"
            >
              {scopeLabels[scope.id]} <span>{scope.posts}</span>
            </button>
          ))}
        </div>
      ) : null}
      <span className="sl-heat-name" title={active?.name}>
        {!active ? "至少需要 2 个投稿" : scopes.length === 1 ? `${scopeLabels[active.id]} · ${active.posts} 个投稿` : active.name}
      </span>
      {visible ? (
        <span className="sl-heat-legend" title="同一投稿的多张图只计一次。悬停在词上查看各范围的出现次数">
          投稿出现率 <span>0%</span> <i aria-hidden="true" /> 100%
        </span>
      ) : null}
    </div>
  );
}
