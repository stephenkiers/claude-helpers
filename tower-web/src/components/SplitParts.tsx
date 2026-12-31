import type { SplitCard, SplitPartState } from "../types";
import { useCommand } from "../useCommand";
import { CommandState } from "./CommandState";

/** The words a part's state shows as. */
const STATE_WORDS: Record<SplitPartState, string> = {
  not_queued: "not started",
  waiting: "not started",
  queued: "queued",
  running: "running",
  needs_you: "needs you",
  stopped: "stopped",
  split: "split again",
  launch_failed: "launch failed",
  done: "done",
};

/** The parts of a split parent, with a Start control while there is something to start. */
export function SplitParts(props: { repo: string; card: SplitCard }) {
  const { repo, card } = props;
  const cmd = useCommand(repo);
  return (
    <div className="space-y-2">
      <ul data-testid="split-parts" className="space-y-1 text-sm">
        {card.parts.map((part) => (
          <li key={part.issue} data-testid={`split-part-${part.issue}`}>
            <span className="font-mono">#{part.issue}</span> {part.title}
            {" — "}
            {part.state === "waiting" && part.blocked_by.length > 0
              ? `waits for ${part.blocked_by.map((n) => `#${n}`).join(", ")}`
              : STATE_WORDS[part.state]}
          </li>
        ))}
      </ul>
      {card.can_start && (
        <div className="space-y-1">
          <div className="flex items-center gap-3">
            <button
              type="button"
              className="rounded border border-slate-400 px-3 py-1 disabled:opacity-50"
              disabled={cmd.busy || cmd.sent}
              onClick={() =>
                cmd.send({
                  kind: "start_split",
                  payload: { issue: card.parent },
                })
              }
            >
              Start
            </button>
            <span className="text-sm text-slate-600">
              Parts start on their own when the parts they need are done and a
              slot is free.
            </span>
          </div>
          {card.depends_unknown && (
            <p className="text-sm text-slate-600">
              The order of these parts is read from GitHub when you press Start.
            </p>
          )}
          <CommandState
            phase={cmd.phase}
            error={cmd.error}
            doing="Starting the parts of a split ticket"
            place={{ kind: "ticket", repo, issue: card.parent }}
            dismiss={{ kind: "reset", run: cmd.reset }}
          />
        </div>
      )}
    </div>
  );
}
