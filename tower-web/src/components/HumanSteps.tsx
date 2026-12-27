import { useQuery } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { getCommand, postCommand, stepPrompt } from "../api";
import { readStepDraft, stepDraftKey, writeStepDraft } from "../drafts";
import type { HumanStep, HumanStepsView } from "../types";

/** Wording from the ticket, verbatim. */
const WHEN_LABEL: Record<HumanStep["when"], string> = {
  before_build: "before the build",
  before_merge: "before the merge",
};
const RESULT_PLACEHOLDER = "paste result here";
const MARK: Record<HumanStep["status"], string> = {
  open: "☐",
  done: "☑",
  dropped: "☒",
};
const SAVED_OK = ["ok", "dry_run"];
const SAVE_FAILED = ["error", "rejected", "expired"];

type Build = "build" | "steps_only" | "dont_build";
const BUILD_CHOICES: { value: Build; label: string }[] = [
  { value: "build", label: "Build it" },
  { value: "steps_only", label: "Only these steps" },
  { value: "dont_build", label: "Don't build" },
];

/** A command in flight for one step (or the panel): its id once flow3 has taken it. */
type Pending = { kind: string; id?: string; error?: string; clearText?: string };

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
  ) {
    setPending((p) => ({ ...p, [slot]: { kind, clearText } }));
    start().then(
      ({ id }) =>
        setPending((p) => ({ ...p, [slot]: { kind, clearText, id } })),
      (err: unknown) =>
        setPending((p) => ({ ...p, [slot]: { kind, error: messageOf(err) } })),
    );
  }

  // Ask flow3 whether each command in flight has been saved. The typed text goes only after the save is confirmed.
  useEffect(() => {
    const live = Object.entries(pending).filter(([, p]) => p.id && !p.error);
    if (live.length === 0) return;
    const timer = setInterval(() => {
      for (const [slot, p] of live) {
        getCommand(repo, p.id!).then((rec) => {
          if (!rec) return;
          if (SAVED_OK.includes(rec.status)) {
            if (p.clearText) {
              const key = stepDraftKey(repo, issue, p.clearText);
              setTexts((t) => ({ ...t, [p.clearText!]: "" }));
              writeStepDraft(key, "");
            }
            setPending((cur) => {
              const next = { ...cur };
              delete next[slot];
              return next;
            });
          } else if (SAVE_FAILED.includes(rec.status)) {
            setPending((cur) => ({
              ...cur,
              [slot]: {
                kind: p.kind,
                error: rec.detail ?? "flow3 did not save this",
              },
            }));
          }
        }, () => undefined);
      }
    }, 1000);
    return () => clearInterval(timer);
  }, [pending, repo, issue]);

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
      (s) => s.status === "open" && (view.steps_only || s.when === "before_build"),
    );

  return (
    <details className="human-steps" open>
      <summary>
        <span className="tag">your turn</span> {panelOnly ? null : collapsed}
      </summary>
      {!panelOnly && (
        <>
          <h3>{heading}</h3>
          <p>{count}</p>
        </>
      )}

      {view.notes.map((note, i) => (
        <p key={i} className="human-steps-note">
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
              postCommand(repo, "step_confirm", { issue, keep, build }),
            )
          }
        />
      )}

      <ol className="human-steps-list">
        {view.steps.map((step) => {
          const p = pending[step.id];
          return (
            <StepRow
              key={step.id}
              repo={repo}
              issue={issue}
              step={step}
              waiting={waiting}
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
                      issue,
                      step: step.id,
                      ...(step.asks ? { result } : {}),
                    }),
                  step.asks ? step.id : undefined,
                )
              }
              onDrop={(reason, outcome) =>
                track(step.id, "step_drop", () =>
                  postCommand(repo, "step_drop", {
                    issue,
                    step: step.id,
                    reason,
                    ...(outcome ? { outcome } : {}),
                  }),
                )
              }
              onReopen={() =>
                track(step.id, "step_reopen", () =>
                  postCommand(repo, "step_reopen", { issue, step: step.id }),
                )
              }
            />
          );
        })}
      </ol>

      {resuming && <p className="human-steps-resuming">All done, resuming</p>}
    </details>
  );
}

