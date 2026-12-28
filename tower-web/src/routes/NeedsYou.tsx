import { useCallback, useLayoutEffect, useRef, useState } from "react";
import { OrchestratorNotice } from "../components/OrchestratorNotice";
import { OtherNeedsYou } from "../components/OtherNeedsYou";
import { SearchBox } from "../components/SearchBox";
import { SetAsideList } from "../components/SetAsideList";
import { TicketRow } from "../components/TicketRow";
import { type Drafts, isPicked } from "../drafts";
import { groupByEpic } from "../epicGroups";
import {
  keyOf,
  pickActive,
  ticketDomId,
  useJump,
  useJumpOnActiveChange,
  useSetAside,
} from "../focus";
import { insertAtRank, useInFlight } from "../inflight";
import { needKey } from "../needsRule";
import { PRIORITY_URGENT } from "../priority";
import { matchesQuery, type SearchFields } from "../search";
import { ticketIndex, ticketKey } from "../ticketRef";
import { ENTRY_STATUS, needsYouKind } from "../ticketStatus";
import type {
  NeedsEntry,
  Receipt,
  Snapshot,
  TicketRow as TicketRowData,
} from "../types";

function visible(snapshot: Snapshot, e: NeedsEntry): boolean {
  // A hidden repo is never shown, stops and priority 100 included (#1130).
  return snapshot.view.repos[e.repo]?.shown !== false;
}

/** Live ticket rows that need a human, in shown repos, with no entry in needs.entries and not on screen. */
function otherTickets(
  snapshot: Snapshot,
  taken: ReadonlySet<string>,
): { repo: string; row: TicketRowData }[] {
  if (snapshot.needs.entries === undefined) return [];
  const out: { repo: string; row: TicketRowData }[] = [];
  for (const [repo, rows] of Object.entries(snapshot.tickets ?? {})) {
    if (snapshot.view.repos[repo]?.shown === false) continue;
    for (const row of rows) {
      if ((row.registry_state ?? row.state) === "removed") continue;
      if (row.needs_you !== true) continue;
      if (taken.has(keyOf({ repo, issue: row.issue }))) continue;
      out.push({ repo, row });
    }
  }
  return out;
}

function otherFields(repo: string, row: TicketRowData): SearchFields {
  // The same words the entry rows use (kind:question, status:stopped ...), so the search means one thing.
  const needs = needsYouKind(row);
  const kind = needs ? needKey(needs) : null;
  return {
    issue: row.issue,
    title: row.title,
    stage: row.stage ?? "",
    repo,
    epic: row.epic ?? null,
    kind,
    status: kind && kind !== "information" ? entryStatus(kind) : null,
    reason: null,
  };
}

function hasDraft(key: string): boolean {
  try {
    const saved = localStorage.getItem(`tower:drafts:${key}`);
    // Words already sent are kept on screen but are not unsent work.
    const drafts: Drafts = JSON.parse(saved ?? "{}");
    return Object.values(drafts).some(isPicked);
  } catch {
    return false;
  }
}

function worktreeOf(snapshot: Snapshot, e: NeedsEntry): string | null {
  const rows = snapshot.flows[e.repo] ?? [];
  return rows.find((r) => r.name === e.flow)?.worktree ?? null;
}

/** The `status:` word of an entry kind; a ticket on its human steps is a waiting_human flow. */
function entryStatus(kind: NeedsEntry["kind"]): string {
  return kind === "human_steps" ? "waiting_human" : ENTRY_STATUS[kind];
}

function needsFields(e: NeedsEntry): SearchFields {
  return {
    issue: e.issue,
    title: e.title,
    stage: e.stage,
    repo: e.repo,
    epic: e.epic ?? null,
    kind: e.kind,
    status: entryStatus(e.kind),
    reason: e.reason,
  };
}

