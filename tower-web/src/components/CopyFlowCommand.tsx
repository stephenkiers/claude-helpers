import { useState } from "react";

/** Copies a command. When the browser refuses, it shows the command to copy by hand. */
export function CopyFlowCommand(props: {
  command: string | null;
  label?: string;
  text?: string;
  className?: string;
}) {
  const { command } = props;
  // Kept with its command, so another command starts fresh.
  const [last, setLast] = useState<{
    command: string;
    result: "copied" | "failed";
  } | null>(null);
  if (!command) return null;
  const result = last?.command === command ? last.result : null;
  return (
    <>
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
            setLast({ command, result: "copied" });
          } catch {
            setLast({ command, result: "failed" });
          }
        }}
      >
        {result === "copied"
          ? "Copied"
          : result === "failed"
            ? "Copy failed"
            : (props.text ?? "Copy")}
      </button>
      {result === "failed" ? (
        <textarea
          readOnly
          aria-label="Command to copy"
          rows={4}
          className="relative z-10 block w-full rounded border border-slate-300 bg-white p-1 font-mono text-xs text-slate-800"
          value={command}
          onFocus={(e) => e.currentTarget.select()}
        />
      ) : null}
    </>
  );
}
