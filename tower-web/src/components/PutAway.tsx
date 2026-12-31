import { useEffect, useRef, useState } from "react";
import type { Followup, PutAwayDrops, PutAway as PutAwayInfo } from "../types";
import { useCommand } from "../useCommand";
import { CommandState } from "./CommandState";
import { CopyFlowCommand } from "./CopyFlowCommand";
import { dependentsText, SaveFollowups } from "./FollowupChoices";

/**
 * Put away any flow (`flow3 abandon`, #1394, #1513). Put away means abandon: the flow's record is moved aside
 * and the ticket is not relaunched; its worktree and branch are kept. The button first opens a confirm view. For a flow
 * that is not stopped the view lists what will be lost (open questions, the open pull request that stays
 * open, open steps, agents that will be stopped) and needs a confirming click; the confirmation is tied to
 * the reviewed summary by its token. Unsigned follow-ups still refuse it. Open steps on a flow that is not
 * stopped refuse it unless the person chooses "Drop these steps and put away", which records them as dropped
 * and never starts a driver. Before the confirming click it names the tickets that wait on this one, and it
 * stays off while issues still need a yes or a no; those are saved here first (#1290).
 */

/** Agents running these roles refuse a put away. Same as MERGE_COMMAND_ROLES in scripts/flow3/engine.py. */
const MERGE_COMMAND_ROLES = ["merge", "pre_merge", "post_merge"];

/** The rule of `blocking_agents` in scripts/flow3/put_away.py; change both together. */
function isBlocking(agent: PutAwayDrops["agents"][number]): boolean {
  return !agent.verified || MERGE_COMMAND_ROLES.includes(agent.role);
}

/** True while an agent is running that flow3 will not stop, so the flow cannot be put away. */
export function hasBlockingAgents(
  drops: PutAwayDrops | null | undefined,
): boolean {
  return (drops?.agents ?? []).some(isBlocking);
}

function AgentList(props: { title: string; agents: PutAwayDrops["agents"] }) {
  if (props.agents.length === 0) return null;
  return (
    <div>
      <p className="font-medium">{props.title}</p>
      <ul className="list-disc pl-5">
        {props.agents.map((a) => (
          <li key={`${a.role}-${a.pid}`}>
            {`${a.role} (pid ${a.pid})${a.verified ? "" : ", not verified"}`}
          </li>
        ))}
      </ul>
    </div>
  );
}

/** The unchecked "also close the issue" choice, with what closing would let start. */
export function CloseIssueChoice(props: {
  issue: number;
  waitedOnBy: number[] | null | undefined;
  checked: boolean;
  onChange: (checked: boolean) => void;
}) {
  const waiting = props.waitedOnBy;
  const names = (waiting ?? []).map((n) => `#${n}`);
  const who =
    names.length > 1
      ? `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`
      : names[0];
  return (
    <div className="w-full text-sm text-slate-700">
      <label className="flex items-center gap-2">
        <input
          type="checkbox"
          checked={props.checked}
          onChange={(e) => props.onChange(e.target.checked)}
        />
        {`Also close issue #${props.issue}`}
      </label>
      {waiting === null ? (
        <p className="text-amber-800">
          Closing it may let other tickets start; this could not be checked.
        </p>
      ) : names.length > 0 ? (
        <p className="text-amber-800">
          {`Closing it lets ${who} start, although this work was not finished.`}
        </p>
      ) : null}
    </div>
  );
}

/** Lists what Put away would drop. Renders nothing when there is nothing to show (#1513). */
export function PutAwayDropsList(props: {
  drops: PutAwayDrops | null | undefined;
}) {
  const drops = props.drops;
  if (!drops) return null;
  const unknown = drops.unknown ?? [];
  const questions = drops.questions ?? [];
  const steps = drops.steps ?? [];
  const agents = drops.agents ?? [];
  const hasPr = drops.pr !== null && drops.pr !== undefined;
  if (
    questions.length === 0 &&
    !hasPr &&
    steps.length === 0 &&
    agents.length === 0 &&
    unknown.length === 0 &&
    !drops.panel_waiting
  )
    return null;
  return (
    <div
      className="space-y-1 text-sm text-slate-700"
      data-testid="put-away-drops"
    >
      {questions.length > 0 ? (
        <div>
          <p className="font-medium">Open questions</p>
          <ul className="list-disc pl-5">
            {questions.map((q) => (
              <li key={q.id}>{q.text}</li>
            ))}
          </ul>
        </div>
      ) : null}
      {hasPr ? <p>{`Pull request #${drops.pr} stays open`}</p> : null}
      {steps.length > 0 ? (
        <div>
          <p className="font-medium">Open steps</p>
          <ul className="list-disc pl-5">
            {steps.map((s) => (
              <li key={s.id}>{s.text}</li>
            ))}
          </ul>
        </div>
      ) : null}
      {drops.panel_waiting ? (
        <p>A list of steps is waiting for your answer; it will be discarded</p>
      ) : null}
      <AgentList
        title="Agents that will be stopped"
        agents={agents.filter((a) => !isBlocking(a))}
      />
      <AgentList
        title="Still running; this flow cannot be put away until they end"
        agents={agents.filter(isBlocking)}
      />
      {unknown.map((u) => (
        <p key={u} className="text-amber-800">
          {`The ${UNKNOWN_LABEL[u]} could not be read.`}
        </p>
      ))}
    </div>
  );
}

