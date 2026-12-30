import { useQuery } from "@tanstack/react-query";
import { useEffect, useId, useRef, useState } from "react";
import type { ErrorPlace } from "../claudePrompts";
import { queryErrorId } from "../dismissStore";
import { holdPreviewQuery, useReceipt } from "../queries";
import {
  type CommandInput,
  type Hold,
  type HoldPreview,
  type HoldScope,
  isPlacedHold,
} from "../types";
import { errorText, useCommand } from "../useCommand";
import { CommandState } from "./CommandState";
import { ErrorNotice } from "./ErrorNotice";
import { TicketTitle } from "./TicketTitle";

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

const BUTTON = "rounded border border-slate-400 px-3 py-1 disabled:opacity-50";
const PRIMARY = "rounded bg-blue-600 px-3 py-1 text-white disabled:opacity-50";
const PANEL = "mt-2 space-y-2 rounded border border-slate-400 p-3";
const INPUT = "block w-full rounded border border-slate-400 px-2 py-1";

function TicketList(props: {
  heading: string;
  tickets: HoldPreview["covers"];
}) {
  if (props.tickets.length === 0) return null;
  return (
    <section>
      <h3 className="font-semibold">{props.heading}</h3>
      <ul>
        {props.tickets.map((c) => (
          <li key={c.issue}>
            <TicketTitle
              variant="plain"
              issue={c.issue}
              title={c.title ?? ""}
            />
          </li>
        ))}
      </ul>
    </section>
  );
}

