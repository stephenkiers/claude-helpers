import { useEffect, useRef, useState } from "react";
import { AddTicket } from "../components/AddTicket";
import { CheckLineup } from "../components/CheckLineup";
import { FlowDetail } from "../components/FlowDetail";
import { HoldControl } from "../components/HoldControl";
import { PrioritySelect } from "../components/PrioritySelect";
import { SearchBox } from "../components/SearchBox";
import { type BoardItem, TicketCard } from "../components/TicketCard";
import { TicketTitle } from "../components/TicketTitle";
import { Timeline } from "../components/Timeline";
import { flowUrl } from "../links";
import { stepsOfFlow, waitsOnHuman as waitsOnHumanRule } from "../needsRule";
import { BANDS, band, toPriority } from "../priority";
import { useLiveSnapshot } from "../queries";
import { matchesQuery, type SearchFields } from "../search";
import { ticketIndex, ticketKey } from "../ticketRef";
import { needsYouKind } from "../ticketStatus";
import {
  isNotFit,
  isPlacedHold,
  isReadable,
  type ReadableFlowRow,
  type Snapshot,
  type TicketRow,
  type UnreadableFlowRow,
} from "../types";
import { useAgeSecs } from "../useNow";

const COLUMNS = [
  "needs_action",
  "queued",
  "worktree",
  "plan",
  "spec_tests",
  "implement",
  "review",
  "fix",
  "ship",
  "merge_gate",
  "merge",
  "done",
] as const;
const COLUMN_LABEL: Record<string, string> = { needs_action: "Needs action" };
const DAY = 86400;
/** Whether the ticket waits on the human ("Needs me only"): the one rule in needsRule.ts. */
const waitsOnHuman = (i: BoardItem) =>
  waitsOnHumanRule({
    needsYou: i.needsYou,
    steps: i.steps,
    held: (i.held?.length ?? 0) > 0,
  });

/** The pinned column: every ticket waiting on the human (question, merge gate, steps or stop). */
const columnOf = (i: BoardItem) => (waitsOnHuman(i) ? "needs_action" : i.stage);

/** The epic issue an epic label names ("#100 Walls"), or null when it names none. */
function epicNumber(label: string): number | null {
  const m = /^#(\d+)\b/.exec(label);
  return m ? Number(m[1]) : null;
}

/**
 * For each issue whose row says needs_you, the one flow card that owns the waiting item, as a card key
 * (`repo/flow`). The server's needs_you is per issue, so only this card takes the kind.
 */
function needsOwners(
  snap: Snapshot,
  index: ReadonlyMap<string, TicketRow>,
): Map<string, string> {
  const groups = new Map<
    string,
    { repo: string; issue: number; flows: ReadableFlowRow[] }
  >();
  for (const [repo, rows] of Object.entries(snap.flows)) {
    for (const r of rows) {
      if (!isReadable(r)) continue;
      if (r.split_into && r.split_into.length > 0) continue;
      if (r.status === "done") continue;
      const rrepo = r.repo || repo;
      const k = ticketKey(rrepo, r.issue);
      const g = groups.get(k) ?? { repo: rrepo, issue: r.issue, flows: [] };
      g.flows.push(r);
      groups.set(k, g);
    }
  }
  const newest = (a: ReadableFlowRow, b: ReadableFlowRow) => {
    const ca = typeof a.created === "string" ? a.created : "";
    const cb = typeof b.created === "string" ? b.created : "";
    if (ca !== cb) return ca < cb ? 1 : -1;
    return a.name < b.name ? 1 : a.name > b.name ? -1 : 0;
  };
  const owners = new Map<string, string>();
  for (const [k, g] of groups) {
    const row = index.get(k);
    if (row?.needs_you !== true) continue;
    const sorted = [...g.flows].sort(newest);
    const named = (snap.needs?.entries ?? []).find(
      (e) =>
        e.repo === g.repo &&
        e.issue === g.issue &&
        g.flows.some((f) => f.name === e.flow),
    );
    const owner =
      sorted.find((f) => f.name === named?.flow) ??
      sorted.find(
        (f) => needsYouKind(undefined, f) === (row.needs_you_kind ?? null),
      ) ??
      sorted[0];
    if (!owner) continue;
    owners.set(k, `${g.repo}/${owner.name}`);
  }
  return owners;
}

