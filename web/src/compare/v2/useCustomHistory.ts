import { useCallback, useEffect, useRef, useState } from "react";
import { apiGet, errorMessage } from "../../api/client";

export const historyPath = "/compare/v2/custom-history";

export type HistoryGroup = {
  key: string; name: string; artist: string; rows: number; runs: number; newRows: number;
  experimentId: string | null; artistId: string | null; blocked: boolean;
};

type HistoryListing = {
  ready: boolean; scanning: boolean; error: string; pendingRuns: number; groups: HistoryGroup[];
  retirementsApplied?: boolean;
};

// During a rolling update an older server can still list an entire retired group.
// Only suppress an unambiguous all-retired reminder. Partial groups require server-side pair matching.
export async function filterRetiredHistory(listing: HistoryListing): Promise<HistoryListing> {
  if (listing.retirementsApplied || !listing.pendingRuns) return listing;
  const pending = listing.groups.filter(g => !g.blocked && g.newRows > 0);
  if (!pending.length || pending.some(g => g.experimentId || g.newRows !== g.rows)) return listing;
  const index = await apiGet<{ retiredHistoryCases?: Record<string, Record<string, { run: string }>> }>(
    "/compare/v2/index",
  ).catch(() => null);
  if (!index?.retiredHistoryCases) return listing;
  const runs = new Set<string>();
  for (const group of pending) {
    const cases = Object.values(index.retiredHistoryCases[group.key] ?? {});
    if (cases.length !== group.rows || new Set(cases.map(c => c.run)).size !== group.runs) return listing;
    for (const c of cases) runs.add(c.run);
  }
  if (runs.size !== listing.pendingRuns) return listing;
  return { ...listing, pendingRuns: 0, groups: listing.groups.filter(g => !pending.includes(g)) };
}

export function useCustomHistory() {
  const [listing, setListing] = useState<HistoryListing | null>(null);
  const [error, setError] = useState("");
  const sequence = useRef(0);
  const refresh = useCallback(async () => {
    const version = ++sequence.current;
    try {
      const result = await filterRetiredHistory(await apiGet<HistoryListing>(historyPath));
      if (version === sequence.current) {
        setListing(result);
        setError(result.error);
      }
    } catch (err) {
      if (version === sequence.current) setError(errorMessage(err));
    }
  }, []);
  useEffect(() => {
    void refresh();
    return () => { sequence.current++; };
  }, [refresh]);
  useEffect(() => {
    const check = () => { if (!document.hidden) void refresh(); };
    const timer = window.setInterval(check, listing?.scanning ? 2500 : 45000);
    window.addEventListener("focus", check);
    return () => {
      window.clearInterval(timer);
      window.removeEventListener("focus", check);
    };
  }, [listing?.scanning, refresh]);
  return { listing, error, refresh };
}

export type HistoryController = ReturnType<typeof useCustomHistory>;
