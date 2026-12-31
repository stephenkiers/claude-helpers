import { useQuery, useQueryClient } from "@tanstack/react-query";
import { type ReactNode, useState } from "react";
import { queryErrorId } from "../dismissStore";
import {
  flowLogQuery,
  heldStopQuery,
  qk,
  useInvalidateSnapshot,
} from "../queries";
import {
  isPlacedHold,
  type StopAction,
  type StopBlocked,
  type StopCard,
  type StopCopy,
} from "../types";
import { useCommand } from "../useCommand";
import { CommandState } from "./CommandState";
import { ErrorNotice } from "./ErrorNotice";
import { HoldControl } from "./HoldControl";

/** Far past any real stop's evidence; a bound for a runaway string, not a display limit. */
export const EVIDENCE_MAX_CHARS = 100_000;

/** The evidence of a stop as text: a string as is, anything else as indented JSON; cut, with a note, only past EVIDENCE_MAX_CHARS. */
export function evidenceText(evidence: unknown): string {
  const text =
    typeof evidence === "string" ? evidence : JSON.stringify(evidence, null, 2);
  return text.length > EVIDENCE_MAX_CHARS
    ? `${text.slice(0, EVIDENCE_MAX_CHARS)}\n[truncated: ${text.length - EVIDENCE_MAX_CHARS} more characters]`
    : text;
}

/** One check log of a flow, fetched only when it is mounted. */
export function CheckLogView({
  repo,
  issue,
  flow,
  name,
}: {
  repo: string;
  /** Without it, an error is about the repo. */
  issue?: number;
  flow: string;
  name: string;
}) {
  const q = useQuery(flowLogQuery(repo, flow, name));
  if (q.isError)
    return (
      <ErrorNotice
        message={`Log unavailable: ${q.error.message}`}
        doing="Loading a check log"
        place={
          issue === undefined
            ? { kind: "repo", repo }
            : { kind: "ticket", repo, issue }
        }
        dismiss={{
          kind: "hide",
          id: queryErrorId(flowLogQuery(repo, flow, name).queryKey),
        }}
      />
    );
  if (!q.data) return <p className="text-slate-500">Loading log...</p>;
  return (
    <div>
      {q.data.truncated ? (
        <p className="text-xs text-slate-500">Showing the end of the log.</p>
      ) : null}
      <pre
        data-testid="check-log"
        className="max-h-80 overflow-auto rounded bg-slate-900 p-2 text-xs text-slate-100"
      >
        {q.data.text}
      </pre>
    </div>
  );
}

/** The blocked fixer: what it is stuck on, the protected spec files, and the check log tail. */
function BlockedDetail(props: {
  blocked: StopBlocked;
  repo?: string;
  issue?: number;
  flow?: string;
}) {
  const { blocked, repo, issue, flow } = props;
  const [logOpen, setLogOpen] = useState(false);
  const canFetchLog = Boolean(blocked.log && flow && repo);
  return (
    <div className="space-y-2 text-sm">
      <p data-testid="stop-blocked">
        Blocked: needs {blocked.needs}
        {blocked.what ? ` (${blocked.what})` : ""}
      </p>
      {blocked.said ? (
        <p className="text-xs text-slate-600">{blocked.said}</p>
      ) : null}
      {blocked.files.length > 0 ? (
        <div>
          <p className="text-xs font-semibold uppercase text-slate-500">
            Spec files:
          </p>
          <ul className="list-disc pl-5 text-xs" data-testid="stop-spec-files">
            {blocked.files.map((f) => (
              <li key={f}>
                <code>{f}</code>
              </li>
            ))}
          </ul>
        </div>
      ) : null}
      {canFetchLog && repo && flow ? (
        <details
          className="text-xs text-slate-600"
          onToggle={(ev) => setLogOpen(ev.currentTarget.open)}
        >
          <summary>Check log (tail)</summary>
          {logOpen ? (
            <CheckLogView
              repo={repo}
              issue={issue}
              flow={flow}
              name={blocked.log ?? ""}
            />
          ) : null}
        </details>
      ) : blocked.log_tail ? (
        <details className="text-xs text-slate-600">
          <summary>Check log (tail)</summary>
          <pre className="max-h-48 overflow-auto whitespace-pre-wrap">
            {blocked.log_tail}
          </pre>
        </details>
      ) : null}
    </div>
  );
}

