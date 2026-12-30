import { useMemo } from "react";
import { HoldControl } from "../components/HoldControl";
import { QueueLink } from "../components/QueueLink";
import type { BoardItem } from "../components/TicketCard";
import { keyOf } from "../focus";
import { usePendingPriorities } from "../mutations";
import { boardNeedsYou } from "../needsYouView";
import { effectivePriority, toPriority } from "../priority";
import { useLiveSnapshot } from "../queries";
import { matchesQuery } from "../search";
import { ticketIndex, ticketKey } from "../ticketRef";
import type { Marker } from "../ticketStatus";
import { isNotFit, isReadable, needsEntries, type Snapshot } from "../types";
import { useAgeSecs } from "../useNow";
import { BoardColumn } from "./board/BoardColumn";
import { BoardFilters } from "./board/BoardFilters";
import {
  activeFilters,
  type BoardSearch,
  impossibleFilters,
} from "./board/boardSearch";
import {
  boardCards,
  boardFields,
  COLUMNS,
  epicNumber,
  reposWithoutReadModel,
  sortItems,
  unreadableRows,
} from "./board/columns";
import { NeedsYouLine } from "./board/NeedsYouLine";
import { useBoardSearch } from "./board/useBoardSearch";

const DAY = 86400;

/**
 * With the server's needs entries, a card whose ticket row says nothing about needs_you takes its marker from
 * the entry for the flow it shows. The flow status alone decides nothing.
 */
function withEntryMarkers(cards: BoardItem[], snap: Snapshot): BoardItem[] {
  const { entries } = snap.needs;
  if (entries === undefined) return cards;
  const index = ticketIndex(snap);
  return cards.map((card): BoardItem => {
    const row = index.get(ticketKey(card.repo, card.issue));
    if (typeof row?.needs_you === "boolean") return card;
    const { marker } = card;
    // Blocked, Close epic and "not for flow3" are not read from the flow status.
    if (marker.tag === "blocked" || isNotFit(card)) return card;
    if (marker.tag === "needs" && marker.closeEpic) return card;
    const entry = entries.find(
      (e) =>
        e.repo === card.repo && e.issue === card.issue && e.flow === card.flow,
    );
    if (entry) return { ...card, marker: { tag: "needs", kind: entry.kind } };
    return card.flow === null ? card : { ...card, marker: { tag: "none" } };
  });
}

/**
 * The split parents' cards, by ticket key: a finished split parent shows its parts in place of its usual
 * card. A closed parent maps to null, so it has no card at all. A split flow with no split card changes
 * nothing.
 */