function buildItems(snap: Snapshot): BoardItem[] {
  const items: BoardItem[] = [];
  const running = new Set<string>();
  // Split parents with a split card: their ticket rows are skipped, so each open parent has one
  // card and a closed one has none.
  const splitParents = new Set<string>();
  // Links come from the ticket rows; a flow card borrows its ticket's.
  const index = ticketIndex(snap);
  const owners = needsOwners(snap, index);
  const links = (repo: string, issue: number) => {
    const rows = snap.tickets?.[repo] ?? [];
    const own = index.get(ticketKey(repo, issue));
    return {
      requires: own?.requires ?? [],
      requiredBy:
        own?.required_by ??
        rows
          .filter(
            (t) =>
              t.state !== "removed" &&
              t.requires?.some((r) => r.issue === issue),
          )
          .map((t) => t.issue),
    };
  };
  // The live ticket row for an issue (the index skips removed rows).
  const liveRow = (repo: string, issue: number) =>
    index.get(ticketKey(repo, issue));
  for (const [repo, rows] of Object.entries(snap.flows)) {
    for (const r of rows) {
      if (!isReadable(r)) continue;
      const rrepo = r.repo || repo;
      // A split flow is finished: its parts carry the work. Its card is the split card, and a
      // split flow with no split card hides nothing by itself. A closed parent has no card at all,
      // so its ticket row is skipped too.
      if (r.split_into && r.split_into.length > 0) {
        const split = r.split;
        if (!split) continue;
        splitParents.add(`${rrepo}-${r.issue}`);
        if (split.closed) continue;
        const parentRow = (snap.tickets?.[rrepo] ?? []).find(
          (t) => t.issue === r.issue && t.state !== "removed",
        );
        const ready = parentRow?.state === "ready_to_close";
        // A hold on the parent is either scope: the flow row carries an epic hold only once the parent is an
        // epic, and the parent's ticket row carries a ticket hold placed before Start. Merged, without duplicates.
        const flowHeld = r.held_by ?? [];
        const held = [
          ...flowHeld,
          ...(parentRow?.held_by ?? []).filter(
            (h) => !flowHeld.some((x) => x.scope === h.scope && x.target === h.target),
          ),
        ];
        // Start and Close are the human's move, unless a placed hold covers the parent. "information"
        // pins the card without a question or stop badge.
        const yourMove = (split.can_start || ready) && !held.some(isPlacedHold);
        items.push({
          key: `${rrepo}/${r.name}`,
          repo: rrepo,
          issue: r.issue,
          title: r.title,
          epic: r.epic ?? null,
          priority: toPriority(r.priority),
          priorityReason: liveRow(rrepo, r.issue)?.priority_reason,
          created: typeof r.created === "string" ? r.created : "",
          // Close wins over Start: a ready parent shows Close even when a part is still missing from its requires.
          status: ready ? "ready_to_close" : split.can_start ? "split" : null,
          needsYou: yourMove ? "information" : null,
          isEpic: split.started,
          stage: "queued",
          flow: r.name,
          stale: false,
          baseSecs: null,
          split,
          held,
          ...links(rrepo, r.issue),
        });
        continue;
      }
      running.add(`${rrepo}-${r.issue}`);
      const stopCls = r.stop_cls;
      items.push({
        // One issue can have several flow dirs (a redo, a relaunch): key on the flow name.
        key: `${rrepo}/${r.name}`,
        repo: rrepo,
        issue: r.issue,
        title: r.title,
        epic: r.epic ?? null,
        priority: toPriority(r.priority),
        priorityReason: liveRow(rrepo, r.issue)?.priority_reason,
        created: typeof r.created === "string" ? r.created : "",
        status: r.status,
        stage: r.stage,
        flow: r.name,
        stale: r.stale === true,
        baseSecs: r.in_state_secs ?? 0,
        held: r.held_by ?? [],
        shutdownSkip: r.shutdown_skip,
        stopCls,
        suitability: r.suitability ?? null,
        steps: stepsOfFlow(snap, rrepo, r.issue, r.name),
        // Only the owner card of an issue the row flags takes the row's kind; its sibling flows do not.
        needsYou:
          owners.has(ticketKey(rrepo, r.issue)) &&
          owners.get(ticketKey(rrepo, r.issue)) !== `${rrepo}/${r.name}`
            ? null
            : needsYouKind(liveRow(rrepo, r.issue), {
                status: r.status,
                held_by: r.held_by,
                shutdown_skip: r.shutdown_skip,
                stop_cls: stopCls,
              }),
        ...links(rrepo, r.issue),
      });
    }
  }
  for (const [repo, rows] of Object.entries(snap.tickets ?? {})) {
    for (const t of rows) {
      // A split parent's card (above) stands for its ticket row.
      if (splitParents.has(`${repo}-${t.issue}`)) continue;
      const ready = t.kind === "epic" && t.state === "ready_to_close";
      const notRunning = !running.has(`${repo}-${t.issue}`);
      const queued = t.state === "queued" && notRunning;
      // A ticket the server says needs a human, with no flow in `running` (a launch failure), also gets a card.
      const needsCard = t.needs_you === true && notRunning;
      if (!ready && !queued && !needsCard) continue;
      items.push({
        key: `${repo}-queued-${t.issue}`,
        repo,
        issue: t.issue,
        title: t.title,
        epic: t.epic,
        priority: toPriority(t.priority),
        priorityReason: t.priority_reason,
        created: t.added,
        status: ready
          ? "ready_to_close"
          : queued
            ? null
            : (t.registry_state ?? null),
        isEpic: t.kind === "epic",
        stage: "queued",
        flow: null,
        stale: false,
        baseSecs: null,
        requires: t.requires ?? [],
        requiredBy: t.required_by ?? [],
        held: t.held_by ?? [],
        shutdownSkip: t.shutdown_skip,
        needsYou: needsYouKind(t),
      });
    }
  }
  return items;
}