function CardLine(props: { title: string; testId: string; children: string }) {
  return (
    <div className="text-sm" data-testid={props.testId}>
      <p className="font-medium text-slate-800">{props.title}</p>
      <p className="whitespace-pre-wrap break-words text-slate-700">
        {props.children}
      </p>
    </div>
  );
}

/** The stop's own card (#1420): plain text only, since a model may have written it. */
function CardText(props: { card: StopCard; actions?: StopAction[] | null }) {
  const { card, actions } = props;
  const pick = actions?.find((a) => a.recommended)?.label;
  return (
    <div className="space-y-2" data-testid="stop-card">
      {card.source === "model" ? (
        <p className="text-xs text-slate-600" data-testid="stop-written-by">
          Written by a model: the headline, this text and what each action does.
        </p>
      ) : null}
      <CardLine title="Why it stopped" testId="stop-why-blocked">
        {card.why_blocked}
      </CardLine>
      <CardLine title="Why it matters" testId="stop-why-matters">
        {card.why_matters}
      </CardLine>
      <CardLine title="Your decision" testId="stop-decision">
        {card.decision}
      </CardLine>
      <CardLine title="Recommended" testId="stop-recommended">
        {pick ? `${pick}. ${card.recommended_why}` : card.recommended_why}
      </CardLine>
      {card.suggestion ? (
        <div
          className="rounded border border-slate-300 bg-slate-50 p-2"
          data-testid="stop-suggestion"
        >
          <CardLine title="The model suggests" testId="stop-suggestion-text">
            {card.suggestion}
          </CardLine>
          <p className="mt-1 text-xs text-slate-600">
            Nothing happens until you confirm it. A confirmed direction applies
            to every later step.
          </p>
        </div>
      ) : null}
    </div>
  );
}

/** What a stop is: its stage, class, the whole reason and the evidence. Extend here, not per caller. */
export function StopSummary(props: {
  stage: string;
  cls?: string | null;
  reason?: string | null;
  evidence?: unknown;
  repo?: string;
  issue?: number;
  flow?: string;
  worktree?: string | null;
  blocked?: StopBlocked | null;
  /** The latest refused resume and why, when one was refused. */
  lastRefusal?: string | null;
  /** Plain wording from the server (#1396); without it the card leads with a generic headline. */
  copy?: StopCopy | null;
  /** The stop's own card; it takes the place of the fixed wording below the headline (#1420). */
  card?: StopCard | null;
  /** The stop's actions, to name the recommended one beside a card. */
  actions?: StopAction[] | null;
}) {
  const {
    stage,
    cls,
    reason,
    evidence,
    repo,
    issue,
    flow,
    worktree,
    blocked,
    lastRefusal,
    copy,
    card,
    actions,
  } = props;
  const headline = copy?.headline || "This ticket stopped";
  return (
    <div className="space-y-2" data-testid="stop-summary">
      <p
        className="text-sm font-medium text-amber-900"
        data-testid="stop-headline"
      >
        {headline}
      </p>
      {card ? <CardText card={card} actions={actions} /> : null}
      {!card && copy?.what_happened ? (
        <p className="text-sm text-slate-700">{copy.what_happened}</p>
      ) : null}
      {!card && copy?.recommended ? (
        <p className="text-sm text-slate-800" data-testid="stop-recommended">
          <span className="font-medium">Recommended:</span> {copy.recommended}
        </p>
      ) : null}
      {!card && copy?.choices?.length ? (
        <ul
          className="list-disc pl-5 text-sm text-slate-700"
          data-testid="stop-choices"
        >
          {copy.choices.map((c) => (
            <li key={c}>{c}</li>
          ))}
        </ul>
      ) : null}
      {copy?.failing && copy.failing.names.length > 0 ? (
        <div className="text-sm" data-testid="stop-failing">
          <p className="font-medium text-slate-800">Failing tests</p>
          <ul className="list-disc pl-5 text-xs text-slate-700">
            {copy.failing.names.map((name, i) => (
              <li key={`${i}-${name}`} className="break-all">
                {name}
              </li>
            ))}
          </ul>
          {copy.failing.more > 0 ? (
            <p className="text-xs text-slate-600">
              {copy.failing.at_least
                ? `and at least ${copy.failing.more} more`
                : `and ${copy.failing.more} more`}
            </p>
          ) : null}
        </div>
      ) : null}
      {blocked ? (
        <BlockedDetail
          blocked={blocked}
          repo={repo}
          issue={issue}
          flow={flow}
        />
      ) : null}
      <details className="text-xs text-slate-600" data-testid="stop-details">
        <summary>Details</summary>
        <div className="mt-1 space-y-1">
          <p className="text-amber-800 whitespace-pre-wrap break-words">
            Stopped at {stage.replace("_", " ")}
            {cls ? ` (${cls})` : ""}: {reason ?? "stopped"}
          </p>
          {worktree ? (
            <p>
              Worktree: <code>{worktree}</code>
            </p>
          ) : null}
          {lastRefusal ? (
            <p
              className="text-amber-800 whitespace-pre-wrap break-words"
              data-testid="stop-last-refusal"
            >
              Last attempt: {lastRefusal}
            </p>
          ) : null}
          {evidence ? (
            <div>
              <p>Evidence</p>
              <pre className="max-h-48 overflow-auto whitespace-pre-wrap">
                {evidenceText(evidence)}
              </pre>
            </div>
          ) : null}
        </div>
      </details>
    </div>
  );
}

