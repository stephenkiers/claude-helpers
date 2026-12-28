import { useEffect, useRef, useState } from "react";
import { AddTicket } from "../components/AddTicket";
import { AppLink } from "../components/AppLink";
import { CheckLineup } from "../components/CheckLineup";
import { FlowDetail } from "../components/FlowDetail";
import { HoldControl } from "../components/HoldControl";
import { PrioritySelect } from "../components/PrioritySelect";
import type { BoardItem } from "../components/TicketCard";
import { TicketTitle } from "../components/TicketTitle";
import { Timeline } from "../components/Timeline";
import { flowUrl } from "../links";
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
  const [selected, setSelected] = useState<string | null>(null);
  const [chosen, setChosen] = useState<Record<string, number>>({});
  const forget = (key: string | null) => {
    if (key === null) return;
    setChosen((c) => {
      if (!(key in c)) return c;
      const { [key]: _, ...rest } = c;
      return rest;
    });
  };

  const snap = snapQ.data;
  const all = snap ? buildItems(snap) : [];
  // Once the snapshot agrees with a chosen priority, the choice is done: drop it so it never goes stale.
  const agreed = all
    .filter((i) => chosen[i.key] !== undefined && chosen[i.key] === i.priority)
    .map((i) => i.key)
    .join("\n");
  useEffect(() => {
    if (agreed) for (const k of agreed.split("\n")) forget(k);
  }, [agreed]);

  const detailHeading = useRef<HTMLHeadingElement>(null);
  useEffect(() => {
    if (selected === null) return;
    const h = detailHeading.current;
    h?.scrollIntoView?.({ block: "nearest", behavior: "smooth" });
    h?.focus();
  }, [selected]);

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
  const open = all.find((i) => i.key === selected) ?? null;
  const unreadable = unreadableRows(snap).filter((r) => !hiddenRepo(r.repo));
  const isPending = (i: BoardItem) => {
    const c = chosen[i.key];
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
      <CheckLineup hidden={hiddenRepo} repos={snap.repos} />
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
      <div className="flex gap-3 overflow-x-auto">
        {COLUMNS.map((col) => (
          <BoardColumn
            key={col}
            col={col}
            items={sorted.filter((i) => columnOf(i) === col)}
            collapsed={collapsed}
            elapsed={elapsed}
            isPending={isPending}
            onOpen={setSelected}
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
      {open ? (
        <aside
          data-testid="ticket-detail"
          className="fixed inset-y-0 right-0 z-10 w-full max-w-lg space-y-2 overflow-y-auto border-l border-slate-300 bg-white p-3 shadow-xl"
        >
          <div className="flex items-center justify-between">
            <h3 ref={detailHeading} tabIndex={-1} className="font-semibold">
              <TicketTitle
                variant="drawer"
                repo={open.repo}
                issue={open.issue}
                title={open.title}
              />
            </h3>
            <button
              type="button"
              className="text-sm text-slate-500"
              onClick={() => setSelected(null)}
            >
              Close
            </button>
          </div>
          <PrioritySelect
            repo={open.repo}
            issue={open.issue}
            value={chosen[open.key] ?? open.priority}
            onChosen={(p) => {
              setChosen((c) => ({ ...c, [open.key]: p }));
            }}
            // The failed command may be for a ticket opened earlier: forget that ticket's choice.
            onFailed={(repo, issue) => {
              for (const i of all) {
                if (i.repo === repo && i.issue === issue) forget(i.key);
              }
            }}
          />
          {open.flow ? (
            <>
              <AppLink
                className="text-sm text-blue-700 underline"
                href={flowUrl(open.repo, open.flow)}
              >
                Open as a page
              </AppLink>
              <FlowDetail
                key={`${open.repo}/${open.flow}`}
                repo={open.repo}
                flow={open.flow}
                hideTitle
                issueUrlBase={
                  snap.repo_meta?.[open.repo]?.issue_url_base ?? null
                }
              />
              <details>
                <summary className="cursor-pointer text-xs font-semibold uppercase text-slate-500">
                  State changes
                </summary>
                <Timeline repo={open.repo} flow={open.flow} />
              </details>
            </>
          ) : null}
        </aside>
      ) : null}
    </div>
  );
}
