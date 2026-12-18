import { cleanup, render, screen, fireEvent, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi, beforeEach } from "vitest";

import * as apiClient from "../api/client";
import type { NovelAIUsageInfo } from "../api/types";
import { NovelAIUsageBadge } from "./NovelAIUsageBadge";

describe("NovelAIUsageBadge", () => {
  const sampleUsage: NovelAIUsageInfo = {
    configured: true,
    token_masked: "pst-...abcd",
    active: true,
    tier: 3,
    tier_name: "Opus",
    anlas: 4500,
    fixed_anlas: 0,
    purchased_anlas: 4500,
    usage_percent: 65.5,
    time_until_next_percent: 1800,
    unlimited_v5_eligible: true,
  };

  beforeEach(() => {
    vi.restoreAllMocks();
    vi.spyOn(apiClient, "getNovelAITokenUsage").mockRejectedValue(new Error("offline"));
    vi.spyOn(apiClient, "listNovelAITokens").mockResolvedValue({
      schema: "tags-machine-core.web.novelai-tokens/v1",
      active_id: "config",
      tokens: [
        {
          id: "config",
          name: "配置文件",
          token_masked: "pst-...abcd",
          source: "config",
          active: true,
        },
      ],
    });
  });

  afterEach(() => {
    cleanup();
  });

  it("renders usage badge when loaded", async () => {
    vi.spyOn(apiClient, "getNovelAIUsage").mockResolvedValue(sampleUsage);

    render(<NovelAIUsageBadge />);

    expect(screen.getByText(/查询中/)).toBeDefined();

    await waitFor(() => {
      expect(screen.getByText(/V5 65.5%/)).toBeDefined();
      expect(screen.getByText(/4\.5k/)).toBeDefined();
    });
  });

  it("opens popover with details on click and refreshes", async () => {
    vi.spyOn(apiClient, "getNovelAIUsage").mockResolvedValue(sampleUsage);
    const refreshSpy = vi.spyOn(apiClient, "refreshNovelAIUsage").mockResolvedValue({
      ...sampleUsage,
      usage_percent: 70.0,
      subscription_expires_at: new Date(2026, 11, 5, 17, 42, 30).getTime() / 1000,
    });

    render(<NovelAIUsageBadge />);

    await waitFor(() => {
      expect(screen.getByText(/V5 65.5%/)).toBeDefined();
    });

    // 点击打开详情弹窗
    const button = screen.getByRole("button", { name: /NovelAI/i });
    fireEvent.click(button);

    expect(screen.getByText(/Opus/)).toBeDefined();
    expect(screen.getAllByText(/pst-...abcd/).length).toBeGreaterThan(0);
    expect(screen.getByText(/约 30 分钟/)).toBeDefined();
    expect(screen.getByText("未提供")).toBeDefined();

    // 点击刷新按钮
    const refreshBtn = screen.getByRole("button", { name: /刷新/ });
    fireEvent.click(refreshBtn);

    await waitFor(() => {
      expect(refreshSpy).toHaveBeenCalled();
      expect(screen.getByText(/V5 70.0%/)).toBeDefined();
      expect(screen.getByText("2026/12/5 17:42:30")).toBeDefined();
    });
  });

  it("does not show expiry or paid V5 fallback for pending cards without V5 permission", async () => {
    vi.spyOn(apiClient, "getNovelAIUsage").mockResolvedValue({
      ...sampleUsage, pending_activation: true, activation_days: 30, v5_allowed: false,
      usage_percent: 0, unlimited_v5_eligible: false,
    });
    render(<NovelAIUsageBadge />);
    await screen.findByText(/待激活/);
    fireEvent.click(screen.getByRole("button", { name: /NovelAI/i }));
    expect(screen.getByText("首次出图起算 30 天")).toBeDefined();
    expect(screen.getByText("未开放")).toBeDefined();
    expect(screen.queryByText(/到期时间|恢复 1%|出图将耗点/)).toBeNull();
  });

  it("uses relay image counts in both the badge and details", async () => {
    vi.spyOn(apiClient, "getNovelAIUsage").mockResolvedValue({
      ...sampleUsage, stamina_available: 8.5, stamina_capacity: 100, stamina_daily: 20,
    });
    render(<NovelAIUsageBadge />);
    await screen.findByText(/V5 8.5\/100/);
    fireEvent.click(screen.getByRole("button", { name: /NovelAI/i }));
    expect(screen.getByText("8.5/100")).toBeDefined();
    expect(screen.getByText(/每日恢复 20 张/)).toBeDefined();
    expect(screen.queryByText(/恢复 1%/)).toBeNull();
  });

  it("handles unconfigured token state", async () => {
    vi.spyOn(apiClient, "getNovelAIUsage").mockResolvedValue({
      configured: false,
      token_masked: "",
      active: false,
      tier: 0,
      tier_name: "None",
      anlas: 0,
      fixed_anlas: 0,
      purchased_anlas: 0,
      usage_percent: 0,
      time_until_next_percent: 0,
      unlimited_v5_eligible: false,
      error: "未配置 Token",
    });

    render(<NovelAIUsageBadge />);

    await waitFor(() => {
      expect(screen.getByText(/未配置/)).toBeDefined();
    });

    // 未配置时也能打开弹层添加 token
    fireEvent.click(screen.getByRole("button", { name: /NovelAI/i }));
    expect(await screen.findByRole("button", { name: /添加/ })).toBeDefined();
  });

  it("shows the active token name on the badge", async () => {
    vi.spyOn(apiClient, "getNovelAIUsage").mockResolvedValue({
      ...sampleUsage,
      token_id: "abc",
      token_name: "主力号",
    });

    render(<NovelAIUsageBadge />);

    expect(await screen.findByText(/主力号/)).toBeDefined();
  });
});
