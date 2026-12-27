import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { getCommand, postCommand, stepPrompt } from "../api";
import { readStepDraft, stepDraftKey, writeStepDraft } from "../drafts";
import { qk, useInvalidateSnapshot } from "../queries";
import type { HumanStep, HumanStepsView } from "../types";

/** Wording from the ticket, verbatim. */
const WHEN_LABEL: Record<HumanStep["when"], string> = {
  before_build: "before the build",
  before_merge: "before the merge",
};
const RESULT_PLACEHOLDER = "paste result here";
const MARK: Record<HumanStep["status"], string> = {
  open: "○",
  done: "✓",
  dropped: "✕",
};
const BUTTON =
  "rounded border border-slate-400 px-3 py-1 text-sm disabled:opacity-50";
const PRIMARY =
  "rounded bg-blue-600 px-3 py-1 text-sm text-white disabled:opacity-50";
const INPUT =
  "block w-full rounded border border-slate-400 bg-transparent px-2 py-1 text-sm";
const HINT = "text-xs text-slate-500";
const ERROR = "text-sm text-red-600";
const BADGE = "rounded-full px-2 py-0.5 text-xs";
const SAVED_OK = ["ok", "dry_run"];
const SAVE_FAILED = ["error", "rejected", "expired"];

type Build = "build" | "steps_only" | "dont_build";
const BUILD_CHOICES: { value: Build; label: string }[] = [
  { value: "build", label: "Build it" },
  { value: "steps_only", label: "Only these steps" },
  { value: "dont_build", label: "Don't build" },
];

/** A command in flight for one step (or the panel): its id once flow3 has taken it. */
type Pending = {
  kind: string;
  id?: string;
  error?: string;
  clearText?: string;
  /** The step's status when the command started; the row stays "saving" until the snapshot shows a different one. */
  from?: string;
  /** flow3 has saved the command; the screen is waiting for the snapshot to show it. */
  saved?: boolean;
};

/** How long a saved command may wait for the snapshot to show it before the row goes back to normal, in ms. */
const SETTLE_MS = 20000;

