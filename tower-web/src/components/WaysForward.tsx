import type { ReactNode } from "react";
import type { NeedsEntry, RecheckResult, StopAction } from "../types";
import { CopyFlowCommand } from "./CopyFlowCommand";
import { PutAway } from "./PutAway";
import { RaiseLimit, RecheckButton, ResumeWithNote } from "./StopActionForms";

/** Classes a recheck or a note cannot move: a dead driver is not stopped, and a held flow is refused. */
const NO_RECHECK = new Set(["driver-died", "held"]);

function evidenceText(evidence: unknown): string {
  if (evidence == null || evidence === "") return "";
  if (typeof evidence === "string") return evidence;
  try {
    return JSON.stringify(evidence);
  } catch {
    return String(evidence);
  }
}

/**
 * A prompt for a Claude session that fixes the stop by hand (#1398): the stop's facts, the worktree, and where
 * the logs are. It asks for a fix and a commit only: no resume, merge or push, so the human still decides.
 */
export function claudePrompt(entry: NeedsEntry): string {
  const lines = [
    `A flow3 ticket stopped and needs a fix by hand: ${entry.repo} #${entry.issue}${entry.title ? ` (${entry.title})` : ""}.`,
    `Stage: ${entry.stage ?? "unknown"}. Stop class: ${entry.cls ?? "unknown"}.`,
  ];
  if (entry.copy?.headline) lines.push(`In short: ${entry.copy.headline}`);
  if (entry.copy?.what_happened)
    lines.push(`What happened: ${entry.copy.what_happened}`);
  if (entry.reason) lines.push(`flow3's reason: ${entry.reason}`);
  const evidence = evidenceText(entry.evidence);
  if (evidence) lines.push(`Evidence: ${evidence}`);
  if (entry.last_refusal) lines.push(`Last refusal: ${entry.last_refusal}`);
  if (entry.worktree) lines.push(`Worktree: ${entry.worktree}`);
  if (entry.dirty?.length)
    lines.push(`Uncommitted files there: ${entry.dirty.join(", ")}`);
  if (entry.flow_dir)
    lines.push(
      `Flow folder (events.jsonl, checks/, driver.log): ${entry.flow_dir}`,
    );
  const r = entry.recheck;
  if (r) {
    lines.push(`A recheck at ${r.at} ran \`${r.command}\`: ${r.summary}.`);
    if (r.first_errors.length)
      lines.push(`First errors:\n${r.first_errors.join("\n")}`);
    if (r.output) lines.push(`Recheck output: ${r.output}`);
  }
  lines.push(
    "Work only in that worktree. Find the cause, fix it and commit. Do not resume the flow, merge or push; " +
      "say what you changed so I can resume it.",
  );
  return lines.join("\n");
}

function RecheckLine(props: { result: RecheckResult }) {
  const { result } = props;
  return (
    <div
      className={`rounded border px-2 py-1 text-sm ${result.ok ? "border-green-300 bg-green-50 text-green-900" : "border-amber-300 bg-amber-50 text-amber-900"}`}
      data-testid="recheck-result"
    >
      <p>
        Recheck: <strong>{result.summary}</strong>
      </p>
      {result.first_errors.length > 0 ? (
        <pre className="mt-1 whitespace-pre-wrap text-xs">
          {result.first_errors.join("\n")}
        </pre>
      ) : null}
    </div>
  );
}

/** For an entry from a server that sends no actions: what this card offered before it did. */
function fallbackActions(entry: NeedsEntry): StopAction[] {
  const make = (kind: string, label: string, effect: string): StopAction => ({
    kind,
    label,
    effect,
    recommended: false,
  });
  const prompt = make(
    "claude_prompt",
    "Copy a Claude prompt",
    "Copies this stop's facts for a Claude session that fixes it by hand. Nothing runs.",
  );
  if (NO_RECHECK.has(entry.cls ?? "")) return [prompt];
  return [
    make(
      "recheck",
      "Recheck",
      "Runs the fast check again in the worktree. No model call, and the ticket is not resumed.",
    ),
    make(
      "resume_note",
      "Resume with a note",
      "Saves your note as a direction for every later step, then resumes.",
    ),
    prompt,
  ];
}

