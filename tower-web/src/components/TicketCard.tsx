import { formatDuration } from "../time";
import type { Priority, RequirementLink } from "../types";
import { useCommand } from "../useCommand";
import { CommandState } from "./CommandState";

export interface BoardItem {
  key: string;
  repo: string;
  issue: number;
  title: string;
  epic: string | null;
  priority: Priority;
  created: string;
  status: string | null;
  stage: string;
  flow: string | null;
  stale: boolean;
  baseSecs: number | null;
  /** A ticket that requires others and never runs a flow. */
  isEpic?: boolean;
  /** Queued tickets only: what this one waits for; a met requirement is struck through. */
  requires?: RequirementLink[];
}

export function TicketCard({
  item,
  liveSecs,
  pending,
  onOpen,
}: {
  item: BoardItem;
  liveSecs: number | null;
  pending: boolean;
  onOpen: () => void;
}) {
  const id = `${item.repo}-${item.issue}`;
  const ready = item.status === "ready_to_close";
  const card = (
    <button
      type="button"
      data-testid={ready ? undefined : `card-${id}`}
      onClick={onOpen}
      className="block w-full rounded border border-slate-200 bg-white p-2 text-left text-sm shadow-sm hover:border-slate-400"
    >
      <div className="flex flex-wrap items-center gap-1 text-xs text-slate-500">
        <span>{item.repo}</span>
        <span>#{item.issue}</span>
        <span
          data-testid={`priority-${id}`}
          className="rounded bg-slate-100 px-1 text-slate-700"
        >
          {item.priority}
        </span>
        {pending ? (
          <span
            data-testid={`priority-pending-${id}`}
            className="text-amber-600"
          >
            pending
          </span>
        ) : null}
        {item.isEpic ? (
          <span className="rounded bg-slate-100 px-1 text-slate-700">epic</span>
        ) : null}
        {ready ? (
          <span className="rounded bg-green-100 px-1 text-green-800">
            ready to close
          </span>
        ) : null}
        {item.status === "stopped" ||
        item.status === "merge_gate" ||
        item.status === "waiting_human" ? (
          <span
            data-testid={`need-${id}`}
            className={`rounded px-1 ${item.status === "stopped" ? "bg-amber-100 text-amber-800" : "bg-blue-100 text-blue-800"}`}
          >
            {item.status === "stopped"
              ? "stopped"
              : item.status === "merge_gate"
                ? "merge gate"
                : "question"}{" "}
            · {item.stage.replace("_", " ")}
          </span>
        ) : null}
        {item.stale ? (
          <span data-testid={`stale-${id}`} className="text-red-600">
            stale
          </span>
        ) : null}
      </div>
      <div className="font-medium">{item.title}</div>
      {item.epic ? (
        <div className="text-xs text-slate-500">{item.epic}</div>
      ) : null}
      {item.requires && item.requires.length > 0 ? (
        <div data-testid={`requires-${id}`} className="text-xs text-slate-500">
          requires{" "}
          {item.requires.map((r, i) => (
            <span key={r.issue}>
              {i > 0 ? ", " : null}
              <span
                data-testid={`requires-${id}-${r.issue}`}
                title={r.why}
                className={r.met ? "line-through" : undefined}
              >
                #{r.issue}
              </span>
            </span>
          ))}
          {item.requires.map((r) =>
            r.label ? <div key={r.issue}>{r.label}</div> : null,
          )}
        </div>
      ) : null}
      {liveSecs !== null ? (
        <div data-testid={`in-state-${id}`} className="text-xs text-slate-500">
          {formatDuration(liveSecs)}
        </div>
      ) : null}
    </button>
  );
  if (!ready) return card;
  // A button cannot nest in the card's button, so the card wraps both.
  return (
    <div data-testid={`card-${id}`} className="space-y-1">
      {card}
      <CloseEpic repo={item.repo} issue={item.issue} />
    </div>
  );
}

function CloseEpic({ repo, issue }: { repo: string; issue: number }) {
  const cmd = useCommand(repo);
  return (
    <div className="text-sm">
      <button
        type="button"
        disabled={cmd.busy || cmd.sent}
        onClick={() => cmd.send({ kind: "close_epic", payload: { issue } })}
        className="rounded border px-2 disabled:opacity-50"
      >
        Close
      </button>
      <CommandState phase={cmd.phase} error={cmd.error} />
    </div>
  );
}
