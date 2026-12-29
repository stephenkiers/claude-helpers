import { useId, useState } from "react";
import { PRESETS } from "../../priority";

const asText = (value: number) => (value === 0 ? "" : String(value));

/** A typed minimum as a whole number 0-100; blank or not a number means no minimum. */
function toMinimum(text: string): number {
  const n = text.trim() === "" ? 0 : Math.round(Number(text));
  return Number.isFinite(n) ? Math.min(100, Math.max(0, n)) : 0;
}

/** The lowest priority shown: a slider, and a number box that applies on Enter or when it is left. */
export function PriorityFilter({
  value,
  onSlide,
  onCommit,
}: {
  /** 0-100; 0 is no minimum. */
  value: number;
  /** Called on every step of the slider. */
  onSlide: (value: number) => void;
  /** Called with a finished typed number. */
  onCommit: (value: number) => void;
}) {
  const ticks = useId();
  const [typed, setTyped] = useState(asText(value));
  const [seen, setSeen] = useState(value);
  if (value !== seen) {
    setSeen(value);
    setTyped(asText(value));
  }
  const commit = () => {
    const next = toMinimum(typed);
    setTyped(asText(next));
    if (next !== value) onCommit(next);
  };
  return (
    <div className="flex items-center gap-2 text-sm">
      <label className="flex items-center gap-1">
        Minimum priority
        <input
          type="range"
          min={0}
          max={100}
          list={ticks}
          value={value}
          onChange={(e) => onSlide(Number(e.target.value))}
        />
      </label>
      <datalist id={ticks}>
        {PRESETS.map((p) => (
          <option key={p.value} value={p.value} label={p.label} />
        ))}
      </datalist>
      <input
        type="number"
        aria-label="Minimum priority number"
        min={0}
        max={100}
        placeholder="any"
        className="w-16 rounded border border-slate-300 px-1"
        value={typed}
        onChange={(e) => setTyped(e.target.value)}
        onBlur={commit}
        onKeyDown={(e) => {
          if (e.key === "Enter") commit();
        }}
      />
    </div>
  );
}
