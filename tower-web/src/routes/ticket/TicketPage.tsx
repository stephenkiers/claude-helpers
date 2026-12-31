import { type KeyboardEvent, useEffect, useId, useRef, useState } from "react";
import { AppLink } from "../../components/AppLink";
import { ErrorNotice } from "../../components/ErrorNotice";
import { queryErrorId } from "../../dismissStore";
import { keyOf } from "../../focus";
import { issueUrl } from "../../links";
import { qk, useSnapshot } from "../../queries";
import type { Snapshot } from "../../types";
import { boardHref } from "../board/boardReturn";
import { JournalTab } from "./JournalTab";
import { NeedsTab } from "./NeedsTab";
import { OverviewTab } from "./OverviewTab";
import { TicketHead } from "./TicketHead";
import {
  type TicketSearch,
  type TicketTab,
  type TicketView,
  ticketView,
} from "./ticketModel";

const LINK = "text-blue-700 underline";
const TABS: readonly TicketTab[] = ["needs", "overview", "journal"];

interface Props {
  repo: string;
  issue: number;
  search: TicketSearch;
  /** Replaces the page's search params. */
  onSearchChange: (next: TicketSearch) => void;
}

function tabLabel(tab: TicketTab, openCount: number): string {
  if (tab === "overview") return "Overview";
  if (tab === "journal") return "Journal";
  return openCount > 0 ? `Needs you (${openCount})` : "Needs you";
}

function RunSwitcher({
  view,
  onChoose,
}: {
  view: TicketView;
  onChoose: (flow: string) => void;
}) {
  if (view.flows.length < 2) return null;
  return (
    <label className="flex items-center gap-2 text-sm">
      Run
      <select
        className="rounded border border-slate-300 px-1"
        value={view.flow?.name}
        onChange={(e) => onChoose(e.target.value)}
      >
        {view.flows.map((f) => (
          <option key={f.name} value={f.name}>
            {f.name} ({f.stage} / {f.status})
          </option>
        ))}
      </select>
    </label>
  );
}

/** The page of a ticket Tower holds. Keyed by ticket, so its default tab and drafts never move to another. */
function Body({
  snapshot,
  view,
  repo,
  issue,
  search,
  onSearchChange,
}: Props & { snapshot: Snapshot; view: TicketView }) {
  const id = useId();
  const tabRefs = useRef(new Map<TicketTab, HTMLButtonElement>());
  // Worked out once, so answering the last card does not switch tabs.
  const [defaultTab] = useState<TicketTab>(
    view.openCount > 0 ? "needs" : "overview",
  );
  const active = search.tab ?? defaultTab;
  const issueUrlBase = snapshot.repo_meta?.[repo]?.issue_url_base ?? null;

  // The active tab belongs in the URL, so a reload keeps it. Only on arrival: writing later could pull a
  // reader who is leaving back to this page.
  const arrival = useRef({ search, onSearchChange, defaultTab });
  useEffect(() => {
    const at = arrival.current;
    if (!at.search.tab) at.onSearchChange({ ...at.search, tab: at.defaultTab });
  }, []);

  const choose = (tab: TicketTab) => onSearchChange({ ...search, tab });
  const onKeyDown = (e: KeyboardEvent) => {
    const at = TABS.indexOf(active);
    const to = {
      ArrowRight: (at + 1) % TABS.length,
      ArrowLeft: (at + TABS.length - 1) % TABS.length,
      Home: 0,
      End: TABS.length - 1,
    }[e.key];
    const next = to === undefined ? undefined : TABS[to];
    if (!next) return;
    e.preventDefault();
    choose(next);
    tabRefs.current.get(next)?.focus();
  };
  const panel = (tab: TicketTab) => ({
    role: "tabpanel" as const,
    id: `${id}-${tab}-panel`,
    "aria-labelledby": `${id}-${tab}`,
  });

  return (
    <div className="space-y-4">
      <TicketHead snapshot={snapshot} repo={repo} issue={issue} view={view} />
      <RunSwitcher
        view={view}
        onChoose={(flow) => onSearchChange({ ...search, tab: active, flow })}
      />
      <div
        role="tablist"
        aria-label="Ticket"
        className="flex gap-4 border-b border-slate-200"
      >
        {TABS.map((tab) => {
          const selected = tab === active;
          const quiet = tab === "needs" && view.openCount === 0;
          return (
            <button
              key={tab}
              ref={(el) => {
                if (el) tabRefs.current.set(tab, el);
                else tabRefs.current.delete(tab);
              }}
              type="button"
              role="tab"
              id={`${id}-${tab}`}
              aria-selected={selected}
              aria-controls={
                selected || tab === "needs" ? `${id}-${tab}-panel` : undefined
              }
              tabIndex={selected ? 0 : -1}
              onClick={() => choose(tab)}
              onKeyDown={onKeyDown}
              className={`-mb-px border-b-2 px-1 pb-1 ${
                selected
                  ? "border-slate-800 font-semibold"
                  : "border-transparent"
              } ${quiet ? "text-slate-500" : ""}`}
            >
              {tabLabel(tab, view.openCount)}
            </button>
          );
        })}
      </div>
      {/* Stays mounted, so typed text survives a tab change. The others mount only while open, so they do
          not poll unseen. */}
      <div {...panel("needs")} hidden={active !== "needs"}>
        <NeedsTab snapshot={snapshot} repo={repo} issue={issue} view={view} />
      </div>
      {active === "overview" ? (
        <div {...panel("overview")}>
          <OverviewTab
            repo={repo}
            issue={issue}
            view={view}
            issueUrlBase={issueUrlBase}
          />
        </div>
      ) : null}
      {active === "journal" ? (
        <div {...panel("journal")}>
          <JournalTab repo={repo} issue={issue} flow={view.flow?.name} />
        </div>
      ) : null}
    </div>
  );
}

/** /ticket/<repo>/<issue>: everything Tower knows about one ticket. */
export function TicketPage(props: Props) {
  const { repo, issue, search } = props;
  const snap = useSnapshot();
  const snapshot = snap.data;
  if (!snapshot)
    return snap.isError ? (
      <ErrorNotice
        message={`Tower's data is unavailable: ${snap.error.message}`}
        doing="Loading a ticket"
        place={{ kind: "ticket", repo, issue }}
        dismiss={{ kind: "hide", id: queryErrorId(qk.snapshot) }}
      />
    ) : (
      <p className="text-slate-500">Loading ticket...</p>
    );

  const view = ticketView(snapshot, repo, issue, search.flow);
  const held =
    view.row ||
    view.flow ||
    view.entry ||
    view.finished.length > 0 ||
    view.waiting.length > 0;
  if (!held) {
    const base = snapshot.repo_meta?.[repo]?.issue_url_base;
    return (
      <div className="space-y-3">
        <AppLink className={`text-sm ${LINK}`} href={boardHref()}>
          ‹ Board
        </AppLink>
        <p>
          Tower does not track #{issue} in {repo}.
        </p>
        {base ? (
          <a className={LINK} href={issueUrl(base, issue)}>
            Open #{issue} on GitHub
          </a>
        ) : null}
      </div>
    );
  }
  return (
    <Body
      key={keyOf({ repo, issue })}
      {...props}
      snapshot={snapshot}
      view={view}
    />
  );
}
