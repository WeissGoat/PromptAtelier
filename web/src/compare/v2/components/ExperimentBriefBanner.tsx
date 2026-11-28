import { ChevronDown, ChevronRight, Sparkles } from "lucide-react";
import { useState } from "react";

import type { ExperimentBrief } from "../types";

export function ExperimentBriefBanner({ brief }: { brief?: ExperimentBrief | null }) {
  const [collapsed, setCollapsed] = useState(false);

  if (!brief) return null;
  const hasContent = Boolean(
    brief.goal || brief.hypothesis || brief.planSummary || brief.conclusion || brief.tags?.length,
  );
  if (!hasContent) return null;

  return (
    <section className="cv2-brief-banner" data-testid="cv2-brief-banner">
      <div className="cv2-brief-header" onClick={() => setCollapsed((c) => !c)}>
        <div className="cv2-brief-title-row">
          {collapsed ? <ChevronRight size={14} /> : <ChevronDown size={14} />}
          <Sparkles size={14} />
          <strong>Agent 实验说明</strong>
          {collapsed && brief.goal ? <span className="cv2-brief-goal-inline">· {brief.goal}</span> : null}
          {brief.tags?.length ? (
            <div className="cv2-brief-tags">
              {brief.tags.map((tag) => (
                <span className="cv2-brief-tag" key={tag}>
                  {tag}
                </span>
              ))}
            </div>
          ) : null}
        </div>
        {brief.updatedBy ? (
          <span className="cv2-brief-meta">by {brief.updatedBy}</span>
        ) : null}
      </div>

      {!collapsed ? (
        <div className="cv2-brief-body">
          {brief.goal ? (
            <div className="cv2-brief-row">
              <span className="cv2-brief-label">目标</span>
              <span>{brief.goal}</span>
            </div>
          ) : null}
          {brief.hypothesis ? (
            <div className="cv2-brief-row">
              <span className="cv2-brief-label">假设</span>
              <span>{brief.hypothesis}</span>
            </div>
          ) : null}
          {brief.planSummary ? (
            <div className="cv2-brief-row">
              <span className="cv2-brief-label">方案</span>
              <span>{brief.planSummary}</span>
            </div>
          ) : null}
          {brief.conclusion ? (
            <div className="cv2-brief-row conclusion">
              <span className="cv2-brief-label">结论</span>
              <span>{brief.conclusion}</span>
            </div>
          ) : null}
        </div>
      ) : null}
    </section>
  );
}
