import { useCallback, useEffect, useRef, useState } from "react";
import { apiGet, errorMessage } from "../../api/client";

export const historyPath = "/compare/v2/custom-history";

export type HistoryGroup = {
  key: string; name: string; artist: string; rows: number; runs: number; newRows: number;
  experimentId: string | null; artistId: string | null; blocked: boolean;
};

type HistoryListing = {
  ready: boolean; scanning: boolean; error: string; pendingRuns: number; groups: HistoryGroup[];
};

export function useCustomHistory() {
  const [listing, setListing] = useState<HistoryListing | null>(null);
  const [error, setError] = useState("");
  const sequence = useRef(0);
  const refresh = useCallback(async () => {
    const version = ++sequence.current;
    try {
      const result = await apiGet<HistoryListing>(historyPath);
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