/** Refresh the flow queries of one repo and the snapshot after a recovery command settles. */
export function useRefreshAfter(repo: string) {
  const qc = useQueryClient();
  const invalidateSnapshot = useInvalidateSnapshot();
  return () => {
    void qc.invalidateQueries({ queryKey: qk.flowPrefix(repo) });
    void invalidateSnapshot();
  };
}

/** The Resume command for one stopped ticket; offered again only after a failure. */
export function ResumeButton(props: {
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
        onClick={() => cmd.send({ kind: "resume", payload: { issue } })}
      >
        Resume
      </button>
      <CommandState
        phase={cmd.phase}
        error={cmd.error}
        doing="Resuming a stopped ticket"
        place={{ kind: "ticket", repo, issue }}
        dismiss={{ kind: "reset", run: cmd.reset }}
      />
    </div>
  );
}

/** Resume after the human fixed the blocked spec problem by hand. */
export function FixedItResumeButton(props: {
  repo: string;
  issue: number;
  disabled?: boolean;
}) {
  const { repo, issue, disabled } = props;
  const refresh = useRefreshAfter(repo);
  const cmd = useCommand(repo, { onSettled: refresh });
  return (
    <div className="space-y-1">
      <button
        type="button"
        className="rounded border border-slate-400 px-3 py-1 disabled:opacity-50"
        disabled={disabled || cmd.busy || cmd.sent}
        onClick={() => cmd.send({ kind: "resume", payload: { issue } })}
      >
        I fixed it, resume
      </button>
      <CommandState
        phase={cmd.phase}
        error={cmd.error}
        doing="Resuming a ticket after fixing it by hand"
        place={{ kind: "ticket", repo, issue }}
        dismiss={{ kind: "reset", run: cmd.reset }}
      />
    </div>
  );
}

/** Release the protected spec files and resume; sends no paths, the server works them out. */
export function ReleaseResumeButton(props: {
  repo: string;
  issue: number;
  disabled?: boolean;
}) {
  const { repo, issue, disabled } = props;
  const refresh = useRefreshAfter(repo);
  const cmd = useCommand(repo, { onSettled: refresh });
  return (
    <div className="space-y-1">
      <button
        type="button"
        className="rounded border border-amber-600 px-3 py-1 text-amber-800 disabled:opacity-50"
        disabled={disabled || cmd.busy || cmd.sent}
        onClick={() => cmd.send({ kind: "release_resume", payload: { issue } })}
      >
        Release spec files and resume
      </button>
      <CommandState
        phase={cmd.phase}
        error={cmd.error}
        doing="Releasing the protected spec files and resuming a ticket"
        place={{ kind: "ticket", repo, issue }}
        dismiss={{ kind: "reset", run: cmd.reset }}
      />
    </div>
  );
}

/** An unfinished git operation: every resume is refused until it is finished or aborted, so no resume is offered. */
function GitInProgressNote(props: { what: string; branch?: string | null }) {
  let fix = "Finish or abort it";
  if (
    props.what === "HEAD is detached" ||
    props.what?.startsWith("HEAD is on ")
  ) {
    fix = props.branch
      ? `Check out ${props.branch}`
      : "Check out the flow's branch";
  }
  return (
    <p className="text-sm text-amber-800" data-testid="stop-git-in-progress">
      {props.what}. {fix} in the worktree, then resume.
    </p>
  );
}

