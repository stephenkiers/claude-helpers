import { useState } from "react";

function shellQuote(text: string): string {
  return `'${text.replace(/'/g, "'\\''")}'`;
}

export function CopyFlowCommand(props: { worktree: string | null }) {
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
  if (!props.worktree) return null;
  const command = `cd ${shellQuote(props.worktree)} && claude`;
  return (
    <button
      type="button"
      aria-label="Copy command to open this flow in Claude"
      className="relative z-10 rounded border border-slate-300 px-2 py-1 text-xs"
      onClick={async () => {
        try {
          if (!navigator.clipboard) throw new Error("no clipboard");
          await navigator.clipboard.writeText(command);
          setState("copied");
        } catch {
          setState("failed");
        }
      }}
    >
      {state === "copied"
        ? "Copied"
        : state === "failed"
          ? "Copy failed"
          : "Copy"}
    </button>
  );
}
