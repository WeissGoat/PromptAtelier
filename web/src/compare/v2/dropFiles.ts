const IMAGE_EXTENSIONS = new Set([".png", ".jpg", ".jpeg", ".webp"]);

function isAllowedImageFile(file: File): boolean {
  const lower = file.name.toLowerCase();
  if (file.name.startsWith(".") || lower.startsWith("zz_")) return false;
  if (file.type.startsWith("image/")) return true;
  const dot = lower.lastIndexOf(".");
  return dot >= 0 && IMAGE_EXTENSIONS.has(lower.slice(dot));
}

type EntryLike = {
  isFile: boolean;
  isDirectory: boolean;
  name: string;
  file?: (success: (f: File) => void, error?: (err: unknown) => void) => void;
  createReader?: () => {
    readEntries: (success: (entries: EntryLike[]) => void, error?: (err: unknown) => void) => void;
  };
};

async function collectEntryFiles(entry: EntryLike, out: File[]): Promise<void> {
  if (entry.name.startsWith(".")) return;
  if (entry.isFile && entry.file) {
    const file = await new Promise<File | null>((resolve) => {
      entry.file!(
        (f) => resolve(f),
        () => resolve(null),
      );
    });
    if (file && isAllowedImageFile(file)) {
      out.push(file);
    }
    return;
  }
  if (entry.isDirectory && entry.createReader) {
    const reader = entry.createReader();
    const readAllEntries = async (): Promise<EntryLike[]> => {
      const all: EntryLike[] = [];
      while (true) {
        const batch = await new Promise<EntryLike[]>((resolve) => {
          reader.readEntries(
            (items) => resolve(items),
            () => resolve([]),
          );
        });
        if (!batch || batch.length === 0) break;
        all.push(...batch);
      }
      return all;
    };
    const children = await readAllEntries();
    for (const child of children) {
      await collectEntryFiles(child, out);
    }
  }
}

/** 从 DataTransfer 提取图片文件（支持递归遍历拖入的文件夹）。 */
export async function extractImageFilesFromDataTransfer(dt: DataTransfer | null): Promise<File[]> {
  if (!dt) return [];
  const items = Array.from(dt.items ?? []);
  const entries: EntryLike[] = [];
  for (const item of items) {
    const maybe = item as DataTransferItem & { webkitGetAsEntry?: () => unknown };
    if (typeof maybe.webkitGetAsEntry === "function") {
      const entry = maybe.webkitGetAsEntry() as EntryLike | null;
      if (entry) entries.push(entry);
    }
  }

  if (entries.length > 0) {
    const out: File[] = [];
    for (const entry of entries) {
      await collectEntryFiles(entry, out);
    }
    if (out.length > 0) return out;
  }

  return Array.from(dt.files ?? []).filter(isAllowedImageFile);
}
