import { useState } from "react";

export function CopyFlowCommand(props: {
  command: string | null;
  label?: string;
  text?: string;
  className?: string;
}) {
  const [state, setState] = useState<"idle" | "copied" | "failed">("idle");
  const { command } = props;
  if (!command) return null;
  return (
    <button
      type="button"
      aria-label={props.label ?? "Copy command to open this flow in Claude"}
      className={
        props.className ??
        "relative z-10 rounded border border-slate-300 px-2 py-1 text-xs"
      }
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
          : (props.text ?? "Copy")}
    </button>
  );
}
