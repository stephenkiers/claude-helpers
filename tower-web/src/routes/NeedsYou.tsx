import { useQueryClient } from "@tanstack/react-query";
import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from "react";
import { EpicCloseCard } from "../components/EpicCloseCard";
import { OrchestratorNotice } from "../components/OrchestratorNotice";
import { OtherNeedsYou } from "../components/OtherNeedsYou";
import { SearchBox } from "../components/SearchBox";
import { SetAsideList } from "../components/SetAsideList";
import { TicketRow } from "../components/TicketRow";
import { groupByEpic } from "../epicGroups";
import {
  keyOf,
  pickActive,
  ticketDomId,
  useJump,
  useJumpOnActiveChange,
  useSetAside,
} from "../focus";
import { useInFlight } from "../inflight";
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

/** The one ticket the reader is on: it keeps its place in the list while everything else re-sorts. */
interface Selected {
  key: string;
  /** Its position in the list when it was selected. */
  index: number;
}

/** Outlives the page's route, so Board and back keeps the selection; a browser refresh clears it. */
const remembered = new WeakMap<
  object,
  { selected: Selected; entry: NeedsEntry }
>();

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

/**
 * Puts each epic card before the first entry that scores below it. An epic has no flow, so its score is its
 * effective priority alone (no age or kind points); on a tie the entry stays first.
 */
function withEpics<T>(
  entries: readonly T[],
  scoreOf: (item: T) => number,
  epics: readonly { item: T; score: number }[],
): T[] {
  const out = [...entries];
  for (const epic of [...epics].sort((a, b) => b.score - a.score)) {
    const at = out.findIndex((x) => scoreOf(x) < epic.score);
    out.splice(at === -1 ? out.length : at, 0, epic.item);
  }
  return out;
}

function priorityOf(row: TicketRowData): number {
  return row.priority_reason?.effective ?? row.priority;
}

