import { useQuery } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState } from "react";
import { holdPreview } from "../api";
import { useCommand, errorText } from "../useCommand";
import type { CommandInput, Hold, HoldScope } from "../types";

interface Props {
  repo: string;
  scope: HoldScope;
  target: number | null;
  /** The hold in place on this scope, when there is one. */
  held?: Hold;
}

/** "#12", "epic #10" or "the whole repo": how a scope reads in a sentence. */
export function scopeLabel(scope: HoldScope, target: number | null): string {
  if (scope === "repo") return "the whole repo";
  if (scope === "epic") return `epic #${target}`;
  return `#${target}`;
}

/** Hold or release one scope from the Board. Holding asks first and lists what it covers. */
export function HoldControl({ repo, scope, target, held }: Props) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [say, setSay] = useState("");
  const cancelRef = useRef<HTMLButtonElement>(null);
  const titleId = useId();
  const cmd = useCommand(repo);

  const preview = useQuery({
    queryKey: ["hold-preview", repo, scope, target],
    queryFn: () => holdPreview(repo, scope, target),
    enabled: open && !held,
    retry: false,
  });

  // Cancel is the default button, so a stray Enter does not place a hold.
  useEffect(() => {
    if (open && preview.data) cancelRef.current?.focus();
  }, [open, preview.data]);

  const label = scopeLabel(scope, target);
  const targetPart = target !== null ? { target } : {};

  function close() {
    setOpen(false);
    setReason("");
    setSay("");
  }

  function confirmHold() {
    const payload: Extract<CommandInput, { kind: "hold" }>["payload"] = {
      scope,
      ...targetPart,
      ...(reason.trim() ? { reason: reason.trim() } : {}),
      ...(say.trim() ? { say: say.trim() } : {}),
    };
    cmd.send({ kind: "hold", payload });
    close();
  }

  function release() {
    cmd.send({ kind: "release", payload: { scope, ...targetPart } });
  }

  const feedback = cmd.error ? (
    <p role="alert" className="hold-error">
      {cmd.error}
    </p>
  ) : null;

  if (held) {
    return (
      <div className="hold-control">
        <span className="hold-badge" title={`Hold on ${label}`}>
          Held
        </span>{" "}
        <span className="hold-detail">
          {scope} hold by {held.placed_by} at {held.placed_at}
          {held.reason ? `: ${held.reason}` : ""}
        </span>{" "}
        <button type="button" onClick={release} disabled={cmd.busy}>
          Release
        </button>
        {feedback}
      </div>
    );
  }

  const covers = preview.data?.covers ?? [];
  const running = covers.filter((c) => c.running);
  const notRunning = covers.filter((c) => !c.running);
  const alreadyHeld = covers.filter((c) => c.held_by.length > 0);

  return (
    <div className="hold-control">
      <button type="button" onClick={() => setOpen(true)} disabled={cmd.busy}>
        Hold
      </button>
      {feedback}
      {open && preview.isError ? (
        <div role="dialog" aria-labelledby={titleId}>
          <h2 id={titleId}>Hold {label}?</h2>
          <p role="alert">Could not load the preview: {errorText(preview.error)}</p>
          <button type="button" onClick={close}>
            Cancel
          </button>
        </div>
      ) : null}
      {open && preview.data ? (
        <div
          role="dialog"
          aria-modal="true"
          aria-labelledby={titleId}
          onKeyDown={(e) => {
            if (e.key === "Escape") close();
          }}
        >
          <h2 id={titleId}>Hold {label}?</h2>
          <p>
            {covers.length} {covers.length === 1 ? "ticket" : "tickets"} covered
          </p>
          <section>
            <h3>Running now (will stop after the current step)</h3>
            <ul>
              {running.map((c) => (
                <li key={c.issue}>
                  #{c.issue} {c.title}
                </li>
              ))}
            </ul>
          </section>
          <section>
            <h3>Not running (will not start until released)</h3>
            <ul>
              {notRunning.map((c) => (
                <li key={c.issue}>
                  #{c.issue} {c.title}
                </li>
              ))}
            </ul>
          </section>
          <section>
            <h3>Already held</h3>
            <ul>
              {alreadyHeld.map((c) => (
                <li key={c.issue}>
                  #{c.issue} {c.title}
                </li>
              ))}
            </ul>
          </section>
          <label>
            Reason (optional)
            <input
              type="text"
              value={reason}
              onChange={(e) => setReason(e.target.value)}
            />
          </label>
          <label>
            Message to every ticket (optional)
            <input
              type="text"
              value={say}
              onChange={(e) => setSay(e.target.value)}
            />
          </label>
          <div>
            <button ref={cancelRef} type="button" onClick={close}>
              Cancel
            </button>{" "}
            <button type="button" onClick={confirmHold}>
              Confirm
            </button>
          </div>
        </div>
      ) : null}
    </div>
  );
}
