// 同一个顶层目录的子目录留在一起。前缀只用于显示，不参与来源路径的拼接。
export function groupPrefix(value: string) {
  const top = value.split("/", 1)[0];
  const end = top.indexOf("_");
  return end > 0 ? top.slice(0, end + 1) : "";
}

export const prefixLabel = (prefix: string) => prefix || "其他";

export function splitPrefixes<T>(items: T[], nameOf: (item: T) => string) {
  const sections = new Map<string, T[]>();
  for (const item of items) {
    const prefix = groupPrefix(nameOf(item));
    const group = sections.get(prefix);
    if (group) group.push(item);
    else sections.set(prefix, [item]);
  }
  return [...sections].map(([prefix, rows]) => ({ prefix, rows }));
}
