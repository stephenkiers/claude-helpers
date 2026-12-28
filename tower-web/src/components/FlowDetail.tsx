import { type ReactNode, useState } from "react";
import { issueUrlFromPr, prUrl, ticketHref } from "../links";
import { useCheckQueue, useFlow } from "../queries";
import { useTicketRef } from "../ticketRef";
import { formatAgo, formatExact, formatOptionalDuration } from "../time";
import type {
  FlowDetail as Detail,
  FlowCall,
  FlowCheck,
  TicketLink,
} from "../types";
import { flowTestsLine } from "./CheckLineup";
import { isReused, MakeRuleButton, ReusedAnswers } from "./EpicRules";
import { SaveFollowups } from "./FollowupChoices";
import { PriorityBadge } from "./PriorityBadge";
import { CheckLogView, StopActions, StopSummary } from "./StopDetail";
import { NotFitBlock } from "./TicketRow";
import { TicketTitle } from "./TicketTitle";

function Ago({ iso }: { iso: string | null | undefined }) {
  if (!iso) return null;
  return (
    <time dateTime={iso} title={formatExact(iso)} className="text-slate-500">
      {formatAgo(iso, Date.now())}
    </time>
  );
}

function usd(n: number): string {
  return `$${n.toFixed(2)}`;
}

function Copy({ text, label }: { text: string; label: string }) {
  const [done, setDone] = useState(false);
  return (
    <button
      type="button"
      className="rounded border border-slate-300 px-1 text-xs"
      aria-label={`Copy ${label}`}
      onClick={() => {
        void navigator.clipboard?.writeText(text);
        setDone(true);
      }}
    >
      {done ? "Copied" : "Copy"}
    </button>
  );
}

function Section({
  title,
  testid,
  children,
  open = true,
}: {
  title: string;
  testid: string;
  children: ReactNode;
  open?: boolean;
}) {
  return (
    <details data-testid={testid} open={open} className="space-y-1">
      <summary className="cursor-pointer text-xs font-semibold uppercase text-slate-500">
        {title}
      </summary>
      <div className="space-y-1 text-sm">{children}</div>
    </details>
  );
}

function LinkList({
  repo,
  kind,
  title,
  links,
  issueUrlBase,
}: {
  repo: string;
  kind: "requires" | "required-by" | "related";
  title: string;
  links: (TicketLink & { met?: boolean })[];
  issueUrlBase?: string | null;
}) {
  if (links.length === 0) return null;
  return (
    <Section title={title} testid={`links-${kind}`}>
      <ul>
        {links.map((l) => {
          const href = ticketHref(repo, l, issueUrlBase ?? null);
          return (
            <li
              key={l.issue}
              data-testid={`link-${kind}-${l.issue}`}
              className={l.met ? "line-through" : undefined}
            >
              <TicketTitle
                variant="link"
                issue={l.issue}
                title={l.title ?? ""}
                href={href}
              />
              {l.stage ? (
                <span className="text-slate-500"> ({l.stage})</span>
              ) : null}
            </li>
          );
        })}
      </ul>
    </Section>
  );
}

function Checks({
  repo,
  flow,
  checks,
  waits,
}: {
  repo: string;
  flow: string;
  checks: FlowCheck[];
  waits: Detail["waits"];
}) {
  const [shown, setShown] = useState<string | null>(null);
  if (checks.length === 0 && waits.length === 0)
    return <p className="text-slate-500">No checks yet.</p>;
  return (
    <>
      {waits.length > 0 ? (
        <p data-testid="check-waits" className="text-xs text-slate-500">
          Waited in the check queue {waits.length} time
          {waits.length === 1 ? "" : "s"}
          {waits.some((w) => w.position !== null)
            ? ` (up to position ${Math.max(...waits.map((w) => w.position ?? 0))})`
            : ""}
          .
        </p>
      ) : null}
      <ul className="space-y-1">
        {checks.map((c, i) => {
          const key = `${c.ts}-${i}`;
          return (
            <li key={key} data-testid="check-row">
              <div className="flex flex-wrap items-center gap-2">
                <span className={c.ok ? "text-green-700" : "text-red-700"}>
                  {c.ok ? "pass" : c.timed_out ? "timed out" : "fail"}
                </span>
                <span>{c.mode}</span>
                <span className="text-slate-500">
                  {formatOptionalDuration(
                    c.duration_secs,
                    c.duration_estimated,
                  )}
                </span>
                {c.waited ? (
                  <span className="text-xs text-slate-500">
                    queued at position {c.waited.position ?? "?"}
                  </span>
                ) : null}
                <Ago iso={c.ts} />
                {c.log ? (
                  <button
                    type="button"
                    className="text-xs text-blue-700 underline"
                    onClick={() => setShown(shown === c.log ? null : c.log)}
                  >
                    {shown === c.log ? "Hide log" : "View log"}
                  </button>
                ) : null}
              </div>
              {c.log && shown === c.log ? (
                <CheckLogView repo={repo} flow={flow} name={c.log} />
              ) : null}
            </li>
          );
        })}
      </ul>
    </>
  );
}