/** The "should I commit this?" question: the uncommitted files and the one action that commits them. */
export function CommitResume(props: {
  repo: string;
  issue: number;
  files: string[];
  /** Dirty files that are protected (spec tests, protected paths): marked. After a dead driver, --commit refuses
   *  them (flow3 lists them and says to commit or revert by hand); they are not blocked otherwise. */
  protectedFiles?: string[] | null;
  /** Spec files released for one attempt when the stop qualifies for release; absent otherwise. */
  releaseFiles?: string[] | null;
  /** The stop's flow stage; at merge and merge_gate a commit is pushed and the merge gate asks again. At merge_repair
   *  the commit stays local: the repair step checks it, then the merge gate asks again. */
  stage?: string | null;
  /** What is unfinished in the worktree (a merge, a conflict, a detached HEAD): Commit is not offered then. */
  gitInProgress?: string | null;
  /** True when --commit is certain to be refused for the protected files (a dead driver's edits): no commit action
   *  is offered; the protected files are committed or reverted by hand. */
  commitRefused?: boolean | null;
  disabled?: boolean;
}) {
  const {
    repo,
    issue,
    files,
    protectedFiles,
    releaseFiles,
    stage,
    gitInProgress,
    commitRefused,
    disabled,
  } = props;
  const refresh = useRefreshAfter(repo);
  const cmd = useCommand(repo, { onSettled: refresh });
  const protectedSet = new Set(protectedFiles ?? []);
  const mergeStage = stage === "merge" || stage === "merge_gate";
  const repairStage = stage === "merge_repair";
  if (gitInProgress) return <GitInProgressNote what={gitInProgress} />;
  if (commitRefused)
    return (
      <div className="space-y-1">
        <p className="text-sm text-amber-800" data-testid="stop-commit-refused">
          The worktree has uncommitted changes, including protected files that a
          dead driver&apos;s agent may have written. Commit or revert the
          protected files by hand in the worktree, then resume.
        </p>
        <ul className="list-disc pl-5 text-xs" data-testid="stop-dirty-files">
          {files.map((f) => (
            <li key={f}>
              <code>{protectedSet.has(f) ? `${f} (protected)` : f}</code>
            </li>
          ))}
        </ul>
      </div>
    );
  return (
    <div className="space-y-1">
      <p className="text-sm text-amber-800">
        The worktree has uncommitted changes. Commit them?
      </p>
      <ul className="list-disc pl-5 text-xs" data-testid="stop-dirty-files">
        {files.map((f) => (
          <li key={f}>
            <code>{protectedSet.has(f) ? `${f} (protected)` : f}</code>
          </li>
        ))}
      </ul>
      <button
        type="button"
        className="rounded border border-amber-600 px-3 py-1 text-amber-800 disabled:opacity-50"
        disabled={disabled || cmd.busy || cmd.sent}
        onClick={() => cmd.send({ kind: "commit_resume", payload: { issue } })}
      >
        Commit and resume
      </button>
      {mergeStage ? (
        <p className="text-xs text-slate-600" data-testid="stop-merge-note">
          This pushes the commit and the merge gate will ask again.
        </p>
      ) : null}
      {repairStage ? (
        <p className="text-xs text-slate-600" data-testid="stop-merge-note">
          This commits the changes. The repair step checks them, and then the
          merge gate asks again.
        </p>
      ) : null}
      {releaseFiles && releaseFiles.length > 0 ? (
        <div className="space-y-1">
          <button
            type="button"
            className="rounded border border-amber-600 px-3 py-1 text-amber-800 disabled:opacity-50"
            disabled={disabled || cmd.busy || cmd.sent}
            onClick={() =>
              cmd.send({ kind: "commit_release_resume", payload: { issue } })
            }
          >
            Commit, release and resume
          </button>
          <p
            className="text-xs text-slate-600"
            data-testid="stop-release-files"
          >
            Releases for one attempt: {releaseFiles.join(", ")}
          </p>
        </div>
      ) : null}
      <CommandState
        phase={cmd.phase}
        error={cmd.error}
        doing="Committing a stopped ticket's work and resuming it"
        place={{ kind: "ticket", repo, issue }}
        dismiss={{ kind: "reset", run: cmd.reset }}
      />
    </div>
  );
}