/** The control for one known action, or null for a kind this page has no button for. */
function control(
  action: StopAction,
  entry: NeedsEntry,
  resume: ReactNode,
  disabled: boolean | undefined,
): ReactNode {
  const { repo, issue } = entry;
  if (action.unknown) return null;
  switch (action.kind) {
    case "recheck":
      return (
        <RecheckButton
          repo={repo}
          issue={issue}
          label={action.label}
          disabled={disabled}
        />
      );
    case "resume":
      return resume;
    case "resume_note":
      return (
        <ResumeWithNote
          repo={repo}
          issue={issue}
          label={action.label}
          note={action.note}
          disabled={disabled}
        />
      );
    case "raise_budget":
      return (
        <RaiseLimit
          repo={repo}
          issue={issue}
          label={action.label}
          usd={action.usd}
          disabled={disabled}
        />
      );
    case "abandon":
      return (
        <PutAway
          repo={repo}
          issue={issue}
          info={entry.put_away}
          disabled={disabled}
        />
      );
    case "claude_prompt":
      return (
        <CopyFlowCommand
          command={claudePrompt(entry)}
          label="Copy a Claude prompt for this stop"
          text={action.label}
          className="rounded border border-slate-400 px-3 py-1"
        />
      );
    default:
      return null;
  }
}

/**
 * The ways forward on a stop card (#1398): one row per action the stop carries (`entry.actions`, from flow3's
 * closed table), each with what it does shown before anything is sent. An action this page does not know is
 * shown without a button. When commits came after the stop, the card says the actions are older than the code and
 * puts Recheck first. `resume` is the card's own Resume control, which knows about uncommitted files; it is
 * always shown.
 */
export function WaysForward(props: {
  entry: NeedsEntry;
  resume: ReactNode;
  disabled?: boolean;
}) {
  const { entry, resume, disabled } = props;
  const given = entry.actions ?? fallbackActions(entry);
  const commits = entry.commits_since ?? 0;
  const recheck = given.find((a) => a.kind === "recheck" && !a.unknown);
  const old = commits > 0;
  const first = old && recheck ? recheck : given.find((a) => a.recommended);
  const actions =
    old && recheck ? [recheck, ...given.filter((a) => a !== recheck)] : given;
  const has = (kind: string) =>
    actions.some((a) => a.kind === kind && !a.unknown);
  return (
    <div className="space-y-2" data-testid="ways-forward">
      {entry.recheck ? <RecheckLine result={entry.recheck} /> : null}
      {old ? (
        <p className="text-sm text-amber-800" data-testid="actions-old">
          These suggestions are older than the code: they were made
          {entry.made_at ? ` at ${entry.made_at.slice(0, 7)},` : ""} {commits}{" "}
          commit{commits === 1 ? "" : "s"} ago.
          {recheck ? " Recheck first." : ""}
        </p>
      ) : null}
      {has("resume") ? null : resume}
      <ul className="space-y-2">
        {actions.map((a) => (
          <li key={a.kind} className="space-y-1" data-testid={`way-${a.kind}`}>
            {control(a, entry, resume, disabled) ?? (
              <p className="text-sm">
                <strong>{a.label}</strong>{" "}
                <span className="text-slate-600">
                  Tower has no button for this.
                </span>
              </p>
            )}
            <p className="text-xs text-slate-600">
              {a === first ? (
                <strong className="text-green-800">
                  {old && recheck ? "Do this first. " : "Recommended. "}
                </strong>
              ) : null}
              {a.effect}
            </p>
          </li>
        ))}
      </ul>
      {has("abandon") ? null : (
        <PutAway
          repo={entry.repo}
          issue={entry.issue}
          info={entry.put_away}
          disabled={disabled}
        />
      )}
    </div>
  );
}
