import { checkSeedRange, jsonSeed, parseSeed, type Seed } from "../generation/seed";
import type { CompareCombination } from "./matrix";

export type CompareRunItem = {
  runId: string;
  groupIndex: number;
  groupSeed: Seed;
  combination: CompareCombination;
};

export type CompareGroupPlan = {
  groupIndex: number;
  seed: Seed;
  items: CompareRunItem[];
};

export type CompareRunPlan = {
  groups: CompareGroupPlan[];
  items: CompareRunItem[];
};

function distinctSeedBlock(candidate: bigint, blockSize: number, used: Set<bigint>): Seed {
  let seed = candidate;
  const conflicts = (s: bigint) => {
    for (let i = 0; i < blockSize; i += 1) {
      if (used.has(s + BigInt(i))) return true;
    }
    return false;
  };
  while (conflicts(seed)) {
    seed += BigInt(blockSize);
  }
  checkSeedRange(seed, blockSize);
  for (let i = 0; i < blockSize; i += 1) {
    used.add(seed + BigInt(i));
  }
  return jsonSeed(seed);
}

export function buildCompareRunPlan(
  matrix: CompareCombination[],
  options: { n: number; nt?: number; seed: string; randomSeed(): number },
): CompareRunPlan {
  if (!Number.isSafeInteger(options.n) || options.n < 1) {
    throw new Error("Compare N 必须是大于等于 1 的整数");
  }

  const nt = Math.max(1, Math.trunc(options.nt ?? 1));
  const parsedSeed = parseSeed(options.seed);
  const usedSeeds = new Set<bigint>();
  const groups = Array.from({ length: options.n }, (_, offset) => {
    const groupIndex = offset + 1;
    const seed = distinctSeedBlock(
      parsedSeed === null ? BigInt(options.randomSeed()) : parsedSeed + BigInt(offset * nt),
      nt,
      usedSeeds,
    );
    const prefix = `group-${String(groupIndex).padStart(3, "0")}`;
    const items = matrix.map((combination) => ({
      runId: `${prefix}::${combination.combinationId}`,
      groupIndex,
      groupSeed: seed,
      combination,
    }));
    return { groupIndex, seed, items };
  });

  return { groups, items: groups.flatMap((group) => group.items) };
}

export function compareRunCount(matrixCount: number, n: number, nt: number = 1): number {
  const safeN = Number.isSafeInteger(n) && n >= 1 ? n : 0;
  const safeNt = Number.isSafeInteger(nt) && nt >= 1 ? nt : 0;
  return matrixCount * safeN * safeNt;
}
