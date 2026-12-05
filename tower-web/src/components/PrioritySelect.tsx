import { useEffect, useRef, useState } from "react";
import { PRIORITIES, toPriority } from "../priority";
import type { Priority } from "../types";
import { useCommand } from "../useCommand";
import { CommandState } from "./CommandState";

export function PrioritySelect(props: {
  repo: string;
  issue: number;
  value: Priority;
  onChosen?: (p: Priority) => void;
  onFailed?: () => void;
  compact?: boolean;
}) {
  const [chosen, setChosen] = useState<Priority | null>(null);
  // The latest onFailed, so the effects below never re-run just because the parent re-rendered.
  const onFailed = useRef(props.onFailed);
  onFailed.current = props.onFailed;
  const cmd = useCommand("", {
    // A command that did not change anything (failed, expired, dry run) leaves nothing to wait for.
    onSettled: (rec) => {
      if (rec.status !== "ok") {
        setChosen(null);
        onFailed.current?.();
      }
    },
  });

  const displayedValue = chosen ?? props.value;

  useEffect(() => {
    if (props.value === chosen) {
      setChosen(null);
    }
  }, [props.value, chosen]);

  const failedKey =
    cmd.phase === "failed" ? `${props.repo}/${props.issue}` : null;
  useEffect(() => {
    if (failedKey) {
      setChosen(null);
      onFailed.current?.();
    }
  }, [failedKey]);

  return (
    <span className="relative z-10 inline-flex items-center gap-1">
      <label className="flex items-center gap-1 text-sm">
        <span className={props.compact ? "sr-only" : ""}>Priority</span>
        <select
          aria-label={`Priority for #${props.issue}`}
          className="rounded border border-slate-300 px-1"
          value={displayedValue}
          onChange={(e) => {
            const p = toPriority(e.target.value);
            setChosen(p);
            props.onChosen?.(p);
            cmd.send(
              {
                kind: "set_priority",
                payload: { issue: props.issue, priority: p },
              },
              props.repo,
            );
          }}
        >
          {PRIORITIES.map((p) => (
            <option key={p} value={p}>
              {p}
            </option>
          ))}
        </select>
      </label>
      <CommandState phase={cmd.phase} error={cmd.error} />
    </span>
  );
}
