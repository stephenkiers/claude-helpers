import { useId, useState } from "react";
import { filingError, SNAP } from "../embeddedErrors";
import type { Followup, FollowupChoice } from "../types";
import { useCommand } from "../useCommand";
import { CommandState } from "./CommandState";
import { ErrorNotice } from "./ErrorNotice";
import { useRefreshAfter } from "./StopDetail";

/** Nobody has decided this one, or its filing failed. A cut-short one ("filing") already has its choice. */
function needsChoice(row: Followup): boolean {
  return row.status !== "filing";
}

/**
 * What an item's existing issue says (scripts/flow3/signoff.py `_tracked_text`). An exact match is plain; a title
 * match or a duplicate is named, and the person is asked to check it before choosing now or blocked.
 */
export function trackedText(row: Followup): string {
  const issue = row.issue;
  const dup = row.duplicates ? ` (it duplicates ${row.duplicates})` : "";
  if (row.matched !== "likely" && !row.duplicates)
    return `Already tracked as #${issue}. A yes uses that issue, not a new one.`;
  const head =
    row.matched === "likely"
      ? `Likely already tracked as #${issue} (title match)`
      : `Already tracked as #${issue}`;
  return `${head}${dup}. Check that it is the same problem before choosing now or blocked. A yes uses that issue, not a new one.`;
}

/**
 * The choices picked for one flow's sign-off list (#1290). They are kept by item while the card is open, so a refused
 * command loses none; another flow (`scope`) starts empty. Nothing is ever preselected.
 */
export function useFollowupChoices(scope: string, rows: Followup[]) {
  const [state, setState] = useState<{
    scope: string;
    picks: Record<string, FollowupChoice>;
  }>({ scope, picks: {} });
  const picks = state.scope === scope ? state.picks : {};
  const choices: Record<string, FollowupChoice> = {};
  for (const row of rows) {
    const picked = needsChoice(row) ? picks[row.id] : row.choice;
    if (picked && row.choices.some((c) => c.id === picked))
      choices[row.id] = picked;
  }
  return {
    /** Every row with a choice, ready to send. */
    choices,
    missing: rows.filter((r) => needsChoice(r) && !choices[r.id]).length,
    pick(id: string, choice: FollowupChoice) {
      setState((s) => ({
        scope,
        picks: { ...(s.scope === scope ? s.picks : {}), [id]: choice },
      }));
    },
    /** Fill in the recommended choice for the rows without one. */
    fillRecommended() {
      const next = { ...picks };
      for (const row of rows)
        if (needsChoice(row) && !choices[row.id] && row.recommended)
          next[row.id] = row.recommended;
      setState({ scope, picks: next });
    },
  };
}

export type FollowupState = ReturnType<typeof useFollowupChoices>;

export function missingText(n: number): string {
  return `Choose what happens to ${n} more ${n === 1 ? "issue" : "issues"}`;
}

/** The flow the items belong to, and the answer that listed them (`embeddedSource`). */
interface FollowupsOf {
  repo: string;
  issue: number;
  flow: string;
  source: string;
}

function Row(props: {
  row: Followup;
  of: FollowupsOf;
  state: FollowupState;
  disabled?: boolean;
}) {
  const { row, state, disabled } = props;
  const { repo, issue, flow, source } = props.of;
  const name = useId();
  const failed = filingError(source, repo, flow, row);
  return (
    <div className="space-y-1">
      <fieldset
        className="space-y-1 rounded border border-slate-300 p-2"
        data-testid={`followup-${row.id}`}
        disabled={disabled}
      >
        <legend className="px-1 text-sm font-medium">
          {row.severity ? `[${row.severity}] ` : ""}
          {row.title}
        </legend>
        {row.why ? (
          <p className="text-sm whitespace-pre-wrap text-slate-700">
            {row.why}
          </p>
        ) : null}
        {row.issue ? <p className="text-sm">{trackedText(row)}</p> : null}
        {row.look_alikes.length > 0 ? (
          <p className="text-sm text-slate-600">
            Similar open issues:{" "}
            {row.look_alikes.map((a) => `#${a.issue} ${a.title}`).join("; ")}
          </p>
        ) : null}
        {row.error && row.draft ? (
          <p className="text-xs break-all text-slate-600">
            Its text is kept in {row.draft}
          </p>
        ) : null}
        {needsChoice(row) ? (
          row.choices.map((c) => (
            <label key={c.id} className="flex items-baseline gap-2 text-sm">
              <input
                type="radio"
                name={name}
                value={c.id}
                checked={state.choices[row.id] === c.id}
                onChange={() => state.pick(row.id, c.id)}
              />
              <span>
                {c.text}
                {c.id === row.recommended ? (
                  <strong className="text-green-800"> (recommended)</strong>
                ) : null}
              </span>
            </label>
          ))
        ) : (
          <p className="text-sm text-amber-800">
            You chose: {row.choices.find((c) => c.id === row.choice)?.text}. It
            was cut short and is finished with this decision.
          </p>
        )}
      </fieldset>
      {/* Outside the fieldset, which turns off every button in it. */}
      {failed ? (
        <ErrorNotice
          message={failed.message}
          doing="Filing a follow-up issue"
          place={{ kind: "ticket", repo, issue }}
          dismiss={{ kind: "hide", id: failed.id }}
        />
      ) : null}
    </div>
  );
}

