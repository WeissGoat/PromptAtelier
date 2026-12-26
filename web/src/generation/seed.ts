// Keep uint64 arithmetic exact. JSON transports large values as decimal strings.
export type Seed = number | string;
export const MAX_SEED = 18446744073709551615n;

export function parseSeed(text: string): bigint | null {
  const digits = text.trim();
  return /^\d+$/.test(digits) ? BigInt(digits) : null;
}

export function jsonSeed(value: bigint): Seed {
  return value <= Number.MAX_SAFE_INTEGER ? Number(value) : String(value);
}

export function checkSeedRange(start: bigint, count: number) {
  if (start < 0n || start + BigInt(count) - 1n > MAX_SEED) {
    throw new Error(`所有图片的种子须在 0 到 ${MAX_SEED} 之间，请调整起始种子或张数。`);
  }
}