function unreadableRows(snap: Snapshot): UnreadableFlowRow[] {
  const out: UnreadableFlowRow[] = [];
  for (const [repo, rows] of Object.entries(snap.flows)) {
    for (const r of rows) {
      if (!isReadable(r)) out.push({ ...r, repo: r.repo || repo });
    }
  }
  return out;
}

function sortItems(items: BoardItem[], order: string): BoardItem[] {
  return [...items].sort((a, b) => {
    // Higher priority first.
    if (order === "priority" && a.priority !== b.priority) {
      return b.priority - a.priority;
    }
    return a.created < b.created ? -1 : a.created > b.created ? 1 : 0;
  });
}

function boardFields(i: BoardItem): SearchFields {
  return {
    issue: i.issue,
    title: i.title,
    stage: i.stage,
    repo: i.repo,
    status: i.status,
    epic: i.epic,
    requires: i.requires?.map((r) => r.issue),
    required_by: i.requiredBy,
    not_fit: isNotFit(i),
  };
}

function Select({
  label,
  value,
  onChange,
  options,
  all,
}: {
  label: string;
  value: string;
  onChange: (v: string) => void;
  options: string[];
  all?: string;
}) {
  return (
    <label className="flex items-center gap-1 text-sm">
      {label}
      <select
        className="rounded border border-slate-300 px-1"
        value={value}
        onChange={(e) => onChange(e.target.value)}
      >
        {all !== undefined ? <option value="">{all}</option> : null}
        {options.map((o) => (
          <option key={o} value={o}>
            {o}
          </option>
        ))}
      </select>
    </label>
  );
}

export function Board() {
  const snapQ = useLiveSnapshot();
  const elapsed = useAgeSecs(snapQ.dataUpdatedAt);

  const [query, setQuery] = useState("");
  const [epic, setEpic] = useState("");
  // A band label from BANDS, or "" for all.
  const [priority, setPriority] = useState("");
  const [needsMe, setNeedsMe] = useState(false);
  const [order, setOrder] = useState("priority");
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
      <div data-testid="filters" className="flex flex-wrap items-center gap-3">
        <SearchBox
          query={query}
          onChange={setQuery}
          shown={visible.length}
          total={preSearchVisible.length}
        />
        <Select
          label="Epic"
          value={epic}
          onChange={setEpic}
          options={epics}
          all="All"
        />
        <Select
          label="Priority"
          value={priority}
          onChange={setPriority}
          options={[...BANDS]}
          all="All"
        />
        <label className="flex items-center gap-1 text-sm">
          <input
            type="checkbox"
            checked={needsMe}
            onChange={(e) => setNeedsMe(e.target.checked)}
          />
          Needs me only
        </label>
        <Select
          label="Order"
          value={order}
          onChange={setOrder}
          options={["priority", "arrival"]}
        />
      </div>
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
          <section
            key={col}
            data-testid={`column-${col}`}
            className={`w-56 shrink-0 space-y-2 ${col === "needs_action" ? "rounded border border-blue-300 bg-blue-50 p-2" : ""}`}
          >
            <h3
              className={`text-xs font-semibold uppercase ${col === "needs_action" ? "text-blue-800" : "text-slate-500"}`}
            >
              {COLUMN_LABEL[col] ?? col.replace("_", " ")}
            </h3>
            {sorted
              .filter((i) => columnOf(i) === col)
              .map((i) => (
                <TicketCard
                  key={i.key}
                  item={i}
                  liveSecs={i.baseSecs === null ? null : i.baseSecs + elapsed}
                  pending={isPending(i)}
                  onOpen={() => setSelected(i.key)}
                />
              ))}
            {col === "done" && collapsed > 0 ? (
              <p
                data-testid="done-collapsed"
                className="text-xs text-slate-500"
              >
                {collapsed} older done
              </p>
            ) : null}
          </section>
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
              <a
                className="text-sm text-blue-700 underline"
                href={flowUrl(open.repo, open.flow)}
              >
                Open as a page
              </a>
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
