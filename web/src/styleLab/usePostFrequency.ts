import { useEffect, useMemo, useState } from "react";

import type { Recipe, StyleGroup } from "./api";
import type { HeatScope } from "./RecipeHeat";
import type { RecipeGroups } from "./recipeGroups";
import { postFrequency, type FrequencyImage, type PostStats } from "./recipeModel";

function usePostFrequency(images: FrequencyImage[] | null) {
  const [result, setResult] = useState<{ images: FrequencyImage[]; stats?: PostStats; error?: string }>();
  const [attempt, setAttempt] = useState(0);
  useEffect(() => {
    if (!images) return;
    if (images.length <= 8) {
      setResult({ images, stats: postFrequency(images) });
      return;
    }
    let worker: Worker | undefined;
    try {
      worker = new Worker(new URL("./postFrequency.worker.ts", import.meta.url), { type: "module" });
      worker.onmessage = (event: MessageEvent<PostStats>) => {
        setResult({ images, stats: event.data });
        worker?.terminate();
      };
      worker.onerror = () => {
        setResult({ images, error: "投稿词频计算失败。" });
        worker?.terminate();
      };
      worker.postMessage(images.map(({ id, rel_path, post, prompt, char_captions }) => ({ id, rel_path, post, prompt, char_captions })));
    } catch {
      setResult({ images, error: "无法启动投稿词频统计。" });
    }
    return () => worker?.terminate();
  }, [images, attempt]);
  const current = result?.images === images ? result : undefined;
  return { images, stats: current?.stats, error: current?.error, retry: () => { setResult(undefined); setAttempt((n) => n + 1); } };
}

function useSharedFrequency(images: FrequencyImage[] | null, ...existing: ReturnType<typeof usePostFrequency>[]) {
  const shared = existing.find((result) => result.images === images);
  const own = usePostFrequency(shared ? null : images);
  return shared ?? own;
}

function useMembers(images: FrequencyImage[], group?: StyleGroup) {
  return useMemo(() => {
    if (!group) return null;
    const ids = new Set(group.image_ids);
    const subset = images.filter((image) => ids.has(image.id));
    return subset.length === images.length ? images : subset;
  }, [group, images]);
}

/** 划分时热力图和建议共用统计。相同的图片集只启动一次 worker。 */
export function useRecipeFrequencies(images: FrequencyImage[], resolved: RecipeGroups, stage?: Recipe["stage"]) {
  const { group, parent } = resolved;
  const split = stage === "split";
  const groupImages = useMembers(images, group);
  const parentImages = useMembers(images, split ? parent : undefined);
  const local = usePostFrequency(stage ? groupImages : null);
  const all = useSharedFrequency(split || (stage && !group && resolved.regressionIds === null) ? images : null, local);
  const wider = useSharedFrequency(parentImages, local, all);

  const heat = useMemo<HeatScope[]>(() => {
    const scopes: HeatScope[] = [];
    if (group && local.stats) scopes.push({ id: "group", name: group.name, ...local.stats });
    if (parent && wider.stats) scopes.push({ id: "parent", name: parent.name, ...wider.stats });
    if (all.stats) scopes.push({ id: "workspace", name: "整个工作区", ...all.stats });
    return scopes;
  }, [group, parent, local.stats, wider.stats, all.stats]);
  const statsFailure = [local, wider, all].find((result) => result.error);
  return { heat, frequency: (group ? local : all).stats?.frequency, statsFailure };
}
