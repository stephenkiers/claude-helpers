import { useCommand } from "../useCommand";
import { CommandState } from "./CommandState";

/** The button that closes an epic whose requirements are all met. */
export function CloseEpic({ repo, issue }: { repo: string; issue: number }) {
  const cmd = useCommand(repo);
  return (
    <div className="text-sm">
      <button
        type="button"
        disabled={cmd.busy || cmd.sent}
        onClick={() => cmd.send({ kind: "close_epic", payload: { issue } })}
        className="rounded border px-2 disabled:opacity-50"
      >
        Close issue #{issue}
      </button>
      <CommandState
        phase={cmd.phase}
        error={cmd.error}
        doing="Closing an epic"
        place={{ kind: "ticket", repo, issue }}
        dismiss={{ kind: "reset", run: cmd.reset }}
      />
    </div>
  );
}