const UNKNOWN_LABEL: Record<PutAwayDrops["unknown"][number], string> = {
  questions: "open questions",
  pr: "pull request",
  steps: "open steps",
  agents: "agents",
};

/** The payload for the put-away send: a confirmation tied to the reviewed token when there is a summary. */
export function putAwayPayload(
  issue: number,
  drops: PutAwayDrops | null | undefined,
  dropSteps: boolean,
  closeIssue = false,
): {
  issue: number;
  yes?: boolean;
  expect?: string;
  drop_steps?: boolean;
  close_issue?: boolean;
} {
  const close = closeIssue ? { close_issue: true } : {};
  if (!drops) return { issue, ...close };
  const payload = { issue, yes: true, expect: drops.token, ...close };
  return dropSteps ? { ...payload, drop_steps: true } : payload;
}

/**
 * True when a flow that is not stopped has open steps, a waiting step panel or unreadable steps, so putting it
 * away needs `drop_steps`. The rule is the same as `needs_step_choice` in scripts/flow3/put_away.py; change both
 * together. False when there is no summary.
 */
export function hasOpenSteps(drops: PutAwayDrops | null | undefined): boolean {
  if (!drops) return false;
  return (
    drops.status !== "stopped" &&
    ((drops.steps ?? []).length > 0 ||
      drops.panel_waiting === true ||
      (drops.unknown ?? []).includes("steps"))
  );
}