function Panel(props: {
  repo: string;
  issue: number;
  found: { id: string; text: string; asks: string | null; when: HumanStep["when"] }[];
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
    <section className="human-steps-panel">
      {props.found.length > 0 && (
        <>
          <h4>The check found these steps</h4>
          <ul>
            {kept.map((f) => (
              <li key={f.id}>
                <span>{f.text}</span>{" "}
                <span>{WHEN_LABEL[f.when]}</span>
                {f.asks && <span> Bring back: {f.asks}</span>}{" "}
                <button
                  type="button"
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
              <button type="button" onClick={() => setRemoved([])}>
                Put back all
              </button>
            </p>
          )}
        </>
      )}
      {props.more && <p>More steps were found than are shown.</p>}

      <fieldset>
        <legend>Is there also something to build?</legend>
        {BUILD_CHOICES.map((c) => (
          <label key={c.value} style={{ display: "block" }}>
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
        disabled={build === null || props.saving}
        onClick={() => build && props.onConfirm(kept.map((f) => f.id), build)}
      >
        Confirm
      </button>
      {props.error && <p role="alert">{props.error}</p>}
    </section>
  );
}

function StepRow(props: {
  repo: string;
  issue: number;
  step: HumanStep;
  waiting: boolean;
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
    queryKey: ["step-prompt", props.repo, props.issue, step.id],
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
      const text = prompt.data ?? (await stepPrompt(props.repo, props.issue, step.id)).prompt;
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
    <li className={`human-step human-step-${step.status}`}>
      <span aria-hidden="true">{MARK[step.status]}</span>{" "}
      <span>{step.text}</span>{" "}
      <span>{WHEN_LABEL[step.when]}</span>
      {step.asks && <span> Bring back: {step.asks}</span>}
      {step.source === "check" && <span> found by the check</span>}
      {step.ticked_in_issue && <span> ticked in the issue</span>}
      {!step.in_issue && <span> no longer in the issue</span>}

      {step.status === "open" && (
        <div>
          {step.asks && (
            <div>
              <textarea
                placeholder={RESULT_PLACEHOLDER}
                aria-label={`Result for: ${step.text}`}
                value={props.text}
                onChange={(e) => props.onText(e.target.value)}
                aria-describedby={needsResult ? hintId : undefined}
              />
              {needsResult && <span id={hintId}>Paste the result to finish</span>}
              <p>
                Don&apos;t paste secrets. This stays on this machine and goes to the plan and build.
              </p>
            </div>
          )}
          <button
            type="button"
            disabled={props.saving || needsResult}
            aria-describedby={needsResult ? hintId : undefined}
            onClick={() => props.onDone(props.text.trim())}
          >
            Done
          </button>{" "}
          <button type="button" disabled={props.saving} onClick={() => void copyPrompt()}>
            Do it with Claude
          </button>{" "}
          <button
            type="button"
            disabled={props.waiting || props.saving}
            onClick={() => setDropOpen(true)}
          >
            Drop...
          </button>
          {props.waiting && <span> Answer the question above first</span>}
          {copied && <p>Copied. Claude records the result after your yes.</p>}
          {promptError && <p role="alert">{promptError}</p>}
          {promptText && (
            <textarea readOnly value={promptText} aria-label="Prompt for Claude" />
          )}

          {dropOpen && (
            <div>
              {!askOutcome ? (
                <>
                  <label>
                    Reason{" "}
                    <input
                      type="text"
                      value={reason}
                      onChange={(e) => setReason(e.target.value)}
                    />
                  </label>
                  <button type="button" disabled={!reason.trim()} onClick={confirmDrop}>
                    Confirm
                  </button>{" "}
                  <button type="button" onClick={() => setDropOpen(false)}>
                    Cancel
                  </button>
                </>
              ) : (
                <>
                  <p>Is the ticket finished, or not happening?</p>
                  <button type="button" onClick={() => dropWith("finished")}>
                    Finished
                  </button>{" "}
                  <button type="button" onClick={() => dropWith("not_happening")}>
                    Not happening
                  </button>
                </>
              )}
            </div>
          )}
        </div>
      )}

      {step.status === "done" && (
        <div>
          {step.via === "claude_session" && <span>recorded by Claude after your yes</span>}
          {step.stale && <p>The code changed since you did this</p>}
          {step.can_reopen && (
            <button type="button" disabled={props.saving} onClick={props.onReopen}>
              Reopen
            </button>
          )}
        </div>
      )}

      {step.status === "dropped" && (
        <div>
          {step.reason && <span>Dropped: {step.reason}</span>}{" "}
          <button
            type="button"
            disabled={!step.can_reopen || props.saving}
            onClick={props.onReopen}
          >
            Reopen
          </button>
        </div>
      )}

      {props.saving && <span> saving</span>}
      {props.error && <p role="alert">{props.error}</p>}
    </li>
  );
}