/** Hold or release one scope from the Board. Holding asks first and lists what it covers. */
export function HoldControl({ repo, scope, target, held }: Props) {
  const [open, setOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [say, setSay] = useState("");
  // What was last sent, so an accepted hold does not also disable the Release that replaces it.
  const [sentKey, setSentKey] = useState("");
  const triggerRef = useRef<HTMLButtonElement>(null);
  const cancelRef = useRef<HTMLButtonElement>(null);
  const titleId = useId();
  const cmd = useCommand(repo);
  const place: ErrorPlace =
    scope !== "repo" && target !== null
      ? { kind: "ticket", repo, issue: target }
      : { kind: "repo", repo };

  const preview = useQuery({
    ...holdPreviewQuery(repo, scope, target),
    enabled: open && !held,
    retry: false,
    // A background refetch would unmount the open form and move focus to Cancel.
    refetchOnWindowFocus: false,
    refetchOnReconnect: false,
  });

  const receiptId = cmd.record?.receipt_id ?? null;
  const receipt = useReceipt(repo, receiptId, {
    enabled: true,
    pollUntilData: false,
  });

  const view = !open
    ? "closed"
    : preview.isFetching
      ? "loading"
      : preview.isError
        ? "error"
        : preview.data
          ? "confirm"
          : "loading";

  // Cancel is the default button, so a stray Enter does not place a hold.
  useEffect(() => {
    if (view !== "closed") cancelRef.current?.focus();
  }, [view]);

  // The typed reason and message are kept until the hold is accepted, so a failed send loses nothing.
  const holdAccepted = cmd.sent && sentKey.startsWith("hold:");
  useEffect(() => {
    if (holdAccepted) {
      setReason("");
      setSay("");
    }
  }, [holdAccepted]);

  const label = scopeLabel(scope, target);
  const targetPart = target !== null ? { target } : {};
  const keyOf = (kind: "hold" | "release") => `${kind}:${scope}:${target}`;
  const unavailable = (kind: "hold" | "release") =>
    cmd.busy || (cmd.sent && sentKey === keyOf(kind));

  function close() {
    setOpen(false);
    triggerRef.current?.focus();
  }

  function cancel() {
    setReason("");
    setSay("");
    close();
  }

  function confirmHold() {
    const payload: Extract<CommandInput, { kind: "hold" }>["payload"] = {
      scope,
      ...targetPart,
      ...(reason.trim() ? { reason: reason.trim() } : {}),
      ...(say.trim() ? { say: say.trim() } : {}),
    };
    setSentKey(keyOf("hold"));
    cmd.send({ kind: "hold", payload });
    close();
  }

  function release() {
    setSentKey(keyOf("release"));
    cmd.send({ kind: "release", payload: { scope, ...targetPart } });
  }

  const feedback = (
    <>
      <CommandState
        phase={cmd.phase}
        error={cmd.error}
        doing="Holding or releasing work"
        place={place}
        dismiss={{ kind: "reset", run: cmd.reset }}
      />
      {receipt.data?.output ? (
        <pre className="whitespace-pre-wrap text-xs">{receipt.data.output}</pre>
      ) : null}
    </>
  );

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
        <button
          type="button"
          className={BUTTON}
          onClick={release}
          disabled={unavailable("release")}
        >
          Release
        </button>
        {feedback}
      </div>
    );
  }

  const covers = preview.data?.covers ?? [];
  const running = covers.filter((c) => c.running);
  // A shutdown's hold ends by itself, so it does not make a ticket "already held".
  const alreadyHeld = covers.filter(
    (c) => !c.running && c.held_by.some(isPlacedHold),
  );
  const notRunning = covers.filter(
    (c) => !c.running && !c.held_by.some(isPlacedHold),
  );

  const cancelButton = (
    <button
      ref={cancelRef}
      type="button"
      className={BUTTON}
      onClick={cancel}
      onKeyDown={(e) => {
        if (e.key === "Escape") cancel();
      }}
    >
      Cancel
    </button>
  );

  return (
    <div className="hold-control">
      <button
        ref={triggerRef}
        type="button"
        className={BUTTON}
        onClick={() => setOpen(true)}
        disabled={unavailable("hold")}
      >
        Hold
      </button>
      {feedback}
      {view === "loading" ? (
        <section className={PANEL} aria-labelledby={titleId}>
          <h2 id={titleId}>Hold {label}?</h2>
          <p>Loading preview...</p>
          {cancelButton}
        </section>
      ) : null}
      {view === "error" ? (
        <div role="dialog" aria-labelledby={titleId} className={PANEL}>
          <h2 id={titleId}>Hold {label}?</h2>
          <ErrorNotice
            message={`Could not load the preview: ${errorText(preview.error)}`}
            doing="Previewing a hold"
            place={place}
            dismiss={{
              kind: "hide",
              id: queryErrorId(holdPreviewQuery(repo, scope, target).queryKey),
            }}
            fallback={<p>No preview.</p>}
          />
          {cancelButton}
        </div>
      ) : null}
      {view === "confirm" ? (
        <div
          role="dialog"
          aria-labelledby={titleId}
          className={PANEL}
          onKeyDown={(e) => {
            if (e.key === "Escape") cancel();
          }}
        >
          <h2 id={titleId} className="font-semibold">
            Hold {label}?
          </h2>
          <p>
            {covers.length} {covers.length === 1 ? "ticket" : "tickets"} covered
          </p>
          <TicketList
            heading="Running now (will stop after the current step)"
            tickets={running}
          />
          <TicketList
            heading="Not running (will not start until released)"
            tickets={notRunning}
          />
          <TicketList heading="Already held" tickets={alreadyHeld} />
          <label className="block">
            Reason (optional)
            <input
              type="text"
              className={INPUT}
              value={reason}
              onChange={(e) => setReason(e.target.value)}
            />
          </label>
          <label className="block">
            Message to every ticket that already has a flow (optional)
            <input
              type="text"
              className={INPUT}
              value={say}
              onChange={(e) => setSay(e.target.value)}
            />
          </label>
          <div>
            <button
              ref={cancelRef}
              type="button"
              className={BUTTON}
              onClick={cancel}
            >
              Cancel
            </button>{" "}
            <button type="button" className={PRIMARY} onClick={confirmHold}>
              Confirm
            </button>
          </div>
        </div>
      ) : null}
    </div>
  );
}