export function PutAway(props: {
  repo: string;
  issue: number;
  info: PutAwayInfo | null | undefined;
  flow: string;
  followups: Followup[] | null | undefined;
  waitedOnBy: number[] | null | undefined;
  disabled?: boolean;
  /** The card already shows the sign-off list, so it is not repeated here. */
  listShown?: boolean;
}) {
  const { repo, issue, info, flow, followups, disabled } = props;
  const warning = dependentsText(issue, props.waitedOnBy);
  const unsigned = (followups ?? []).length;
  const list = props.listShown ? null : (
    <SaveFollowups
      repo={repo}
      issue={issue}
      flow={flow}
      rows={followups}
      disabled={disabled}
    />
  );
  const cmd = useCommand(repo);
  const [confirming, setConfirming] = useState(false);
  // The summary the person reviewed when the confirm view opened.
  const [stored, setStored] = useState<PutAwayDrops | null>(null);
  const [closeIssue, setCloseIssue] = useState(false);
  const confirmRef = useRef<HTMLDivElement>(null);
  const putRef = useRef<HTMLButtonElement>(null);
  const returnFocus = useRef(false);

  useEffect(() => {
    if (confirming) {
      confirmRef.current?.focus();
    } else if (returnFocus.current) {
      returnFocus.current = false;
      putRef.current?.focus();
    }
  }, [confirming]);

  if (!info) return null;

  const openConfirm = () => {
    setStored(info.drops ?? null);
    setCloseIssue(false);
    setConfirming(true);
  };
  const cancel = () => {
    returnFocus.current = true;
    setConfirming(false);
  };

  if (!info.can)
    return (
      <div
        className="space-y-1 text-xs text-slate-600"
        data-testid="put-away-why"
      >
        <p>{info.why}</p>
        {unsigned > 0 ? (
          <p className="text-sm text-amber-800">
            {unsigned === 1
              ? "1 issue still needs your choice."
              : `${unsigned} issues still need your choice.`}{" "}
            Save the choices before you close this flow.
          </p>
        ) : null}
        {list}
        <div className="flex items-center gap-2">
          <code>{info.command}</code>
          <CopyFlowCommand
            command={info.command}
            label="Copy the command to close this flow"
          />
        </div>
        {info.merged_command ? (
          <div className="flex items-center gap-2">
            <code>{info.merged_command}</code>
            <CopyFlowCommand
              command={info.merged_command}
              label="Copy the command to close this flow after its pull request was merged"
            />
          </div>
        ) : null}
      </div>
    );

  const changed = (info.drops?.token ?? null) !== (stored?.token ?? null);
  const showMerged =
    Boolean(info.merged_command) && stored?.merged_hint === true;
  const dropSteps = hasOpenSteps(stored);
  // The live summary too: an agent may have started or ended since the view opened.
  const blocked = hasBlockingAgents(stored) || hasBlockingAgents(info.drops);

  return (
    <div className="space-y-1">
      {confirming && warning ? (
        <p className="text-sm text-amber-800">{warning}</p>
      ) : null}
      {confirming ? list : null}
      {confirming ? <PutAwayDropsList drops={stored} /> : null}
      {confirming && unsigned > 0 ? (
        <p className="text-sm text-slate-600">
          Save what happens to the issues above first.
        </p>
      ) : null}
      {confirming && changed ? (
        <div className="flex items-center gap-2">
          <span className="text-sm text-amber-800">
            This ticket changed since you looked. Review it again.
          </span>
          <button
            type="button"
            className="rounded border border-slate-400 px-3 py-1"
            onClick={() => setStored(info.drops ?? null)}
          >
            Load the new summary
          </button>
        </div>
      ) : null}
      {confirming && showMerged ? (
        <div className="space-y-1">
          <p className="text-sm text-slate-700">
            If its pull request was merged, close it with this instead:
          </p>
          <CopyFlowCommand
            command={info.merged_command ?? ""}
            label="Copy the command to close this flow after its pull request was merged"
          />
        </div>
      ) : null}
      {confirming ? (
        // biome-ignore lint/a11y/noStaticElementInteractions: the keys only add Escape (cancel) to the view's own controls
        <div
          ref={confirmRef}
          tabIndex={-1}
          className="flex flex-wrap items-center gap-2"
          onKeyDown={(e) => {
            if (e.key === "Escape") {
              e.stopPropagation();
              cancel();
            }
          }}
        >
          <span className="text-sm text-slate-700">
            {closeIssue
              ? "Put this flow away? Its worktree and branch are kept."
              : "Put this flow away? Its worktree and branch are kept, and the issue stays open."}
          </span>
          <CloseIssueChoice
            issue={issue}
            waitedOnBy={props.waitedOnBy}
            checked={closeIssue}
            onChange={setCloseIssue}
          />
          {dropSteps ? (
            <>
              <p className="w-full text-sm text-slate-700">
                The open steps are recorded as dropped. Nothing restarts.
              </p>
              <button
                type="button"
                className="rounded border border-amber-600 px-3 py-1 text-amber-800 disabled:opacity-50"
                disabled={
                  disabled ||
                  unsigned > 0 ||
                  changed ||
                  blocked ||
                  cmd.busy ||
                  cmd.sent
                }
                onClick={() => {
                  setConfirming(false);
                  cmd.send({
                    kind: "abandon",
                    payload: putAwayPayload(issue, stored, true, closeIssue),
                  });
                }}
              >
                Drop these steps and put away
              </button>
            </>
          ) : (
            <button
              type="button"
              className="rounded border border-amber-600 px-3 py-1 text-amber-800 disabled:opacity-50"
              disabled={
                disabled ||
                unsigned > 0 ||
                changed ||
                blocked ||
                cmd.busy ||
                cmd.sent
              }
              onClick={() => {
                setConfirming(false);
                cmd.send({
                  kind: "abandon",
                  payload: putAwayPayload(issue, stored, false, closeIssue),
                });
              }}
            >
              Confirm put away
            </button>
          )}
          <button
            type="button"
            className="rounded border border-slate-300 px-3 py-1"
            onClick={cancel}
          >
            Cancel
          </button>
        </div>
      ) : (
        <button
          ref={putRef}
          type="button"
          className="rounded border border-slate-400 px-3 py-1 disabled:opacity-50"
          disabled={disabled || cmd.busy || cmd.sent}
          onClick={openConfirm}
        >
          Put away
        </button>
      )}
      <CommandState
        phase={cmd.phase}
        error={cmd.error}
        doing="Putting a ticket away"
        place={{ kind: "ticket", repo, issue }}
        dismiss={{ kind: "reset", run: cmd.reset }}
      />
    </div>
  );
}
