import { Clapperboard } from "lucide-react";

export function FrameStage({ stage }: { stage?: string | null }) {
  if (!stage) return null;
  return (
    <span className="ct-frame-stage" title={`阶段 / 幕号 · ${stage}`}>
      <Clapperboard size={12} aria-hidden="true" />
      <span>{stage}</span>
    </span>
  );
}
