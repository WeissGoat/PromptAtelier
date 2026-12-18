import type { NovelAIUsageInfo } from "../api/types";

export function activationText(info: NovelAIUsageInfo) {
  return info.activation_days ? `首次出图起算 ${info.activation_days} 天` : "首次出图激活";
}

/** 统一侧栏与密钥列表的额度展示，缺少权限字段时兼容标准订阅响应。 */
export function v5Quota(info: NovelAIUsageInfo, digits = 1) {
  if (info.v5_allowed === false) {
    return {
      kind: "disabled", value: "未开放", detail: "当前密钥没有 V5 权限", percent: null, tone: "warn",
    };
  }
  const { stamina_available: available, stamina_capacity: capacity, stamina_daily: daily } = info;
  if (available != null && capacity != null) {
    return {
      kind: "stamina",
      value: `${available}/${capacity}`,
      detail: daily != null ? `V5 体力每日恢复 ${daily} 张` : "V5 剩余体力（张）",
      percent: capacity > 0 ? (available / capacity) * 100 : null,
      tone: available > 0 ? "ok" : "danger",
    };
  }
  const percent = info.usage_percent;
  return {
    kind: "percent",
    value: `${percent.toFixed(digits)}%`,
    detail: percent > 0 ? "V5 免费额度可用" : "V5 额度已尽，出图将耗点",
    percent,
    tone: !info.active || percent <= 0 ? "danger" : percent <= 25 ? "warn" : "ok",
  };
}