function splitCards(snap: Snapshot): Map<string, BoardItem | null> {
  const index = ticketIndex(snap);
  const listed = new Set(
    boardNeedsYou(snap).map((t) => ticketKey(t.repo, t.issue)),
  );
  const out = new Map<string, BoardItem | null>();
  for (const [repo, rows] of Object.entries(snap.flows)) {
    for (const r of rows) {
      if (!isReadable(r) || !r.split_into?.length || !r.split) continue;
      const rrepo = r.repo || repo;
      if (snap.view?.repos?.[rrepo]?.shown === false) continue;
      const key = ticketKey(rrepo, r.issue);
      const split = r.split;
      if (split.closed) {
        out.set(key, null);
        continue;
      }
      const row = index.get(key);
      const ready = row?.kind === "epic" && row.state === "ready_to_close";
      // A hold on the parent is either scope: the flow row carries an epic hold only once the parent is an
      // epic, and the parent's ticket row carries a ticket hold placed before Start. Merged, without duplicates.
      const flowHeld = r.held_by ?? [];
      const held = [
        ...flowHeld,
        ...(row?.held_by ?? []).filter(
          (h) =>
            !flowHeld.some((x) => x.scope === h.scope && x.target === h.target),
        ),
      ];
      // The server's list decides which split cards need you. One that only waits for Start has its button
      // but no marker.
      const needsYou = listed.has(key);
      let marker: Marker = { tag: "none" };
      if (row?.blocked === true) {
        marker = {
          tag: "blocked",
          blockers: row.requires.filter((q) => !q.met),
        };
      } else if (ready && needsYou) {
        marker = { tag: "needs", kind: "merge", closeEpic: true };
      } else if (needsYou) {
        marker = {
          tag: "needs",
          kind:
            row?.needs_you_kind ??
            needsEntries(snap).find(
              (e) => e.repo === rrepo && e.issue === r.issue,
            )?.kind ??
            "information",
        };
      }
      const own = toPriority(r.priority ?? row?.priority);
      out.set(key, {
        key,
        repo: rrepo,
        issue: r.issue,
        title: r.title,
        epic: r.epic ?? row?.epic ?? null,
        ownPriority: own,
        priority: effectivePriority(row, own),
        priorityReason: row?.priority_reason,
        created:
          (typeof r.created === "string" ? r.created : "") || row?.added || "",
        column: ready ? "merge_gate" : "not_started",
        // Close wins over Start: a ready parent shows Close even when a part is still missing from its requires.
        status: ready ? "ready_to_close" : split.can_start ? "split" : null,
        flow: r.name,
        stale: false,
        baseSecs: null,
        isEpic: split.started || ready,
        requires: row?.requires ?? [],
        requiredBy: row?.required_by ?? [],
        held,
        suitability: null,
        steps: null,
        marker,
        launchFailed: false,
        needsYou,
        blocked: row?.blocked === true,
        blocking: row?.blocking === true,
        blocks: row?.blocks ?? [],
        split,
      });
    }
  }
  return out;
}

/**
 * The Board's cards, with each split parent's card standing for its ticket's usual one. A split card builds
 * its own marker, so `withEntryMarkers` does not run on it.
 */
function allCards(snap: Snapshot): BoardItem[] {
  const splits = splitCards(snap);
  return [
    ...withEntryMarkers(boardCards(snap), snap).filter(
      (i) => !splits.has(i.key),
    ),
    ...[...splits.values()].filter((i): i is BoardItem => i !== null),
  ];
}

