import type { ReactNode } from "react";
import { currentToken } from "../api";
import { type ErrorPlace, errorCommand } from "../claudePrompts";
import { dismissError, useDismissed } from "../dismissStore";
import { useKnownPaths } from "../knownPaths";
import { CopyFlowCommand } from "./CopyFlowCommand";

/**
 * How an error goes away when the person dismisses it. `reset` forgets a failed action. `hide` is for an error the
 * server still reports: it stays hidden until the server shows it went away (see dismissStore.ts). Neither one asks
 * the server for anything.
 */
export type Dismiss =
  | { kind: "reset"; run: () => void }
  | { kind: "hide"; id: string };

const BUTTON =
  "relative z-10 rounded border border-slate-300 bg-white px-2 py-0.5 text-xs text-slate-700";

/** The one way Tower shows an error (#1564): the message, a copied command that opens Claude on it, and a dismiss. */
export function ErrorNotice(props: {
  message: string;
  /** What the person was doing or looking at, as a short fixed phrase. */
  doing: string;
  place: ErrorPlace;
  dismiss: Dismiss;
  /** What the code disables because of this error, and why. */
  blocked?: string;
  /** `inline` renders only elements that may sit inside a span or a list item. */
  variant?: "block" | "inline";
  /** Shown instead once the error is dismissed, where nothing else would say why the place is empty. */
  fallback?: ReactNode;
}) {
  const { message, dismiss, variant = "block" } = props;
  const paths = useKnownPaths();
  const hidden = useDismissed(
    dismiss.kind === "hide" ? dismiss.id : null,
    message,
  );
  if (hidden) return props.fallback ?? null;
  const { command, hasFolder } = errorCommand({
    message,
    doing: props.doing,
    place: props.place,
    blocked: props.blocked,
    paths,
    secrets: [currentToken()],
  });
  const Wrap = variant === "inline" ? "span" : "div";
  const Message = variant === "inline" ? "span" : "p";
  return (
    <Wrap
      className={
        variant === "inline"
          ? "inline-flex max-w-full flex-wrap items-baseline gap-2"
          : "space-y-1"
      }
    >
      <Message
        role="alert"
        className="min-w-0 text-sm whitespace-pre-wrap break-words text-red-700"
      >
        {message}
      </Message>
      {props.blocked ? (
        <Message className="text-xs text-slate-700">{props.blocked}</Message>
      ) : null}
      <span className="flex flex-wrap items-center gap-2">
        <CopyFlowCommand
          command={command}
          label="Copy Claude prompt"
          text="Copy Claude prompt"
          className={BUTTON}
        />
        <button
          type="button"
          className={BUTTON}
          onClick={() => {
            if (dismiss.kind === "hide") dismissError(dismiss.id, message);
            else dismiss.run();
          }}
        >
          Dismiss
        </button>
        {hasFolder ? null : (
          <span className="text-xs text-slate-600">
            Tower doesn't know the folder, so this command has no cd. Run it
            from the right folder.
          </span>
        )}
      </span>
    </Wrap>
  );
}