/** A held stop: Release for each covering hold, since resume is refused under one; `uncovered` once none is left. */
function HeldActions(props: {
  repo: string;
  issue: number;
  uncovered: ReactNode;
}) {
  const { repo, issue, uncovered } = props;
  const q = useQuery({
    ...heldStopQuery(repo, issue),
    // A release, from here or from the CLI, shows up without a reload.
    refetchInterval: 5000,
  });
  if (!q.data)
    return q.isError ? (
      <ErrorNotice
        message={`Could not load the holds: ${q.error.message}`}
        doing="Loading a ticket's holds"
        place={{ kind: "ticket", repo, issue }}
        dismiss={{
          kind: "hide",
          id: queryErrorId(heldStopQuery(repo, issue).queryKey),
        }}
        fallback={
          <p className="text-sm text-slate-500">Holds could not be loaded.</p>
        }
      />
    ) : (
      <p className="text-sm text-slate-500">Checking holds...</p>
    );
  const holds = q.data.covers.find((c) => c.issue === issue)?.held_by ?? [];
  if (holds.length === 0) return <>{uncovered}</>;
  const placed = holds.filter(isPlacedHold);
  const stopping = holds.find((h) => h.scope === "shutdown");
  return (
    <div className="space-y-2" data-testid="stop-held">
      {stopping ? (
        <p className="text-sm text-slate-600">{stopping.reason}</p>
      ) : null}
      {placed.length > 0 ? (
        <p className="text-sm text-amber-800">
          This flow is held. Release the hold to let it continue.
        </p>
      ) : null}
      {placed.map((h) => (
        <HoldControl
          key={h.id}
          repo={repo}
          scope={h.scope}
          target={h.target}
          held={h}
        />
      ))}
    </div>
  );
}

/** The recovery actions of one stop: Release when held, else commit first when dirty, else the blocked-fixer pair or
 *  Resume. */
export function StopActions(props: {
  repo: string;
  issue: number;
  stage: string | null | undefined;
  blocked?: StopBlocked | null;
  dirty?: string[] | null;
  dirtyProtected?: string[] | null;
  /** What is unfinished in the worktree, when anything is (see CommitResume). */
  gitInProgress?: string | null;
  /** True when --commit is certain to be refused for the protected dirty files (see CommitResume). */
  commitRefused?: boolean | null;
  /** Stop class (e.g. "answered", "check", "limit"). */
  cls?: string | null;
  /** The flow's branch name, for git advice. */
  branch?: string | null;
  disabled?: boolean;
}) {
  const {
    repo,
    issue,
    stage,
    blocked,
    dirty,
    dirtyProtected,
    gitInProgress,
    commitRefused,
    cls,
    branch,
    disabled,
  } = props;
  // The server accepts a release only for the implement stage, and only once for the same files.
  const offerRelease =
    stage === "implement" &&
    blocked?.needs === "other_file" &&
    blocked.files.length > 0 &&
    !blocked.released;
  if (cls === "held")
    return (
      <HeldActions
        repo={repo}
        issue={issue}
        uncovered={<StopActions {...props} cls={null} />}
      />
    );
  if (gitInProgress)
    return <GitInProgressNote what={gitInProgress} branch={branch} />;
  if (dirty && dirty.length > 0)
    return (
      <CommitResume
        repo={repo}
        issue={issue}
        files={dirty}
        protectedFiles={dirtyProtected}
        releaseFiles={offerRelease && blocked ? blocked.files : null}
        stage={stage}
        gitInProgress={gitInProgress}
        commitRefused={commitRefused}
        disabled={disabled}
      />
    );
  if (cls === "answered")
    return (
      <div className="space-y-1">
        <p className="text-sm text-amber-800">
          Ticket was parked waiting for answers.
        </p>
        <div className="flex items-center gap-2">
          <code className="text-xs">{`python3 -m scripts.flow3 drive ${repo} ${issue} answered`}</code>
          <button
            type="button"
            className="rounded border border-slate-300 px-2 py-1 text-xs"
            aria-label="Copy drive command"
            onClick={async () => {
              try {
                if (!navigator.clipboard) throw new Error("no clipboard");
                await navigator.clipboard.writeText(
                  `python3 -m scripts.flow3 drive ${repo} ${issue} answered`,
                );
              } catch {
                // ignore clipboard errors
              }
            }}
          >
            Copy
          </button>
        </div>
      </div>
    );
  if (!blocked)
    return <ResumeButton repo={repo} issue={issue} disabled={disabled} />;
  return (
    <div className="space-y-2">
      <FixedItResumeButton repo={repo} issue={issue} disabled={disabled} />
      {offerRelease ? (
        <ReleaseResumeButton repo={repo} issue={issue} disabled={disabled} />
      ) : null}
    </div>
  );
}