function messageOf(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

/**
 * The Tower board card's label for a ticket with human steps: "your turn (1/3)", counting steps done or dropped.
 * No count when there are no steps yet (only the panel waits).
 */
export function yourTurnLabel(view: HumanStepsView): string {
  if (view.total === 0) return "your turn";
  return `your turn (${view.done + view.dropped}/${view.total})`;
}

export function HumanSteps({
  repo,
  issue,
  view,
}: {
  repo: string;
  issue: number;
  view: HumanStepsView;
}) {
  const [pending, setPending] = useState<Record<string, Pending>>({});
  const [texts, setTexts] = useState<Record<string, string>>({});
  const refreshSnapshot = useInvalidateSnapshot();
  const proposal = view.proposal;
  const waiting = proposal !== null;
  // The last open step of a steps-only ticket, with none done, asks how the ticket ends.
  const askFinish = view.steps_only && view.open === 1 && view.done === 0;

  function textOf(stepId: string): string {
    return texts[stepId] ?? readStepDraft(stepDraftKey(repo, issue, stepId));
  }
  function setText(stepId: string, value: string) {
    setTexts((t) => ({ ...t, [stepId]: value }));
    writeStepDraft(stepDraftKey(repo, issue, stepId), value);
  }

  /** Start a command for one slot (a step id or "panel"); each slot waits on its own. */
  function track(
    slot: string,
    kind: string,
    start: () => Promise<{ id: string }>,
    clearText?: string,
    from?: string,
  ) {
    setPending((p) => ({ ...p, [slot]: { kind, clearText, from } }));
    start().then(
      ({ id }) =>
        setPending((p) => ({ ...p, [slot]: { kind, clearText, from, id } })),
      (err: unknown) =>
        setPending((p) => ({ ...p, [slot]: { kind, error: messageOf(err) } })),
    );
  }

  // Ask flow3 whether each command in flight has been saved. The typed text goes only after the save is confirmed.
  useEffect(() => {
    const live = Object.entries(pending).flatMap(([slot, p]) =>
      p.id && !p.error && !p.saved ? [{ slot, p, id: p.id }] : [],
    );
    if (live.length === 0) return;
    const timer = setInterval(() => {
      for (const { slot, p, id } of live) {
        getCommand(repo, id).then(
          (rec) => {
            if (!rec) return;
            if (SAVED_OK.includes(rec.status)) {
              const cleared = p.clearText;
              if (cleared) {
                const key = stepDraftKey(repo, issue, cleared);
                setTexts((t) => ({ ...t, [cleared]: "" }));
                writeStepDraft(key, "");
              }
              // Keep the row "saving" until the snapshot shows the change, so it never flashes back to its old buttons.
              setPending((cur) => ({ ...cur, [slot]: { ...p, saved: true } }));
              void refreshSnapshot();
            } else if (SAVE_FAILED.includes(rec.status)) {
              setPending((cur) => ({
                ...cur,
                [slot]: {
                  kind: p.kind,
                  error: rec.detail ?? "flow3 did not save this",
                },
              }));
            }
          },
          () => undefined,
        );
      }
    }, 1000);
    return () => clearInterval(timer);
  }, [pending, repo, issue, refreshSnapshot]);

  // A saved command is settled once its step shows a new status (or the panel is gone), or after SETTLE_MS.
  useEffect(() => {
    const saved = Object.entries(pending).filter(([, p]) => p.saved);
    if (saved.length === 0) return;
    const settled = saved
      .filter(([slot, p]) =>
        slot === "panel"
          ? view.proposal === null
          : view.steps.find((s) => s.id === slot)?.status !== p.from,
      )
      .map(([slot]) => slot);
    const drop = (slots: string[]) =>
      setPending((cur) => {
        const next = { ...cur };
        for (const slot of slots) delete next[slot];
        return next;
      });
    if (settled.length > 0) {
      drop(settled);
      return;
    }
    const timer = setTimeout(
      () => drop(saved.map(([slot]) => slot)),
      SETTLE_MS,
    );
    return () => clearTimeout(timer);
  }, [pending, view]);

  const total = view.total;
  const count = `${view.done} of ${view.total} done${view.dropped ? `, ${view.dropped} dropped` : ""}`;
  const heading =
    total === 1
      ? "You need to do this 1 thing"
      : `You need to do these ${total} things`;
  const collapsed = `${total} ${total === 1 ? "thing" : "things"} for you to do, ${view.done} done`;
  // With only the panel waiting there is nothing to count yet.
  const panelOnly = total === 0 && waiting;
  // Only a flow parked before the build carries on by itself; a merge card never says so.
  const resuming =
    view.gate === "before_build" &&
    !waiting &&
    total > 0 &&
    !view.steps.some(
      (s) =>
        s.status === "open" && (view.steps_only || s.when === "before_build"),
    );

  return (
    <details
      className="human-steps mt-2 space-y-2 rounded border border-slate-300 p-3"
      open
    >
      <summary className="cursor-pointer text-sm">
        <span className="mr-1 rounded bg-blue-100 px-1.5 py-0.5 text-xs font-semibold text-blue-800">
          your turn
        </span>{" "}
        {panelOnly ? null : collapsed}
      </summary>
      {!panelOnly && (
        <div className="flex flex-wrap items-baseline gap-x-3">
          <h3 className="font-semibold">{heading}</h3>
          <p className={HINT}>{count}</p>
        </div>
      )}

      {view.notes.map((note, i) => (
        <p
          key={i}
          className="human-steps-note rounded bg-amber-50 px-2 py-1 text-sm text-amber-800"
        >
          {note}
        </p>
      ))}

      {proposal && (
        <Panel
          repo={repo}
          issue={issue}
          found={proposal.found}
          preselect={proposal.preselect_build}
          more={proposal.more}
          error={pending.panel?.error}
          saving={!!pending.panel && !pending.panel.error}
          onConfirm={(keep, build) =>
            track("panel", "step_confirm", () =>
              postCommand(repo, "step_confirm", { repo, issue, keep, build }),
            )
          }
        />
      )}

      <ol className="human-steps-list space-y-2">
        {view.steps.map((step) => {
          const p = pending[step.id];
          return (
            <StepRow
              key={step.id}
              repo={repo}
              issue={issue}
              step={step}
              waiting={waiting}
              locked={
                view.gate === "before_build" &&
                !view.steps_only &&
                step.when === "before_merge"
              }
              askFinish={askFinish}
              text={textOf(step.id)}
              onText={(value) => setText(step.id, value)}
              saving={!!p && !p.error}
              error={p?.error}
              onDone={(result) =>
                track(
                  step.id,
                  "step_done",
                  () =>
                    postCommand(repo, "step_done", {
                      repo,
                      issue,
                      step: step.id,
                      ...(step.asks ? { result } : {}),
                    }),
                  step.asks ? step.id : undefined,
                  step.status,
                )
              }
              onDrop={(reason, outcome) =>
                track(
                  step.id,
                  "step_drop",
                  () =>
                    postCommand(repo, "step_drop", {
                      repo,
                      issue,
                      step: step.id,
                      reason,
                      ...(outcome ? { outcome } : {}),
                    }),
                  undefined,
                  step.status,
                )
              }
              onReopen={() =>
                track(
                  step.id,
                  "step_reopen",
                  () =>
                    postCommand(repo, "step_reopen", {
                      repo,
                      issue,
                      step: step.id,
                    }),
                  undefined,
                  step.status,
                )
              }
            />
          );
        })}
      </ol>

      {resuming && (
        <p className="human-steps-resuming text-sm font-semibold text-green-700">
          All done, resuming
        </p>
      )}
    </details>
  );
}

function Panel(props: {
  repo: string;
  issue: number;
  found: {
    id: string;
    text: string;
    asks: string | null;
    when: HumanStep["when"];
  }[];
  preselect: boolean;
  more: boolean;
  error?: string;
  saving: boolean;
  onConfirm: (keep: string[], build: Build) => void;
}) {
  const [removed, setRemoved] = useState<string[]>([]);
  const [build, setBuild] = useState<Build | null>(
    props.preselect ? "build" : null,
  );
  const kept = props.found.filter((f) => !removed.includes(f.id));

  return (
    <section className="human-steps-panel space-y-2 rounded border border-slate-400 p-3 text-sm">
      {props.found.length > 0 && (
        <>
          <h4 className="font-semibold">The check found these steps</h4>
          <ul className="space-y-1">
            {kept.map((f) => (
              <li key={f.id} className="flex flex-wrap items-center gap-2">
                <span>{f.text}</span>{" "}
                <span className={`${BADGE} bg-slate-100 text-slate-700`}>
                  {WHEN_LABEL[f.when]}
                </span>
                {f.asks && <span className={HINT}> Bring back: {f.asks}</span>}{" "}
                <button
                  type="button"
                  className={BUTTON}
                  onClick={() => setRemoved([...removed, f.id])}
                >
                  Remove
                </button>
              </li>
            ))}
          </ul>
          {removed.length > 0 && (
            <p>
              {`${removed.length} removed `}
              <button
                type="button"
                className={BUTTON}
                onClick={() => setRemoved([])}
              >
                Put back all
              </button>
            </p>
          )}
        </>
      )}
      {props.more && <p>More steps were found than are shown.</p>}

      <fieldset className="space-y-1">
        <legend className="font-semibold">
          Is there also something to build?
        </legend>
        {BUILD_CHOICES.map((c) => (
          <label key={c.value} className="block">
            <input
              type="radio"
              name={`build-${props.repo}-${props.issue}`}
              checked={build === c.value}
              onChange={() => setBuild(c.value)}
            />{" "}
            {c.label}
          </label>
        ))}
      </fieldset>
      <button
        type="button"
        className={PRIMARY}
        disabled={build === null || props.saving}
        onClick={() =>
          build &&
          props.onConfirm(
            kept.map((f) => f.id),
            build,
          )
        }
      >
        Confirm
      </button>
      {props.error && (
        <p role="alert" className={ERROR}>
          {props.error}
        </p>
      )}
    </section>
  );
}

function StepRow(props: {
  repo: string;
  issue: number;
  step: HumanStep;
  waiting: boolean;
  /** A before-the-merge step while the flow is still parked before the build: nothing exists to do it against. */
  locked: boolean;
  askFinish: boolean;
  text: string;
  onText: (value: string) => void;
  saving: boolean;
  error?: string;
  onDone: (result: string) => void;
  onDrop: (reason: string, outcome?: "finished" | "not_happening") => void;
  onReopen: () => void;
}) {
  const { step } = props;
  const [dropOpen, setDropOpen] = useState(false);
  const [reason, setReason] = useState("");
  const [askOutcome, setAskOutcome] = useState(false);
  const [copied, setCopied] = useState(false);
  const [promptText, setPromptText] = useState<string | null>(null);
  const [promptError, setPromptError] = useState<string | null>(null);
  const hintId = `result-hint-${step.id}`;

  // The prompt loads when the checklist opens, so a click can copy at once.
  const prompt = useQuery({
    queryKey: qk.stepPrompt(props.repo, props.issue, step.id),
    queryFn: async () =>
      (await stepPrompt(props.repo, props.issue, step.id)).prompt,
    enabled: step.status === "open",
  });

  const needsResult = step.asks !== null && props.text.trim() === "";

  async function copyPrompt() {
    setCopied(false);
    setPromptText(null);
    setPromptError(null);
    try {
      const text =
        prompt.data ??
        (await stepPrompt(props.repo, props.issue, step.id)).prompt;
      try {
        await navigator.clipboard.writeText(text);
        setCopied(true);
      } catch {
        setPromptText(text);
      }
    } catch (err) {
      setPromptError(messageOf(err));
    }
  }

  function confirmDrop() {
    if (!reason.trim()) return;
    if (props.askFinish) setAskOutcome(true);
    else dropWith();
  }
  function dropWith(outcome?: "finished" | "not_happening") {
    props.onDrop(reason.trim(), outcome);
    setDropOpen(false);
    setAskOutcome(false);
  }

  return (
    <li
      className={`human-step human-step-${step.status} rounded border border-slate-300 text-sm ${step.status === "open" ? "space-y-2 p-3" : "flex flex-wrap items-center gap-x-3 gap-y-1 px-3 py-1.5 text-slate-500"}`}
    >
      <div className="flex flex-wrap items-center gap-2">
        <span
          aria-hidden="true"
          title="Status only. Press Done to finish this step."
          className="text-lg leading-none"
        >
          {MARK[step.status]}
        </span>{" "}
        <span
          className={`font-semibold ${step.status === "dropped" ? "line-through" : ""}`}
        >
          {step.text}
        </span>{" "}
        <span
          className={`${BADGE} ${step.when === "before_build" ? "bg-amber-100 text-amber-800" : "bg-slate-100 text-slate-700"}`}
        >
          {WHEN_LABEL[step.when]}
        </span>
        {step.source === "check" && (
          <span className={`${BADGE} bg-blue-50 text-blue-800`}>
            {" "}
            found by the check
          </span>
        )}
        {step.ticked_in_issue && (
          <span className={`${BADGE} bg-green-50 text-green-800`}>
            {" "}
            ticked in the issue
          </span>
        )}
        {!step.in_issue && (
          <span className={`${BADGE} bg-amber-50 text-amber-800`}>
            {" "}
            no longer in the issue
          </span>
        )}
      </div>
      {step.asks && <p className={HINT}> Bring back: {step.asks}</p>}

      {step.status === "open" && (
        <div className="space-y-2">
          {step.asks && (
            <div className="space-y-1">
              <textarea
                className={`${INPUT} min-h-20`}
                placeholder={RESULT_PLACEHOLDER}
                aria-label={`Result for: ${step.text}`}
                value={props.text}
                onChange={(e) => props.onText(e.target.value)}
                aria-describedby={needsResult ? hintId : undefined}
                disabled={props.locked}
              />
              {needsResult && !props.locked && (
                <span id={hintId} className="text-xs text-amber-700">
                  Paste the result to finish
                </span>
              )}
              <p className={HINT}>
                Don&apos;t paste secrets. This stays on this machine and goes to
                the plan and build.
              </p>
            </div>
          )}
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              className={PRIMARY}
              disabled={props.saving || needsResult || props.locked}
              aria-describedby={needsResult ? hintId : undefined}
              onClick={() => props.onDone(props.text.trim())}
            >
              Done
            </button>{" "}
            <button
              type="button"
              className={BUTTON}
              disabled={props.saving || props.locked}
              onClick={() => void copyPrompt()}
            >
              Do it with Claude
            </button>{" "}
            <button
              type="button"
              className={BUTTON}
              disabled={props.waiting || props.saving}
              onClick={() => setDropOpen(true)}
            >
              Drop...
            </button>
            {props.locked && (
              <span className={HINT}>
                {" "}
                Available once the build is done. You can still drop it.
              </span>
            )}
            {props.waiting && (
              <span className={HINT}> Answer the question above first</span>
            )}
          </div>
          {copied && (
            <p className="text-sm text-green-700">
              Copied. Claude records the result after your yes.
            </p>
          )}
          {promptError && (
            <p role="alert" className={ERROR}>
              {promptError}
            </p>
          )}
          {promptText && (
            <textarea
              className={`${INPUT} min-h-24`}
              readOnly
              value={promptText}
              aria-label="Prompt for Claude"
            />
          )}

          {dropOpen && (
            <div className="space-y-2 rounded border border-slate-400 p-3">
              {!askOutcome ? (
                <>
                  <label className="block">
                    Reason{" "}
                    <input
                      type="text"
                      className={INPUT}
                      value={reason}
                      onChange={(e) => setReason(e.target.value)}
                    />
                  </label>
                  <button
                    type="button"
                    className={PRIMARY}
                    disabled={!reason.trim()}
                    onClick={confirmDrop}
                  >
                    Confirm
                  </button>{" "}
                  <button
                    type="button"
                    className={BUTTON}
                    onClick={() => setDropOpen(false)}
                  >
                    Cancel
                  </button>
                </>
              ) : (
                <>
                  <p>Is the ticket finished, or not happening?</p>
                  <button
                    type="button"
                    className={BUTTON}
                    onClick={() => dropWith("finished")}
                  >
                    Finished
                  </button>{" "}
                  <button
                    type="button"
                    className={BUTTON}
                    onClick={() => dropWith("not_happening")}
                  >
                    Not happening
                  </button>
                </>
              )}
            </div>
          )}
        </div>
      )}

      {step.status === "done" && (
        <div className="flex flex-wrap items-center gap-2">
          {step.via === "claude_session" && (
            <span className={HINT}>recorded by Claude after your yes</span>
          )}
          {step.stale && (
            <p className="rounded bg-amber-50 px-2 py-1 text-xs text-amber-800">
              The code changed since you did this
            </p>
          )}
          {step.can_reopen && (
            <button
              type="button"
              className={BUTTON}
              disabled={props.saving}
              onClick={props.onReopen}
            >
              Reopen
            </button>
          )}
        </div>
      )}

      {step.status === "dropped" && (
        <div className="flex flex-wrap items-center gap-2">
          {step.reason && <span>Dropped: {step.reason}</span>}{" "}
          <button
            type="button"
            className={BUTTON}
            disabled={!step.can_reopen || props.saving}
            onClick={props.onReopen}
          >
            Reopen
          </button>
        </div>
      )}

      {props.saving && <span className={HINT}> saving</span>}
      {props.error && (
        <p role="alert" className={ERROR}>
          {props.error}
        </p>
      )}
    </li>
  );
}
