import {
  AlertCircle,
  CheckCircle2,
  ChevronUp,
  Loader2,
  RefreshCw,
  Sparkles,
  X,
} from "lucide-react";
import { useCallback, useEffect, useRef, useState } from "react";

import { errorMessage, getNovelAIUsage, refreshNovelAIUsage } from "../api/client";
import type { NovelAIUsageInfo } from "../api/types";
import { NovelAITokenManager } from "./NovelAITokenManager";
import { activationText, v5Quota } from "./novelaiUsage";

function formatCountdown(seconds: number): string {
  if (seconds <= 0) return "已满";
  if (seconds < 60) return `${Math.round(seconds)} 秒`;
  if (seconds < 3600) return `约 ${Math.round(seconds / 60)} 分钟`;
  return `约 ${(seconds / 3600).toFixed(1)} 小时`;
}

function formatAnlasShort(anlas: number): string {
  if (anlas >= 10000) return `${(anlas / 1000).toFixed(1)}k`;
  if (anlas >= 1000) return `${(anlas / 1000).toFixed(1)}k`;
  return anlas.toLocaleString();
}

export function NovelAIUsageBadge() {
  const [data, setData] = useState<NovelAIUsageInfo | null>(null);
  const [loading, setLoading] = useState(true);
  const [refreshing, setRefreshing] = useState(false);
  const [open, setOpen] = useState(false);
  const [actionError, setActionError] = useState("");
  const popoverRef = useRef<HTMLDivElement>(null);

  const loadSeq = useRef(0);

  const loadUsage = useCallback(async () => {
    const seq = ++loadSeq.current;
    try {
      const res = await getNovelAIUsage();
      if (seq === loadSeq.current) setData(res);
    } catch (err) {
      if (seq === loadSeq.current) setData(errorUsage(errorMessage(err)));
    } finally {
      if (seq === loadSeq.current) setLoading(false);
    }
  }, []);

  useEffect(() => {
    void loadUsage();
    return () => {
      // 卸载后丢弃还在路上的结果
      loadSeq.current += 1;
    };
  }, [loadUsage]);

  const handleTokenChange = () => {
    setActionError("");
    setRefreshing(true);
    void loadUsage().finally(() => setRefreshing(false));
  };

  // 点击外部关闭弹层
  useEffect(() => {
    if (!open) return;
    function handleClickOutside(event: MouseEvent) {
      if (popoverRef.current && !popoverRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    }
    document.addEventListener("mousedown", handleClickOutside);
    return () => document.removeEventListener("mousedown", handleClickOutside);
  }, [open]);

  const handleRefresh = async (e?: React.MouseEvent) => {
    e?.stopPropagation();
    if (refreshing) return;
    setRefreshing(true);
    setActionError("");
    try {
      const refreshed = await refreshNovelAIUsage();
      setData(refreshed);
    } catch (err) {
      setActionError(errorMessage(err));
    } finally {
      setRefreshing(false);
    }
  };

  if (loading) {
    return (
      <div className="novelai-usage-bar loading">
        <Loader2 className="spin" size={14} />
        <span>NovelAI 查询中...</span>
      </div>
    );
  }

  const configured = Boolean(data?.configured);
  const quota = data && configured && !data.error ? v5Quota(data) : null;
  const tone = data?.pending_activation ? "warn" : quota?.tone ?? "danger";
  const active = data?.active && !data.pending_activation;
  const tokenName = data?.token_name || "";

  return (
    <div className="novelai-usage-wrapper" ref={popoverRef}>
      <button
        aria-label="NovelAI 会员与 V5 用量"
        className={
          configured ? `novelai-usage-bar active ${tone}` : "novelai-usage-bar unconfigured"
        }
        onClick={() => setOpen((prev) => !prev)}
        title={
          configured
            ? `NovelAI 会员与 V5 用量${tokenName ? ` · ${tokenName}` : ""} (点击查看详情、切换 token)`
            : "未配置 NovelAI Access Token (点击添加)"
        }
        type="button"
      >
        {configured && data ? (
          <>
            {refreshing ? (
              <Loader2 className="sparkle-icon spin" size={15} />
            ) : (
              <Sparkles className="sparkle-icon" size={15} />
            )}
            <span className="badge-text">
              {data.pending_activation ? "待激活" : quota ? `V5 ${quota.value}` : "查询失败"}
              {quota ? ` · ${formatAnlasShort(data.anlas)}` : null}
              {tokenName ? <span className="badge-token-name"> · {tokenName}</span> : null}
            </span>
          </>
        ) : (
          <>
            <AlertCircle size={14} />
            <span className="badge-text">NAI: 未配置 Token</span>
          </>
        )}
        <ChevronUp className={open ? "chevron open" : "chevron"} size={14} />
      </button>

      {open ? (
        <div className="novelai-usage-popover">
          <div className="popover-header">
            <div className="header-title">
              <Sparkles size={16} />
              <strong>NovelAI 会员与 V5 用量</strong>
            </div>
            <button className="close-btn" onClick={() => setOpen(false)} title="关闭" type="button">
              <X size={14} />
            </button>
          </div>

          {actionError ? <div className="popover-alert error">{actionError}</div> : null}
          {data?.error ? <div className="popover-alert error">{data.error}</div> : null}

          {quota && data ? (
            <>
              <div className="usage-details-grid">
                <div className="detail-item">
                  <span className="label">会员档位</span>
                  <span className="value">
                    {data.tier_name} (Tier {data.tier})
                  </span>
                </div>
                <div className="detail-item">
                  <span className="label">会员状态</span>
                  <span className={`value status-tag ${active ? "ok" : "warn"}`}>
                    {active ? <CheckCircle2 size={12} /> : <AlertCircle size={12} />}
                    {data.pending_activation ? "待激活" : active ? "有效" : "未激活 / 无效"}
                  </span>
                  <span className="label">{data.pending_activation ? "有效期" : "会员到期时间（本地）"}</span>
                  <span className="value">
                    {data.pending_activation ? activationText(data) : data.subscription_expires_at
                      ? new Date(data.subscription_expires_at * 1000).toLocaleString("zh-CN", { hour12: false })
                      : "未提供"}
                  </span>
                </div>
                <div className="detail-item">
                  <span className="label">Anlas 点数</span>
                  <span className="value">{data.anlas.toLocaleString()}</span>
                </div>
                <div className="detail-item">
                  <span className="label">点数构成</span>
                  <span className="sub-value">
                    固定: {data.fixed_anlas.toLocaleString()} / 购买:{" "}
                    {data.purchased_anlas.toLocaleString()}
                  </span>
                </div>
                <div className="detail-item full-width">
                  <div className="usage-progress-header">
                    <span className="label">
                      {quota.kind === "disabled" ? "V5 权限" : quota.kind === "stamina" ? "V5 体力" : "V5 会员额度"}
                    </span>
                    <span className={`percent-num ${tone}`}>{quota.value}</span>
                  </div>
                  {quota.percent != null ? (
                    <div className="usage-progress-track">
                      <div
                        className={`usage-progress-fill ${tone}`}
                        style={{ width: `${Math.min(100, Math.max(0, quota.percent))}%` }}
                      />
                    </div>
                  ) : null}
                </div>
                {quota.kind === "percent" ? (
                  <div className="detail-item">
                    <span className="label">下次恢复 1%</span>
                    <span className="value">{formatCountdown(data.time_until_next_percent)}</span>
                  </div>
                ) : null}
                <div className="detail-item">
                  <span className="label">Token</span>
                  <span className="value font-mono">{data.token_masked || "--"}</span>
                </div>
              </div>
            </>
          ) : null}

          <NovelAITokenManager onActiveChange={handleTokenChange} />

          {configured && data ? (
            <div className="popover-footer">
              <span className="status-note">
                {quota?.detail ?? "未获取到额度"}
              </span>
              <button
                className="refresh-button"
                disabled={refreshing}
                onClick={handleRefresh}
                type="button"
              >
                <RefreshCw className={refreshing ? "spin" : ""} size={13} />
                {refreshing ? "刷新中…" : "刷新"}
              </button>
            </div>
          ) : null}
        </div>
      ) : null}
    </div>
  );
}

function errorUsage(message: string): NovelAIUsageInfo {
  return {
    configured: true,
    token_masked: "",
    active: false,
    tier: 0,
    tier_name: "Error",
    anlas: 0,
    fixed_anlas: 0,
    purchased_anlas: 0,
    usage_percent: 0,
    time_until_next_percent: 0,
    unlimited_v5_eligible: false,
    error: message,
  };
}
