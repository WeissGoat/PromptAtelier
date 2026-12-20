export type MatrixPosition = {
  caseId: string;
  index: number;
  offset: number;
  left: number;
  browseMode: string;
  thumbSize: number;
  searchQuery: string;
};

const storageKey = (experimentId: string) => `promptatelier.compare-matrix/v1/${experimentId}`;

export function readMatrixPosition(experimentId: string): MatrixPosition | null {
  try {
    const raw = localStorage.getItem(storageKey(experimentId));
    if (!raw) return null;
    const saved = JSON.parse(raw);
    if (typeof saved.caseId !== "string" || typeof saved.searchQuery !== "string" ||
        !["continuous", "0", "20", "50", "100"].includes(saved.browseMode) ||
        !Number.isInteger(saved.index) || saved.index < 0 ||
        !Number.isFinite(saved.offset) || !Number.isFinite(saved.left) ||
        !Number.isFinite(saved.thumbSize) || saved.thumbSize < 130 || saved.thumbSize > 480) return null;
    return saved;
  } catch {
    return null;
  }
}

// The sticky header stays above the first visible row. Measure from the tbody,
// since virtual rows above the viewport may have different estimates next time.
export function saveMatrixPosition(
  experimentId: string,
  scroll: HTMLDivElement,
  settings: Pick<MatrixPosition, "browseMode" | "thumbSize" | "searchQuery">,
) {
  const body = scroll.querySelector("tbody");
  if (!body) return;
  // A reload immediately after "back to top" can precede the virtual row swap.
  const atStart = settings.browseMode === "continuous" && scroll.scrollTop === 0;
  const top = body.getBoundingClientRect().top + scroll.scrollTop;
  const rendered = Array.from(body.querySelectorAll<HTMLTableRowElement>("tr[data-case-id]"));
  const row = rendered.find((item) => item.getBoundingClientRect().bottom > top) ?? rendered[0];
  if (!row) return;
  const position: MatrixPosition = {
    ...settings,
    caseId: atStart ? "" : row.dataset.caseId!,
    index: atStart ? 0 : Number(row.dataset.index),
    offset: Math.max(0, top - row.getBoundingClientRect().top),
    left: scroll.scrollLeft,
  };
  try {
    localStorage.setItem(storageKey(experimentId), JSON.stringify(position));
  } catch {
    // Browsing still works when browser storage is unavailable.
  }
}

export function restoreMatrixPosition(scroll: HTMLDivElement, index: number, saved: MatrixPosition) {
  scroll.scrollLeft = saved.left;
  const body = scroll.querySelector("tbody");
  const row = body?.querySelector<HTMLTableRowElement>(`tr[data-index="${index}"]`);
  if (!body || !row) return;
  const rect = row.getBoundingClientRect();
  const offset = rect.height ? Math.min(saved.offset, rect.height - 1) : saved.offset;
  scroll.scrollTop = rect.top - body.getBoundingClientRect().top + offset;
}