export function NeedsYou(props: { snapshot: Snapshot }) {
  const { snapshot } = props;

  const [query, setQuery] = useState("");
  const [byEpic, setByEpic] = useState(false);

  // Every waiting ticket is a row: the full list when the server sends it, else the top tickets.
  // "Left the snapshot" (read-only) is judged against this unfiltered list; the repo filter
  // (visible) is applied only when building `listed`, so hiding a repo hides its rows instead of
  // turning them into false "No longer waiting here" rows.
  const serverList = snapshot.needs.entries ?? snapshot.needs.top;
  const serverKeys = serverList.map(keyOf);
  const serverSet = new Set(serverKeys);
  const serverShown = serverList.filter((e) => visible(snapshot, e));
  const serverShownKeys = serverShown.map(keyOf);

  // The list follows the server's ranking live. The only thing held still is the selected ticket.
  const client = useQueryClient();
  const [selected, setSelected] = useState<Selected | null>(
    () => remembered.get(client)?.selected ?? null,
  );
  // The last entry seen per key, so the selected ticket (or one whose command is on its way) can still be drawn
  // after it leaves the snapshot. Written during render on purpose: each write stores the current props' entry
  // under its own key, so it is idempotent and a StrictMode double render writes the same values.
  const lastSeen = useRef<Map<string, NeedsEntry>>(new Map());
  const kept = remembered.get(client);
  if (kept && !lastSeen.current.has(kept.selected.key)) {
    lastSeen.current.set(kept.selected.key, kept.entry);
  }
  for (const entry of serverList) lastSeen.current.set(keyOf(entry), entry);
  // Only the selected ticket is remembered once it leaves the snapshot.
  for (const key of lastSeen.current.keys()) {
    if (!serverSet.has(key) && key !== selected?.key) {
      lastSeen.current.delete(key);
    }
  }
  // Rows the reader opened by hand. The active ticket is open too (see focus.ts); a row collapsed by hand is
  // set aside, so the next ticket becomes the active one.
  const [openByHand, setOpenByHand] = useState<ReadonlySet<string>>(new Set());
  const aside = useSetAside();
  const jump = useJump();

  // Tickets with a command on its way. Their rows stay mounted but hidden, so a failure brings back the
  // typed text and the error.
  const flights = useInFlight(snapshot, lastSeen.current);
  const receipts = useRef<Map<string, Receipt>>(new Map());
  const keepReceipt = useCallback((key: string, receipt?: Receipt) => {
    if (receipt) receipts.current.set(key, receipt);
    else receipts.current.delete(key);
  }, []);

  const selectedEntry = selected && lastSeen.current.get(selected.key);
  const held =
    selected &&
    selectedEntry &&
    !flights.has(selected.key) &&
    visible(snapshot, selectedEntry)
      ? selected
      : null;
  const order = serverShownKeys.filter(
    (k) => k !== held?.key && !flights.has(k),
  );
  if (held) order.splice(held.index, 0, held.key);
  order.push(...flights.keys());

  const listed = order.flatMap((key) => {
    const entry = lastSeen.current.get(key);
    if (!entry || !visible(snapshot, entry)) return [];
    return [{ key, entry, readOnly: !serverSet.has(key) }];
  });
  const waiting = listed.filter((d) => !flights.has(d.key));

  const chosen = useRef<string | undefined>(undefined);
  // With nothing selected, the highest ticket not set aside takes the place. A sent ticket stays open, so a
  // refused send still shows its error when the row comes back.
  const next = held ? undefined : pickActive(waiting, aside.isAside);
  const current =
    held ?? (next && { key: next.key, index: order.indexOf(next.key) });
  if (!held && (current?.key ?? null) !== (selected?.key ?? null)) {
    if (selected && flights.has(selected.key)) {
      setOpenByHand((prev) => new Set(prev).add(selected.key));
    }
    chosen.current = undefined;
    setSelected(current ?? null);
  }
  const active = current?.key;
  const activeRow = waiting.find((d) => d.key === active);

  useEffect(() => {
    const entry = selected && lastSeen.current.get(selected.key);
    if (selected && entry) remembered.set(client, { selected, entry });
    else remembered.delete(client);
  });

  // Re-ordering rows can move the one holding the cursor, which blurs it; give the focus back.
  const focused = document.activeElement;
  useLayoutEffect(() => {
    if (
      focused instanceof HTMLElement &&
      focused !== document.body &&
      focused.isConnected &&
      document.activeElement === document.body
    ) {
      focused.focus({ preventScroll: true });
    }
  });

  // The reader chose this ticket: it stays where it is. The one they were on stays open, so nothing shifts.
  const select = (key: string) => {
    if (key === active || !serverSet.has(key)) return;
    chosen.current = key;
    if (active) setOpenByHand((prev) => new Set(prev).add(active));
    setSelected({ key, index: order.indexOf(key) });
  };

  const isExpanded = (key: string) => key === active || openByHand.has(key);
  useJumpOnActiveChange(
    activeRow
      ? {
          key: activeRow.key,
          id: ticketDomId(activeRow.entry.repo, activeRow.entry.issue),
        }
      : undefined,
    jump,
    chosen.current,
  );

  const matching = listed.filter(({ entry }) =>
    matchesQuery(needsFields(entry), query),
  );
  const shown = matching.filter((d) => !flights.has(d.key));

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
  // A ready epic gets a card in the ranked list; the rest stay in the plain list.
  const isReadyEpic = (r: TicketRowData) =>
    r.kind === "epic" && needsYouKind(r) === "information";
  const epics = others.filter(({ row }) => isReadyEpic(row));
  const matches = ({ repo, row }: (typeof others)[number]) =>
    matchesQuery(otherFields(repo, row), query);
  const epicsShown = epics.filter(matches);
  // Filtered by the search, but not counted in the search totals.
  const othersShown = others.filter((o) => !isReadyEpic(o.row) && matches(o));

  const row = ({ key, entry, readOnly }: (typeof matching)[number]) => (
    <div
      key={key}
      hidden={flights.has(key)}
      data-selected={key === active || undefined}
      className={key === active ? "rounded-lg ring-2 ring-blue-500" : ""}
      onInputCapture={() => select(key)}
      onClickCapture={(e) => {
        // Only the ticket's body selects. The header's button decides for itself (onToggle), and changing a
        // priority or following a link up there is not working on the ticket.
        if ((e.target as Element).closest("section")) select(key);
      }}
    >
      <TicketRow
        entry={entry}
        held={entry.held_by}
        worktree={worktreeOf(snapshot, entry)}
        expanded={isExpanded(key)}
        setAside={aside.isAside(entry) && !isExpanded(key)}
        onToggle={() => {
          const opening = !isExpanded(key);
          setOpenByHand((prev) => {
            const next = new Set(prev);
            if (opening) next.add(key);
            else next.delete(key);
            return next;
          });
          if (opening) {
            select(key);
            aside.release(key);
            jump(ticketDomId(entry.repo, entry.issue));
          } else {
            aside.setAside(entry);
            if (key === active) setSelected(null);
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

  const allUrgentHidden =
    urgentHidden +
    epics.filter((o) => priorityOf(o.row) >= PRIORITY_URGENT && !matches(o))
      .length;

  const ranked = withEpics(
    matchingOrSent.map((d) => ({
      score: d.entry.score ?? effectiveOf(d.entry),
      epic: d.entry.epic,
      sent: flights.has(d.key),
      node: row(d),
    })),
    (item) => item.score,
    epicsShown.map(({ repo, row }) => {
      const item = {
        score: priorityOf(row),
        epic: row.epic,
        sent: false,
        node: (
          <EpicCloseCard key={`${repo}#${row.issue}`} repo={repo} row={row} />
        ),
      };
      return { item, score: item.score };
    }),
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
        shown={shown.length + epicsShown.length}
        total={waiting.length + epics.length}
        urgentHidden={allUrgentHidden > 0 ? allUrgentHidden : undefined}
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
      {byEpic
        ? groupByEpic(ranked, (d) => d.epic).flatMap((g, groupIdx) => [
            <h2
              hidden={g.items.every((d) => d.sent)}
              key={`epic-heading-${groupIdx}`}
              className="text-xs font-semibold uppercase text-slate-500 mt-2"
              data-testid="epic-heading"
            >
              {g.label}
            </h2>,
            ...g.items.map((item) => item.node),
          ])
        : ranked.map((item) => item.node)}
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
