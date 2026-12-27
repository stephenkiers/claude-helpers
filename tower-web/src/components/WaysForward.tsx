import { useState } from "react";
import type { NeedsEntry, RecheckResult } from "../types";
import { useCommand } from "../useCommand";
import { CommandState } from "./CommandState";
import { CopyFlowCommand } from "./CopyFlowCommand";
import { PutAway } from "./PutAway";

/** Classes a recheck or a note cannot move: a dead driver is not stopped, and a held flow is refused. */
const NO_RECHECK = new Set(["driver-died", "held"]);
const NOTE_MAX = 2000;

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

function RecheckButton(props: {
  repo: string;
  issue: number;
  disabled?: boolean;
}) {
  const { repo, issue, disabled } = props;
  const cmd = useCommand(repo);
  return (
    <div className="space-y-1">
      <button
        type="button"
        className="rounded border border-slate-400 px-3 py-1 disabled:opacity-50"
        disabled={disabled || cmd.busy || cmd.sent}
        onClick={() => cmd.send({ kind: "recheck", payload: { issue } })}
        title="Run the fast check again in the worktree. No model call; the flow is not resumed."
      >
        Recheck
      </button>
      <CommandState phase={cmd.phase} error={cmd.error} />
    </div>
  );
}

function ResumeWithNote(props: {
  repo: string;
  issue: number;
  disabled?: boolean;
}) {
  const { repo, issue, disabled } = props;
  const cmd = useCommand(repo);
  const [open, setOpen] = useState(false);
  const [text, setText] = useState("");
  if (!open)
    return (
      <button
        type="button"
        className="rounded border border-slate-400 px-3 py-1 disabled:opacity-50"
        disabled={disabled || cmd.busy || cmd.sent}
        onClick={() => setOpen(true)}
      >
        Resume with a note
      </button>
    );
  const note = text.trim();
  return (
    <div className="w-full space-y-1">
      <label className="block text-xs text-slate-600">
        A direction for every later step
        <textarea
          className="mt-1 block w-full rounded border border-slate-300 p-1 text-sm"
          rows={2}
          maxLength={NOTE_MAX}
          value={text}
          onChange={(e) => setText(e.target.value)}
        />
      </label>
      <div className="flex items-center gap-2">
        <button
          type="button"
          className="rounded border border-slate-400 px-3 py-1 disabled:opacity-50"
          disabled={disabled || cmd.busy || cmd.sent || !note}
          onClick={() =>
            cmd.send({ kind: "resume_note", payload: { issue, text: note } })
          }
        >
          Save note and resume
        </button>
        <button
          type="button"
          className="rounded border border-slate-300 px-3 py-1"
          disabled={cmd.busy || cmd.sent}
          onClick={() => setOpen(false)}
        >
          Cancel
        </button>
      </div>
      <CommandState phase={cmd.phase} error={cmd.error} />
    </div>
  );
}

/**
 * The ways forward on a stop card (#1398): Recheck (the fast check again, no model call), Resume with a note
 * (`say`, then resume), Copy a Claude prompt (the stop's facts, worktree and logs) and Put away (confirmed). The
 * copy action is always offered, so every stop has at least one action that can change its outcome.
 */
export function WaysForward(props: { entry: NeedsEntry; disabled?: boolean }) {
  const { entry, disabled } = props;
  const movable = !NO_RECHECK.has(entry.cls ?? "");
  return (
    <div className="space-y-2" data-testid="ways-forward">
      {entry.recheck ? <RecheckLine result={entry.recheck} /> : null}
      <div className="flex flex-wrap items-start gap-2">
        {movable ? (
          <RecheckButton
            repo={entry.repo}
            issue={entry.issue}
            disabled={disabled}
          />
        ) : null}
        {movable ? (
          <ResumeWithNote
            repo={entry.repo}
            issue={entry.issue}
            disabled={disabled}
          />
        ) : null}
        <CopyFlowCommand
          command={claudePrompt(entry)}
          label="Copy a Claude prompt for this stop"
          text="Copy a Claude prompt"
          className="rounded border border-slate-400 px-3 py-1"
        />
      </div>
      <PutAway
        repo={entry.repo}
        issue={entry.issue}
        info={entry.put_away}
        disabled={disabled}
      />
    </div>
  );
}
