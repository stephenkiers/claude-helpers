import { useMemo } from "react";
import { HoldControl } from "../components/HoldControl";
import { QueueLink } from "../components/QueueLink";
import type { BoardItem } from "../components/TicketCard";
import { keyOf } from "../focus";
import { usePendingPriorities } from "../mutations";
import { boardNeedsYou } from "../needsYouView";
import { useLiveSnapshot } from "../queries";
import { matchesQuery } from "../search";
import { ticketIndex, ticketKey } from "../ticketRef";
import { isNotFit, type Snapshot } from "../types";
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

export function Board(props: {
  /** The filters from the URL. Without it the Board holds them itself. */
  search?: BoardSearch;
  onSearchChange?: (next: BoardSearch) => void;
}) {
  const snapQ = useLiveSnapshot();
  const elapsed = useAgeSecs(snapQ.dataUpdatedAt);

  const { search, setText, setMinPriority, change } = useBoardSearch(
    props.search,
    props.onSearchChange,
  );
  const pending = usePendingPriorities();

  const snap = snapQ.data;
  const all = useMemo(
    () => (snap ? withEntryMarkers(boardCards(snap), snap) : []),
    [snap],
  );

  if (!snap) return <p className="text-slate-500">Loading board...</p>;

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
      <p data-testid="needs-you-count" className="text-sm font-medium">
        {boardNeedsYou(snap).length} need you
      </p>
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
