import { AddTicket } from "../components/AddTicket";
import { HoldControl } from "../components/HoldControl";
import { QueueLink } from "../components/QueueLink";
import type { BoardItem } from "../components/TicketCard";
import { keyOf } from "../focus";
import { usePendingPriorities } from "../mutations";
import { band } from "../priority";
import { useLiveSnapshot } from "../queries";
import { matchesQuery } from "../search";
import { useAgeSecs } from "../useNow";
import { BoardColumn } from "./board/BoardColumn";
import { BoardFilters } from "./board/BoardFilters";
import type { BoardSearch } from "./board/boardSearch";
import {
  boardFields,
  buildItems,
  COLUMNS,
  columnOf,
  epicNumber,
  sortItems,
  unreadableRows,
  waitsOnHuman,
} from "./board/columns";
import { useBoardSearch } from "./board/useBoardSearch";

const DAY = 86400;

export function Board(props: {
  /** The filters from the URL. Without it the Board holds them itself. */
  search?: BoardSearch;
  onSearchChange?: (next: BoardSearch) => void;
}) {
  const snapQ = useLiveSnapshot();
  const elapsed = useAgeSecs(snapQ.dataUpdatedAt);

  const {
    search,
    text: query,
    setText: setQuery,
    change,
  } = useBoardSearch(props.search, props.onSearchChange);
  const { epic, priority, needsMe, order } = search;
  const pending = usePendingPriorities();

  const snap = snapQ.data;
  const all = snap ? buildItems(snap) : [];

  if (!snap) return <p className="text-slate-500">Loading board...</p>;

  const hiddenRepo = (r: string) => snap.view?.repos?.[r]?.shown === false;
  const epics = [...new Set(all.map((i) => i.epic).filter((e) => e !== null))];

  // Pre-search visible: filters without the search predicate
  const preSearchVisible = all.filter(
    (i) =>
      !hiddenRepo(i.repo) &&
      (epic === "" || i.epic === epic) &&
      // Filters on the stored priority, not the effective one; the effective filter is #1299.
      (priority === "" || band(i.priority) === priority) &&
      (!needsMe || waitsOnHuman(i)),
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
    matchesQuery(boardFields(i), query),
  );

  const isOld = (i: BoardItem) => i.stage === "done" && (i.baseSecs ?? 0) > DAY;
  const searching = query.trim() !== "";
  const collapsed = !searching ? visible.filter(isOld).length : 0;
  const sorted = sortItems(
    visible.filter((i) => !isOld(i) || searching),
    order,
  );
  const unreadable = unreadableRows(snap).filter((r) => !hiddenRepo(r.repo));
  const isPending = (i: BoardItem) => {
    const c = pending.get(keyOf(i));
    return c !== undefined && c !== i.priority;
  };

  return (
    <div className="space-y-3">
      <BoardFilters
        query={query}
        onQueryChange={setQuery}
        epic={epic}
        onEpicChange={(v) => change({ epic: v })}
        epics={epics}
        priority={priority}
        onPriorityChange={(v) => change({ priority: v })}
        needsMe={needsMe}
        onNeedsMeChange={(v) => change({ needsMe: v })}
        order={order}
        onOrderChange={(v) => change({ order: v })}
        shown={visible.length}
        total={preSearchVisible.length}
      />
      <AddTicket repos={snap.repos} />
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
      <div
        data-scroll-restoration-id="board-columns"
        className="flex gap-3 overflow-x-auto"
      >
        {COLUMNS.map((col) => (
          <BoardColumn
            key={col}
            col={col}
            items={sorted.filter((i) => columnOf(i) === col)}
            collapsed={collapsed}
            elapsed={elapsed}
            isPending={isPending}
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
