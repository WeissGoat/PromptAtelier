import { useEffect, useState } from "react";
import { errorMessage } from "../api/client";

/** Keep a successful read for this index snapshot; a late response belongs to its original snapshot. */
export function useWorkspaceData<T>(snapshot: object | undefined, id: string | undefined, needed: boolean, load: (id: string) => Promise<T>) {
  const [entry, setEntry] = useState<{ snapshot: object; id: string; data?: T; error?: string }>();
  const [attempt, setAttempt] = useState(0);
  const current = entry?.snapshot === snapshot && entry?.id === id ? entry : undefined;
  const ready = current?.data !== undefined;
  useEffect(() => {
    if (!needed || !snapshot || !id || ready) return;
    let active = true;
    load(id).then(
      (data) => { if (active) setEntry({ snapshot, id, data }); },
      (exc) => { if (active) setEntry({ snapshot, id, error: errorMessage(exc) }); },
    );
    return () => { active = false; };
  }, [snapshot, id, needed, load, ready, attempt]);
  return {
    data: current?.data,
    error: needed ? current?.error : undefined,
    retry: () => {
      setEntry(undefined);
      setAttempt((n) => n + 1);
    },
  };
}
