import { useEffect, useRef, useState } from "react";
import { usePriorityMutation } from "../mutations";
import { PRESETS, toPriority } from "../priority";
import type { Priority } from "../types";
import { CommandState } from "./CommandState";

export function PrioritySelect(props: {
  repo: string;
  issue: number;
  value: Priority;
  onChosen?: (p: Priority) => void;
  /** Called with the ticket the failed command was sent for, which may no longer be the one shown. */
  onFailed?: (repo: string, issue: number) => void;
  compact?: boolean;
  disabled?: boolean;
}) {
  // One select can be reused for another ticket (Board's detail panel), so every piece of
  // per-ticket state is tagged with the ticket it belongs to.
  const ticketKey = `${props.repo}/${props.issue}`;
  const [chosen, setChosen] = useState<{ key: string; p: Priority } | null>(
    null,
  );
  // The ticket the last command was sent for, captured at send time.
  const [sentTo, setSentTo] = useState<{
    key: string;
    repo: string;
    issue: number;
  } | null>(null);
  // The latest onFailed, so the effects below never re-run just because the parent re-rendered.
  const onFailed = useRef(props.onFailed);
  onFailed.current = props.onFailed;
  // The same ticket, for the settle callback; written only in the change handler.
  const sentRef = useRef(sentTo);
  const cmd = usePriorityMutation({
    // A command that did not change anything (failed, expired, dry run) leaves nothing to wait for.
    onSettled: (rec) => {
      if (rec.status !== "ok") {
        const sent = sentRef.current;
        setChosen((c) => (sent && c?.key === sent.key ? null : c));
        if (sent) onFailed.current?.(sent.repo, sent.issue);
      }
    },
  });

  const mine = chosen !== null && chosen.key === ticketKey ? chosen.p : null;
  const displayedValue = mine ?? props.value;

  useEffect(() => {
    if (props.value === mine) {
      setChosen(null);
    }
  }, [props.value, mine]);

  const failedKey =
    cmd.phase === "failed" && sentTo !== null ? sentTo.key : null;
  useEffect(() => {
    if (failedKey) {
      const sent = sentRef.current;
      setChosen((c) => (c?.key === failedKey ? null : c));
      if (sent) onFailed.current?.(sent.repo, sent.issue);
    }
  }, [failedKey]);

  return (
    <span className="relative z-10 inline-flex items-center gap-1">
      <label className="flex items-center gap-1 text-sm">
        <span className={props.compact ? "sr-only" : ""}>Priority</span>
        <select
          aria-label={`Priority for #${props.issue}`}
          className="rounded border border-slate-300 px-1 disabled:opacity-50"
          value={displayedValue}
          disabled={props.disabled}
          onChange={(e) => {
            const p = toPriority(e.target.value);
            setChosen({ key: ticketKey, p });
            const to = { key: ticketKey, repo: props.repo, issue: props.issue };
            sentRef.current = to;
            setSentTo(to);
            props.onChosen?.(p);
            cmd.setPriority(props.repo, props.issue, p);
          }}
        >
          {PRESETS.map((p) => (
            <option key={p.label} value={p.value}>
              {`${p.label} (${p.value})`}
            </option>
          ))}
          {/* A number that is not a preset is shown as itself, so the control never hides it. */}
          {PRESETS.some((p) => p.value === displayedValue) ? null : (
            <option value={displayedValue}>{displayedValue}</option>
          )}
        </select>
      </label>
      {/* Another ticket's command state is not shown under this one. */}
      {(sentTo === null || sentTo.key === ticketKey) && (
        <CommandState
          phase={cmd.phase}
          error={cmd.error}
          doing="Changing a ticket's priority"
          place={{ kind: "ticket", repo: props.repo, issue: props.issue }}
          dismiss={{ kind: "reset", run: cmd.reset }}
          variant="inline"
        />
      )}
    </span>
  );
}