export function NeedsYou(props: { snapshot: Snapshot }) {
  const { snapshot } = props;

  const [query, setQuery] = useState("");
  const [byEpic, setByEpic] = useState(false);

  // Every waiting ticket is a row: the full list when the server sends it, else the top tickets.
  // "Left the snapshot" (read-only until Re-sort) is judged against this unfiltered list; the repo filter
  // (visible) is applied only when building `listed`, so hiding a repo hides its rows instead of
  // turning them into false "No longer waiting here" rows.
  const serverList = snapshot.needs.entries ?? snapshot.needs.top;
  const serverKeys = serverList.map(keyOf);
  const serverSet = new Set(serverKeys);
  const serverShown = serverList.filter((e) => visible(snapshot, e));
  const serverShownKeys = serverShown.map(keyOf);

  // Sticky order: rows on screen keep their place; new rows append in server order. Re-sort adopts the server order.
  // A ticket you sent something for that left and came back is inserted at its server rank instead, but never
  // above the ticket you are reading, so it cannot push that one away.
  // New keys are added during render (adjust-state-while-rendering), not in an effect, so a refetch never
  // paints a frame with the stale order.
  const [storedOrder, setStoredOrder] = useState<string[]>(() => serverKeys);
  const returning = useRef<Set<string>>(new Set());
  const activeKey = useRef<string | undefined>(undefined);
  // Tickets asking about the words the reader typed: they come back right below the one being read.
  const sentBack = new Set(
    serverList
      .filter((e) => e.cards.some((c) => c.open_reason || c.followup_of))
      .map(keyOf),
  );
  const comeBack = (list: string[], key: string) => {
    const rest = list.filter((k) => k !== key);
    // Second place, or just below the active row when that one is further down.
    const reading = rest.indexOf(activeKey.current ?? "");
    const floor = Math.max(reading, 0) + 1;
    const at = sentBack.has(key)
      ? floor
      : Math.max(floor, insertAtRank(rest, key, serverKeys).indexOf(key));
    rest.splice(at, 0, key);
    return rest;
  };
  const fresh = serverKeys.filter((k) => !storedOrder.includes(k));
  let order = storedOrder;
  for (const k of fresh) {
    order = returning.current.has(k) ? comeBack(order, k) : [...order, k];
  }
  if (fresh.length > 0) setStoredOrder(order);
  // The last entry seen per key, so a row that left the snapshot stays in place (read-only) until Re-sort.
  // Written during render on purpose: each write stores the current props' entry under its own key, so it is
  // idempotent and a StrictMode double render writes the same values. Keep any write added here idempotent.
  const lastSeen = useRef<Map<string, NeedsEntry>>(new Map());
  for (const entry of serverList) lastSeen.current.set(keyOf(entry), entry);
  // Rows the reader opened by hand. The active ticket is open too (see focus.ts); a row collapsed by hand is
  // set aside, so the next ticket becomes the active one.
  const [openByHand, setOpenByHand] = useState<ReadonlySet<string>>(new Set());
  const aside = useSetAside();
  const jump = useJump();

  // Tickets with a command on its way. Their rows stay mounted but hidden, so a failure brings back the
  // typed text and the error.
  const flights = useInFlight(snapshot, lastSeen.current);
  // What the human has put into a row: a row they are using is kept, greyed, when it leaves the list.
  const typed = useRef<Set<string>>(new Set());
  const opened = useRef<Set<string>>(new Set());
  const wasSent = useRef<Set<string>>(new Set());
  // Sent, but the command settled with the entry unchanged (a lagging snapshot): still owed a place when it returns.
  const lapsed = useRef<Set<string>>(new Set());
  const receipts = useRef<Map<string, Receipt>>(new Map());
  const keepReceipt = useCallback((key: string, receipt?: Receipt) => {
    if (receipt) receipts.current.set(key, receipt);
    else receipts.current.delete(key);
  }, []);

  useLayoutEffect(() => {
    const drop: string[] = [];
    const rerank: string[] = [];
    let demote: string | undefined;
    for (const key of order) {
      const flight = flights.get(key);
      const live = serverSet.has(key);
      if (live) returning.current.delete(key);
      if (flight) wasSent.current.add(key);
      const sent = wasSent.current.has(key);
      if (!live) {
        const using =
          typed.current.has(key) ||
          (opened.current.has(key) && openByHand.has(key)) ||
          hasDraft(key);
        if (sent || !using) drop.push(key);
      } else if ((sent || lapsed.current.has(key)) && !flight) {
        wasSent.current.delete(key);
        if (flights.changed(key)) {
          lapsed.current.delete(key);
          typed.current.delete(key);
          rerank.push(key);
        } else {
          lapsed.current.add(key);
          // It keeps its place, except that it does not take the top back.
          if (sent && key === order[0] && order.length > 1) demote = key;
        }
      }
    }
    if (drop.length === 0 && rerank.length === 0 && !demote) return;
    for (const key of drop) {
      const sent = wasSent.current.delete(key);
      if (lapsed.current.delete(key) || sent) returning.current.add(key);
      lastSeen.current.delete(key);
      typed.current.delete(key);
      opened.current.delete(key);
    }
    let next = order.filter((k) => !drop.includes(k));
    for (const key of rerank) next = comeBack(next, key);
    if (demote) {
      const at = next.indexOf(demote);
      if (at === 0) next.splice(1, 0, ...next.splice(0, 1));
    }
    setStoredOrder(next);
  });

  const listed = order.flatMap((key) => {
    const entry = lastSeen.current.get(key);
    if (!entry || !visible(snapshot, entry)) return [];
    return [{ key, entry, readOnly: !serverSet.has(key) }];
  });
  const waiting = listed.filter((d) => !flights.has(d.key));

  const matching = listed.filter(({ entry }) =>
    matchesQuery(needsFields(entry), query),
  );
  const shown = matching.filter((d) => !flights.has(d.key));

  // A ticket moving above the active one does not take over from a row the reader has typed or picked in.
  const inUse = waiting.find(
    (d) =>
      d.key === activeKey.current &&
      !d.readOnly &&
      !aside.isAside(d.entry) &&
      (typed.current.has(d.key) || hasDraft(d.key)),
  );
  const activeRow = inUse ?? pickActive(waiting, aside.isAside);
  const active = activeRow?.key;
  activeKey.current = active;
  const isExpanded = (key: string) => key === active || openByHand.has(key);
  useJumpOnActiveChange(
    activeRow
      ? {
          key: activeRow.key,
          id: ticketDomId(activeRow.entry.repo, activeRow.entry.issue),
        }
      : undefined,
    jump,
  );

  // Changed rows: every listed row that left the snapshot, plus every listed live row whose index differs
  // from its index in the server's (filtered) order. The count is positional (the plan's "keys whose position
  // differs"), so one new ticket the server ranks first, which appends at the bottom, shifts and counts every row.
  // Rows hidden by the repo filter or in flight are not counted.
  const present = waiting.filter((d) => !d.readOnly).map((d) => d.key);
  const ranked = serverShownKeys.filter((k) => !flights.has(k));
  const moved = present.filter((k, i) => ranked[i] !== k).length;
  const vanished = waiting.length - present.length;
  const changed = moved + vanished;
  const hasChanges = changed > 0;

  // Count urgent entries that are hidden by the search
  // Urgent is the effective priority, as the row's badge and Urgent tag show it.
  const index = ticketIndex(snapshot);
  const effectiveOf = (entry: NeedsEntry) =>
    index.get(ticketKey(entry.repo, entry.issue))?.priority_reason?.effective ??
    entry.priority;
  const urgentHidden = waiting.filter(
    ({ entry }) =>
      effectiveOf(entry) >= PRIORITY_URGENT &&
      !matchesQuery(needsFields(entry), query),
  ).length;

  // Render OrchestratorNotice for each repo in serverShown
  const repoNotices = [...new Set(serverShown.map((e) => e.repo))];

  const isSearching = query.trim() !== "";
  const matchingOrSent = listed.filter(
    (d) => flights.has(d.key) || matching.includes(d),
  );

  // Tickets that need a human but have no entry: not in needs.entries, on screen, in flight, or set aside
  // (finished, or waiting on another ticket).
  const taken = new Set<string>([
    ...serverKeys,
    ...(snapshot.needs.finished ?? []).map(keyOf),
    ...(snapshot.needs.waiting ?? []).map(keyOf),
    ...listed.map((d) => d.key),
    ...flights.keys(),
  ]);
  const others = otherTickets(snapshot, taken);
  // Filtered by the search, but not counted in the search totals.
  const othersShown = others.filter(({ repo, row }) =>
    matchesQuery(otherFields(repo, row), query),
  );

  const row = ({ key, entry, readOnly }: (typeof matching)[number]) => (
    <div
      key={key}
      hidden={flights.has(key)}
      onInputCapture={() => typed.current.add(key)}
    >
      <TicketRow
        entry={entry}
        held={entry.held_by}
        worktree={worktreeOf(snapshot, entry)}
        expanded={isExpanded(key)}
        setAside={aside.isAside(entry) && !isExpanded(key)}
        onToggle={() => {
          opened.current.add(key);
          const opening = !isExpanded(key);
          setOpenByHand((prev) => {
            const next = new Set(prev);
            if (opening) next.add(key);
            else next.delete(key);
            return next;
          });
          if (opening) {
            aside.release(key);
            jump(ticketDomId(entry.repo, entry.issue));
          } else {
            aside.setAside(entry);
          }
        }}
        color={snapshot.repo_meta?.[entry.repo]?.color ?? null}
        issueUrlBase={snapshot.repo_meta?.[entry.repo]?.issue_url_base ?? null}
        readOnly={readOnly}
        keptReceipt={receipts.current.get(key)}
        onReceipt={(receipt) => keepReceipt(key, receipt)}
      />
    </div>
  );

  return (
    <div className="space-y-4">
      {repoNotices.map((repo) => (
        <OrchestratorNotice
          key={repo}
          repo={repo}
          state={snapshot.orchestrators?.[repo]}
        />
      ))}
      <SearchBox
        query={query}
        onChange={setQuery}
        shown={shown.length}
        total={waiting.length}
        urgentHidden={urgentHidden > 0 ? urgentHidden : undefined}
      />
      <label className="flex items-center gap-1 text-sm">
        <input
          type="checkbox"
          checked={byEpic}
          onChange={(e) => setByEpic(e.target.checked)}
        />
        Group by epic
      </label>
      {waiting.length === 0 && others.length === 0 && !isSearching && (
        <p className="text-slate-500">Nothing is waiting on you.</p>
      )}
      {hasChanges && (
        <button
          type="button"
          className="rounded border border-slate-300 px-3 py-1 text-sm"
          onClick={() => {
            for (const k of order) {
              if (!serverSet.has(k)) lastSeen.current.delete(k);
            }
            activeKey.current = undefined;
            setStoredOrder(serverKeys);
          }}
        >
          Re-sort ({changed} changed)
        </button>
      )}
      {byEpic
        ? groupByEpic(matchingOrSent, (d) => d.entry.epic).flatMap(
            (g, groupIdx) => [
              <h2
                hidden={g.items.every((d) => flights.has(d.key))}
                key={`epic-heading-${groupIdx}`}
                className="text-xs font-semibold uppercase text-slate-500 mt-2"
                data-testid="epic-heading"
              >
                {g.label}
              </h2>,
              ...g.items.map((item) => row(item)),
            ],
          )
        : matchingOrSent.map(row)}
      <OtherNeedsYou tickets={othersShown} />
      <SetAsideList
        snapshot={snapshot}
        entries={snapshot.needs.finished}
        title="Finished"
        testId="needs-finished"
        putAway
      />
      <SetAsideList
        snapshot={snapshot}
        entries={snapshot.needs.waiting}
        title="Waiting on another ticket"
        testId="needs-waiting"
        putAway
      />
      {flights.size > 0 && (
        <section aria-label="In progress" className="text-sm text-slate-600">
          <h2 className="text-xs font-semibold uppercase text-slate-500">
            In progress
          </h2>
          <ul>
            {[...flights.entries()].map(([key, f]) => (
              <li key={key}>
                {key} · {f.what} · {f.state}
              </li>
            ))}
          </ul>
        </section>
      )}
    </div>
  );
}
