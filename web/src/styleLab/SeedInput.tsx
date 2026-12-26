import { useState } from "react";
import { jsonSeed, MAX_SEED, parseSeed, type Seed } from "../generation/seed";

export function SeedInput({ value, onChange }: { value: Seed | null; onChange: (seed: Seed | null) => void }) {
  const [invalid, setInvalid] = useState<string | null>(null);
  function edit(text: string) {
    const seed = parseSeed(text);
    if (seed === null || seed > MAX_SEED) {
      setInvalid(text || null);
      onChange(null);
      return;
    }
    setInvalid(null);
    onChange(jsonSeed(seed));
  }
  return <>
    <input
      aria-label="指定种子"
      aria-invalid={value === null}
      className={value === null ? "invalid" : ""}
      inputMode="numeric"
      onChange={event => edit(event.target.value.trim())}
      placeholder="种子"
      type="text"
      value={invalid ?? value ?? ""}
    />
    {invalid && <span className="sl-error" role="alert">种子须为 0 到 {String(MAX_SEED)} 的整数。</span>}
  </>;
}
