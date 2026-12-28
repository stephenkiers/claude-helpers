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
import { ticketIndex, ticketKey } from "../ticketRef";
import { type NeedsEntry, needsEntries, type Snapshot } from "../types";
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
/** Key for a needs entry: repo, issue and flow ("" for a ticket with no flow). */
const entryKey = (repo: string, issue: number, flow: string | null) =>
  `${repo}\n${issue}\n${flow ?? ""}`;

/**
 * The cards, with the server's needs entries applied: a card with an entry of its own takes that entry's
 * kind, else only its ticket row's needs_you counts. The flow status alone decides nothing, unless the
 * server sends no entry list.
 */
function itemsWithNeeds(snap: Snapshot): BoardItem[] {
  const needs = new Map<string, NeedsEntry>();
  for (const e of needsEntries(snap)) {
    needs.set(entryKey(e.repo, e.issue, e.flow), e);
  }
  const items = buildItems(snap);
  // A flowless entry gets its ticket's card even when the row does not say needs_you.
  const tickets = Object.fromEntries(
    Object.entries(snap.tickets ?? {}).map(([repo, rows]) => [
      repo,
      rows.map((t) => {
        const entry = needs.get(entryKey(repo, t.issue, null));
        return entry
          ? { ...t, needs_you: true, needs_you_kind: entry.kind }
          : t;
      }),
    ]),
  );
  for (const card of buildItems({ ...snap, flows: {}, tickets })) {
    const entry = needs.get(entryKey(card.repo, card.issue, null));
    if (!entry || items.some((i) => i.key === card.key)) continue;
    // A failed relaunch shows even beside an older flow of the same ticket.
    const hasCard = items.some(
      (i) => i.repo === card.repo && i.issue === card.issue,
    );
    if (entry.status === "launch_failed" || !hasCard) items.push(card);
  }
  const index = ticketIndex(snap);
  return items.map((item) => {
    const entry = needs.get(entryKey(item.repo, item.issue, item.flow));
    if (entry) {
      return {
        ...item,
        status:
          item.flow === null && entry.status === "launch_failed"
            ? "launch_failed"
            : item.status,
        needsYou: entry.kind,
        need: entry.status,
        reason: entry.reason,
      };
    }
    const row = index.get(ticketKey(item.repo, item.issue));
    const guessed =
      item.flow !== null &&
      snap.needs.entries !== undefined &&
      typeof row?.needs_you !== "boolean";
    return guessed ? { ...item, needsYou: null } : item;
  });
}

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
  const all = snap ? itemsWithNeeds(snap) : [];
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
          {open.need === "launch_failed" && open.flow === null ? (
            <section data-testid="launch-failed-detail" className="text-sm">
              <p className="text-red-700">
                {open.reason ?? "the launch failed"}
              </p>
              <p className="text-slate-600">
                Tower will not launch it again until it is requeued.
              </p>
            </section>
          ) : null}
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