export function Board(props: {
  /** The filters from the URL. Without it the Board holds them itself. */
  search?: BoardSearch;
  onSearchChange?: (next: BoardSearch) => void;
  /** A new value drops what was typed and not yet written to the URL. */
  resetKey?: string;
}) {
  const snapQ = useLiveSnapshot();
  const elapsed = useAgeSecs(snapQ.dataUpdatedAt);

  const { search, setText, setMinPriority, change } = useBoardSearch(
    props.search,
    props.onSearchChange,
    props.resetKey,
  );
  const pending = usePendingPriorities();

  const snap = snapQ.data;
  const all = useMemo(() => (snap ? allCards(snap) : []), [snap]);

  if (!snap) return <p className="text-slate-500">Loading board...</p>;

  // The count: the cards "Needs me only" shows with no other filter, plus the listed tickets with no card.
  const carded = new Set(all.map((i) => i.key));
  const cardless = boardNeedsYou(snap).filter(
    (t) => !carded.has(ticketKey(t.repo, t.issue)),
  );
  const needsCount = all.filter((i) => i.needsYou).length + cardless.length;

  const hiddenRepo = (r: string) => snap.view?.repos?.[r]?.shown === false;
  const epics = [...new Set(all.map((i) => i.epic).filter((e) => e !== null))];

  // Pre-search visible: filters without the search predicate
  const preSearchVisible = all.filter(
    (i) =>
      (search.epic === "" || i.epic === search.epic) &&
      i.priority >= search.minPriority &&
      (!search.needsMe || i.needsYou) &&
      (!search.blocking || i.blocking) &&
      (!search.blocked || i.blocked),
  );

  // One group per epic named on the board: its label and the epic's own issue number.
  const epicGroups = (() => {
    const found = new Map<
      string,
      { repo: string; epic: number; label: string }
    >();
    for (const i of preSearchVisible) {
      if (i.epic === null) continue;
      const n = epicNumber(i.epic);
      if (n === null) continue;
      const key = `${i.repo}#${n}`;
      if (!found.has(key))
        found.set(key, { repo: i.repo, epic: n, label: i.epic });
    }
    return [...found.values()];
  })();

  // Apply search to the pre-search visible list
  const visible = preSearchVisible.filter((i) =>
    matchesQuery(boardFields(i), search.q),
  );

  // A done card with no run has no finish time, so it never counts as old.
  const isOld = (i: BoardItem) =>
    i.column === "done" && (i.baseSecs ?? 0) > DAY && !i.needsYou;
  const searching = search.q.trim() !== "";
  const collapsed = !searching ? visible.filter(isOld).length : 0;
  const sorted = sortItems(visible.filter((i) => !isOld(i) || searching));
  const unreadable = unreadableRows(snap).filter((r) => !hiddenRepo(r.repo));
  const isPending = (i: BoardItem) => {
    const c = pending.get(keyOf(i));
    return c !== undefined && c !== i.ownPriority;
  };
  const active = activeFilters(search);
  const noReadModel = reposWithoutReadModel(snap);

  return (
    <div className="space-y-3">
      <BoardFilters
        search={search}
        onTextChange={setText}
        onMinPrioritySlide={setMinPriority}
        onChange={change}
        epics={epics}
        shown={visible.length}
        total={preSearchVisible.length}
      />
      <p className="text-sm text-slate-500">
        To add a ticket, ask Claude to add it to Tower.
      </p>
      <QueueLink hidden={hiddenRepo} repos={snap.repos} />
      {epicGroups.length > 0 ? (
        <section
          data-testid="epic-groups"
          className="flex flex-wrap gap-3 text-sm"
        >
          {epicGroups.map((g) => (
            <div
              key={`${g.repo}#${g.epic}`}
              data-testid={`epic-group-${g.repo}-${g.epic}`}
              className="flex flex-wrap items-center gap-2 rounded border border-slate-300 px-2 py-1"
            >
              <span className="font-medium">{g.label}</span>
              <HoldControl
                repo={g.repo}
                scope="epic"
                target={g.epic}
                held={snap.holds?.[g.repo]?.find(
                  (h) => h.scope === "epic" && h.target === g.epic,
                )}
              />
            </div>
          ))}
        </section>
      ) : null}
      <NeedsYouLine count={needsCount} cardless={cardless} />
      {noReadModel.map((repo) => (
        <p
          key={repo}
          data-testid="read-model-missing"
          className="text-sm text-slate-600"
        >
          Tower could not work out which of {repo}'s tickets need you.
        </p>
      ))}
      {active.length > 0 && visible.length === 0 ? (
        <div data-testid="board-empty" className="text-sm text-slate-600">
          <p>No tickets match: {active.join(", ")}.</p>
          {impossibleFilters(search).map((why) => (
            <p key={why}>{why}</p>
          ))}
        </div>
      ) : null}
      <div
        data-scroll-restoration-id="board-columns"
        className="flex gap-3 overflow-x-auto"
      >
        {COLUMNS.map((col) => (
          <BoardColumn
            key={col}
            col={col}
            items={sorted.filter((i) => i.column === col)}
            collapsed={collapsed}
            elapsed={elapsed}
            isPending={isPending}
            filtering={active.length > 0}
          />
        ))}
      </div>
      {unreadable.length > 0 ? (
        <section data-testid="unreadable-flows" className="text-sm">
          <h3 className="text-xs font-semibold uppercase text-slate-500">
            unreadable flows
          </h3>
          <ul>
            {unreadable.map((r) => (
              <li key={`${r.repo}/${r.name}`} className="text-red-700">
                {r.repo} {r.name}: {r.error}
              </li>
            ))}
          </ul>
        </section>
      ) : null}
    </div>
  );
}