function Calls({ calls }: { calls: FlowCall[] }) {
  if (calls.length === 0)
    return <p className="text-slate-500">No model calls yet.</p>;
  const groups = new Map<string, FlowCall[]>();
  for (const c of calls)
    groups.set(c.stage, [...(groups.get(c.stage) ?? []), c]);
  return (
    <>
      {[...groups.entries()].map(([stage, rows]) => (
        <details key={stage} data-testid={`calls-${stage}`}>
          <summary className="cursor-pointer">
            {stage || "(before any stage)"}: {rows.length} call
            {rows.length === 1 ? "" : "s"},{" "}
            {usd(rows.reduce((a, r) => a + r.cost_usd, 0))}
          </summary>
          <table className="w-full text-left text-xs">
            <tbody>
              {rows.map((r, i) => (
                <tr
                  key={`${r.ts}-${i}`}
                  data-testid="call-row"
                  className={r.ok ? "" : "text-red-700"}
                >
                  <td>{r.role}</td>
                  <td>{r.model}</td>
                  <td>{formatOptionalDuration(r.duration_secs)}</td>
                  <td>{r.turns ?? ""} turns</td>
                  <td>{usd(r.cost_usd)}</td>
                  <td>{r.ok ? "ok" : "failed"}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </details>
      ))}
    </>
  );
}

/** The flow's heading and summary lines. Its own component so the ticket lookup runs once the flow has loaded. */
function FlowHeader({
  d,
  repo,
  hideTitle,
  issueHref,
  testsLine,
  actions,
}: {
  d: Detail;
  repo: string;
  hideTitle: boolean;
  issueHref: string | null;
  testsLine: string | null;
  actions: ReactNode;
}) {
  const ref = useTicketRef(d.repo || repo, d.issue);
  return (
    <header className="space-y-1">
      <h3 className={hideTitle ? "sr-only" : "font-semibold"}>
        <TicketTitle
          variant="flow"
          repo={d.repo}
          issue={d.issue}
          title={d.title}
          href={issueHref}
        />
      </h3>
      <p className="flex flex-wrap gap-x-3 text-sm text-slate-600">
        <PriorityBadge
          priority={d.priority}
          reason={ref?.priority_reason}
          testId="detail-priority"
        />
        <span data-testid="detail-state">
          {d.stage} / {d.status}
        </span>
        <span data-testid="detail-in-state">
          in this state {formatOptionalDuration(d.in_state_secs)}
        </span>
        <span data-testid="detail-total">
          total {formatOptionalDuration(d.total_secs)}
        </span>
        <span data-testid="detail-cost">{usd(d.cost_usd ?? 0)}</span>
      </p>
      {testsLine ? (
        <p data-testid="detail-tests" className="text-sm text-slate-600">
          {testsLine}
        </p>
      ) : null}
      {d.shutdown_skip && d.status !== "done" ? (
        <p
          data-testid="detail-shutdown-skip"
          className="text-sm text-amber-800"
        >
          Not restarted after shutdown: {d.shutdown_skip}
        </p>
      ) : null}
      {actions}
    </header>
  );
}

/** The whole detail of one flow. Used in the Board drawer and on /flow/<repo>/<flow>. */
export function FlowDetail({
  repo,
  flow,
  actions,
  hideTitle = false,
  issueUrlBase,
}: {
  repo: string;
  flow: string;
  /** The caller already shows the title (the drawer); keep it for screen readers only. */
  hideTitle?: boolean;
  /** Extra controls under the header (the drawer's priority select). */
  actions?: ReactNode;
  /** Base URL for GitHub issue links, e.g., https://github.com/owner/repo */
  issueUrlBase?: string | null;
}) {
  const q = useFlow(repo, flow);
  const lineupQ = useCheckQueue();
  const testsLine = flowTestsLine(
    lineupQ.data,
    repo,
    flow,
    Math.max(
      0,
      Math.floor((Date.now() - (lineupQ.dataUpdatedAt || Date.now())) / 1000),
    ),
  );
  if (q.isError)
    return (
      <p role="alert" className="text-red-700">
        Flow detail unavailable: {q.error.message}
      </p>
    );
  const d = q.data;
  if (!d) return <p className="text-slate-500">Loading flow...</p>;
  const stages = d.stages ?? [];
  const checks = d.checks ?? [];
  const waits = d.waits ?? [];
  const pr = prUrl(d.pr ?? null);
  const issueHref = issueUrlFromPr(pr, d.issue);
  const nowIdx = stages.reduce((last, s, i) => (s.end === null ? i : last), -1);
  const stop = d.stop ?? null;
  return (
    <div data-testid="flow-detail" className="space-y-3">
      <FlowHeader
        d={d}
        repo={repo}
        hideTitle={hideTitle}
        issueHref={issueHref}
        testsLine={testsLine}
        actions={actions}
      />

      <LinkList
        repo={d.repo || repo}
        kind="requires"
        title="Requires"
        links={d.requires ?? []}
        issueUrlBase={issueUrlBase}
      />
      <LinkList
        repo={d.repo || repo}
        kind="required-by"
        title="Required by"
        links={d.required_by_links ?? []}
        issueUrlBase={issueUrlBase}
      />
      <LinkList
        repo={d.repo || repo}
        kind="related"
        title="Related"
        links={d.related_links ?? []}
        issueUrlBase={issueUrlBase}
      />

      {stop || (d.stops ?? []).length > 0 ? (
        <Section title="Stops" testid="section-stops">
          {(d.stops ?? []).map((s, i) => (
            <p key={`${s.ts}-${i}`} data-testid="stop-row">
              <strong>{s.cls}</strong>: {s.reason} <Ago iso={s.ts} />
            </p>
          ))}
          {stop && !stop.suitability ? (
            <StopSummary
              stage={stop.stage ?? d.stage}
              cls={stop.cls}
              reason={stop.reason}
              evidence={stop.evidence}
              repo={d.repo || repo}
              flow={flow}
              worktree={stop.worktree ?? d.worktree}
              blocked={stop.blocked}
              lastRefusal={stop.last_refusal ?? null}
              copy={stop.copy ?? null}
              card={stop.card ?? null}
              actions={stop.actions ?? null}
            />
          ) : null}
          {stop?.card && !stop.suitability && stop.actions?.length ? (
            <ul
              className="list-disc pl-5 text-sm text-slate-700"
              data-testid="stop-options"
            >
              {stop.actions.map((a) => (
                <li key={a.kind}>
                  <strong>{a.label}</strong>: {a.effect}
                </li>
              ))}
            </ul>
          ) : null}
          {stop?.suitability ? (
            <NotFitBlock
              repo={d.repo || repo}
              issue={d.issue}
              suitability={stop.suitability}
            />
          ) : null}
          <SaveFollowups
            repo={d.repo || repo}
            issue={d.issue}
            flow={flow}
            rows={stop?.followups}
          />
          {stop && stop.cls !== "split" && !stop.suitability ? (
            <StopActions
              repo={d.repo || repo}
              issue={d.issue}
              stage={stop.stage}
              blocked={stop.blocked}
              dirty={stop.dirty}
              dirtyProtected={stop.dirty_protected}
              gitInProgress={stop.git_in_progress}
              cls={stop.cls}
              branch={d.branch}
            />
          ) : null}
          {stop?.resume_command && stop.cls !== "split" && !stop.suitability ? (
            <p className="flex items-center gap-2">
              <code data-testid="resume-command">{stop.resume_command}</code>
              <Copy text={stop.resume_command} label="resume command" />
            </p>
          ) : null}
        </Section>
      ) : null}

      <Section title="Stages" testid="section-stages">
        {stages.length === 0 ? (
          <p className="text-slate-500">No stages yet.</p>
        ) : (
          <ol className="flex flex-wrap gap-2">
            {stages.map((s, i) => (
              <li
                key={`${s.stage}-${s.run}`}
                data-testid={`stage-${s.stage}-${s.run}`}
                aria-current={i === nowIdx ? "step" : undefined}
                className={`rounded border px-2 py-1 text-xs ${i === nowIdx ? "border-blue-600 bg-blue-50" : "border-slate-300"}`}
              >
                <div className="font-semibold">
                  {s.stage}
                  {s.run > 1 ? ` (round ${s.run})` : ""}
                </div>
                <div>
                  {s.end === null ? "running " : ""}
                  {formatOptionalDuration(
                    s.duration_secs ??
                      (s.start
                        ? Math.max(0, (Date.now() - Date.parse(s.start)) / 1000)
                        : null),
                  )}
                </div>
                <div>{usd(s.cost_usd)}</div>
                <Ago iso={s.start} />
              </li>
            ))}
          </ol>
        )}
        {(d.review_round ?? 0) > 0 || (d.sendbacks ?? 0) > 0 ? (
          <p data-testid="rounds" className="text-xs text-slate-600">
            review round {d.review_round}, {d.sendbacks} send-back
            {d.sendbacks === 1 ? "" : "s"}
          </p>
        ) : null}
      </Section>

      <Section title="Journal" testid="section-journal">
        {(d.journal ?? []).length === 0 ? (
          <p className="text-slate-500">Nothing written yet.</p>
        ) : (
          <ul className="space-y-1">
            {(d.journal ?? []).map((j, i) => (
              <li key={`${j.ts}-${i}`} data-testid="journal-row">
                <Ago iso={j.ts} /> <span>{j.text}</span>
              </li>
            ))}
          </ul>
        )}
      </Section>

      <Section title="Questions" testid="section-questions">
        {(d.open_questions ?? []).map((c) => (
          <p key={c.id} data-testid="open-question">
            <strong>{c.stage}</strong>: {c.decision}{" "}
            <a className="text-blue-700 underline" href="/">
              Answer in Needs you
            </a>
          </p>
        ))}
        {(d.answered_questions ?? []).map((c, i) => (
          <p
            key={`${repo}/${flow}/${c.id}-${i}`}
            data-testid="answered-question"
          >
            {c.question || c.id}: <em>{c.answer}</em> <Ago iso={c.ts} />
            {typeof d.epic_group === "number" && !isReused(c) ? (
              <MakeRuleButton
                repo={d.repo || repo}
                issue={d.issue}
                epic={d.epic_group}
                answered={c}
              />
            ) : null}
          </p>
        ))}
        <ReusedAnswers
          repo={d.repo || repo}
          issue={d.issue}
          answered={d.answered_questions ?? []}
        />
        {(d.open_questions ?? []).length +
          (d.answered_questions ?? []).length ===
        0 ? (
          <p className="text-slate-500">No questions.</p>
        ) : null}
      </Section>

      <Section title="Checks" testid="section-checks">
        <Checks
          repo={d.repo || repo}
          flow={flow}
          checks={checks}
          waits={waits}
        />
      </Section>

      <Section title="Heals" testid="section-heals">
        {(d.heals ?? []).length === 0 ? (
          <p className="text-slate-500">No heals.</p>
        ) : (
          (d.heals ?? []).map((h, i) => (
            <p key={`${h.ts}-${i}`} data-testid="heal-row">
              <strong>{h.cause}</strong>: {h.action}
              {h.commit ? (
                <>
                  {" "}
                  <code>{h.commit.slice(0, 8)}</code>
                </>
              ) : null}{" "}
              <Ago iso={h.ts} />
            </p>
          ))
        )}
      </Section>

      <Section title="Model calls" testid="section-calls" open={false}>
        <Calls calls={d.calls ?? []} />
      </Section>

      <Section title="Links" testid="section-links">
        <dl className="space-y-1">
          {d.worktree ? (
            <div className="flex items-center gap-2">
              <dt className="text-slate-500">Worktree</dt>
              <dd>
                <code>{d.worktree}</code>
              </dd>
              <Copy text={d.worktree} label="worktree path" />
            </div>
          ) : null}
          {d.branch ? (
            <div className="flex items-center gap-2">
              <dt className="text-slate-500">Branch</dt>
              <dd>
                <code>{d.branch}</code>
              </dd>
              <Copy text={d.branch} label="branch" />
            </div>
          ) : null}
          {pr ? (
            <div className="flex items-center gap-2">
              <dt className="text-slate-500">PR</dt>
              <dd>
                <a className="text-blue-700 underline" href={pr}>
                  {pr}
                </a>
              </dd>
            </div>
          ) : null}
          {d.head ? (
            <div className="flex items-center gap-2">
              <dt className="text-slate-500">Head</dt>
              <dd>
                <code>{d.head.slice(0, 12)}</code>
              </dd>
              <Copy text={d.head} label="head commit" />
            </div>
          ) : null}
        </dl>
      </Section>
    </div>
  );
}
