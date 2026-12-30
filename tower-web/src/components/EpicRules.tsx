import { useState } from "react";
import type { FlowDetail } from "../types";
import { PHASE_TEXT, useCommand } from "../useCommand";
import { CopyFlowCommand } from "./CopyFlowCommand";
import { ErrorNotice } from "./ErrorNotice";

type Answered = FlowDetail["answered_questions"][number];

/** flow3's driver command, as scripts/flow3/repoconfig.py `DRIVER`. */
export const DRIVER = "python3 -m scripts.flow3";

/** True for an answer reused from another ticket of the epic (decisions.jsonl source `epic:<ruling id>`). */
export function isReused(a: Answered): boolean {
  return a.source === "epic" || (a.source ?? "").startsWith("epic:");
}

/** The command that overrules a reused answer, in the form flow3 prints it (cli.py `_warn_superseded_reuse`). */
export function overruleCommand(
  repo: string,
  issue: number,
  a: Answered,
): string {
  const options = (a.options ?? []).join("|") || "option";
  return `${DRIVER} overrule ${issue} ${a.id} '<${options}>' --repo ${repo} --reason 'WHY'`;
}

/** The text a rule made from an answered card states: the question and the answer chosen. */
export function ruleText(a: Answered): string {
  const question = (a.question || a.id).trim();
  return `${question}: ${a.answer.trim()}`;
}

/** "Make this a rule for epic #N": sends `make_rule` with the card's question and chosen answer. */
export function MakeRuleButton(props: {
  repo: string;
  issue: number;
  epic: number;
  answered: Answered;
}) {
  const [editing, setEditing] = useState(false);
  const [text, setText] = useState(ruleText(props.answered));
  const cmd = useCommand(props.repo);
  const failure = cmd.error ? (
    <ErrorNotice
      message={cmd.error}
      doing="Making an answer a rule for the epic"
      place={{ kind: "ticket", repo: props.repo, issue: props.issue }}
      dismiss={{ kind: "reset", run: cmd.reset }}
      variant="inline"
    />
  ) : null;

  if (editing) {
    return (
      <span className="ml-1 inline-flex items-center gap-1">
        <input
          type="text"
          value={text}
          onChange={(e) => setText(e.target.value)}
          className="rounded border border-slate-300 px-1 text-xs"
          disabled={cmd.busy}
        />
        <button
          type="button"
          className="rounded border border-slate-300 px-1 text-xs disabled:opacity-50"
          disabled={cmd.busy || cmd.sent}
          onClick={() => {
            cmd.send({
              kind: "make_rule",
              payload: {
                issue: props.issue,
                epic: props.epic,
                text: text,
              },
            });
            setEditing(false);
          }}
        >
          Save
        </button>
        <button
          type="button"
          className="rounded border border-slate-300 px-1 text-xs disabled:opacity-50"
          disabled={cmd.busy}
          onClick={() => {
            setEditing(false);
            setText(ruleText(props.answered));
          }}
        >
          Cancel
        </button>
        {failure}
      </span>
    );
  }

  return (
    <span className="ml-1">
      <button
        type="button"
        className="rounded border border-slate-300 px-1 text-xs disabled:opacity-50"
        disabled={cmd.busy || cmd.sent}
        onClick={() => setEditing(true)}
      >
        Make this a rule for epic #{props.epic}
      </button>
      {cmd.phase !== "idle" && cmd.phase !== "failed" ? (
        <span role="status" className="ml-1 text-xs text-slate-500">
          {PHASE_TEXT[cmd.phase]}
        </span>
      ) : null}{" "}
      {failure}
    </span>
  );
}

/** The answers this ticket reused from another ticket of its epic, each with the command that overrules it. */
export function ReusedAnswers(props: {
  repo: string;
  issue: number;
  answered: Answered[];
}) {
  const reused = props.answered.filter(isReused);
  if (reused.length === 0) return null;
  return (
    <div data-testid="reused-answers" className="space-y-1">
      <p className="text-xs font-semibold text-slate-500">
        Reused from another ticket of the epic
      </p>
      <ul className="space-y-1">
        {reused.map((a, i) => {
          const command = overruleCommand(props.repo, props.issue, a);
          return (
            <li key={`${a.id}-${i}`} data-testid="reused-answer">
              {a.question || a.id}: <em>{a.answer}</em>
              <div className="flex items-center gap-1">
                <code className="text-xs">{command}</code>
                <CopyFlowCommand
                  command={command}
                  label="Copy overrule command"
                  className="rounded border border-slate-300 px-1 text-xs"
                />
              </div>
            </li>
          );
        })}
      </ul>
    </div>
  );
}