/** The issues flow3 wants to file and has no yes for, one group of radio buttons each (#1290). */
export function FollowupChoices(props: {
  rows: Followup[];
  of: FollowupsOf;
  state: FollowupState;
  disabled?: boolean;
}) {
  const { rows, of, state, disabled } = props;
  if (rows.length === 0) return null;
  return (
    <div className="space-y-2" data-testid="followup-choices">
      <p className="text-sm font-medium">
        flow3 wants to file {rows.length === 1 ? "this issue" : "these issues"}.
        Nothing is filed without your yes.
      </p>
      {rows.map((row) => (
        <Row key={row.id} row={row} of={of} state={state} disabled={disabled} />
      ))}
      {rows.some(needsChoice) ? (
        <button
          type="button"
          className="rounded border border-slate-400 px-3 py-1 text-sm disabled:opacity-50"
          disabled={disabled || state.missing === 0}
          onClick={state.fillRecommended}
        >
          Use the recommended choice for all
        </button>
      ) : null}
    </div>
  );
}

/** The same list on a stopped flow, saved on its own with the `signoff` command; it never resumes the flow. */
export function SaveFollowups(props: {
  repo: string;
  issue: number;
  flow: string;
  rows: Followup[] | null | undefined;
  /** The answer that listed the rows; the snapshot when not given. */
  source?: string;
  disabled?: boolean;
}) {
  const { repo, issue, flow, source = SNAP, disabled } = props;
  const rows = props.rows ?? [];
  const state = useFollowupChoices(`${repo}/${flow}`, rows);
  const refresh = useRefreshAfter(repo);
  const cmd = useCommand(repo, { onSettled: refresh });
  // Which items the last save covered: an item listed later can be saved in its turn.
  const ids = rows.map((r) => r.id).join(" ");
  const [savedIds, setSavedIds] = useState("");
  const locked = disabled || cmd.busy || (cmd.sent && ids === savedIds);
  // A save empties the list: keep saying what became of the command.
  if (rows.length === 0)
    return (
      <CommandState
        phase={cmd.phase}
        error={cmd.error}
        doing="Saving the follow-up choices"
        place={{ kind: "ticket", repo, issue }}
        dismiss={{ kind: "reset", run: cmd.reset }}
      />
    );
  return (
    <div className="space-y-2">
      <FollowupChoices
        rows={rows}
        of={{ repo, issue, flow, source }}
        state={state}
        disabled={locked}
      />
      <div className="flex flex-wrap items-center gap-2">
        <button
          type="button"
          className="rounded border border-slate-400 px-3 py-1 disabled:opacity-50"
          disabled={locked || state.missing > 0}
          onClick={() => {
            setSavedIds(ids);
            cmd.send({
              kind: "signoff",
              payload: { issue, followups: state.choices },
            });
          }}
        >
          Save these choices
        </button>
        {state.missing > 0 ? (
          <span className="text-sm text-slate-600">
            {missingText(state.missing)}
          </span>
        ) : null}
      </div>
      <CommandState
        phase={cmd.phase}
        error={cmd.error}
        doing="Saving the follow-up choices"
        place={{ kind: "ticket", repo, issue }}
        dismiss={{ kind: "reset", run: cmd.reset }}
      />
    </div>
  );
}

/** What stopping `issue` means for the tickets waiting on it, or "". `null` means the registry was unreadable. */
export function dependentsText(
  issue: number,
  waiting: number[] | null | undefined,
): string {
  if (waiting === null)
    return "Could not check which tickets wait on this one.";
  if (!waiting?.length) return "";
  const names = waiting.map((n) => `#${n}`);
  const one = names.length === 1;
  const who = one
    ? names[0]
    : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`;
  return (
    `${who} ${one ? "waits" : "wait"} on #${issue}. ${one ? "It stays" : "They stay"} blocked ` +
    `until #${issue}'s work is merged (closing it unmerged does not release them unless ` +
    "`deps.strict_closed: false`)."
  );
}
