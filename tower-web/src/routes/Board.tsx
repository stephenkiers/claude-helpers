import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { getSnapshot } from "../api";
import { AddTicket } from "../components/AddTicket";
import { CheckLineup } from "../components/CheckLineup";
import { FlowDetail } from "../components/FlowDetail";
import { HoldControl } from "../components/HoldControl";
import { PrioritySelect } from "../components/PrioritySelect";
import { SearchBox } from "../components/SearchBox";
import { type BoardItem, isHeld, TicketCard } from "../components/TicketCard";
import { Timeline } from "../components/Timeline";
import { BANDS, band, toPriority } from "../priority";
import { matchesQuery, type SearchFields } from "../search";
import { isReadable, type Snapshot, type UnreadableFlowRow } from "../types";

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
/** Statuses that wait on the human ("Needs me only"); ready_to_close is an epic's ticket state. */
const NEEDS_ME = new Set([
  "waiting_human",
  "merge_gate",
  "stopped",
  "ready_to_close",
  "split",
]);

/** A held ticket is not waiting on the human: it waits on the hold, so it is not pinned or counted. */
const waitsOnHuman = (i: BoardItem) =>
  i.status !== null && NEEDS_ME.has(i.status) && !isHeld(i);

/** The pinned column: every ticket waiting on the human (question, merge gate or stop). */
const columnOf = (i: BoardItem) => (waitsOnHuman(i) ? "needs_action" : i.stage);

/** The epic issue an epic label names ("#100 Walls"), or null when it names none. */
function epicNumber(label: string): number | null {
  const m = /^#(\d+)\b/.exec(label);
  return m ? Number(m[1]) : null;
}

function buildItems(snap: Snapshot): BoardItem[] {
  const items: BoardItem[] = [];
  const running = new Set<string>();
  // Split parents with a split card: their ticket rows are skipped, so each open parent has one
  // card and a closed one has none.
  const splitParents = new Set<string>();
  // Links come from the ticket rows; a flow card borrows its ticket's.
  const links = (repo: string, issue: number) => {
    const rows = snap.tickets?.[repo] ?? [];
    const own = rows.find((t) => t.issue === issue && t.state !== "removed");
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
        items.push({
          key: `${rrepo}/${r.name}`,
          repo: rrepo,
          issue: r.issue,
          title: r.title,
          epic: r.epic ?? null,
          priority: toPriority(r.priority),
          created: typeof r.created === "string" ? r.created : "",
          status: split.can_start
            ? "split"
            : parentRow?.state === "ready_to_close"
              ? "ready_to_close"
              : null,
          isEpic: split.started,
          stage: "queued",
          flow: r.name,
          stale: false,
          baseSecs: null,
          split,
          held: r.held_by ?? [],
          ...links(rrepo, r.issue),
        });
        continue;
      }
      running.add(`${rrepo}-${r.issue}`);
      items.push({
        // One issue can have several flow dirs (a redo, a relaunch): key on the flow name.
        key: `${rrepo}/${r.name}`,
        repo: rrepo,
        issue: r.issue,
        title: r.title,
        epic: r.epic ?? null,
        priority: toPriority(r.priority),
        created: typeof r.created === "string" ? r.created : "",
        status: r.status,
        stage: r.stage,
        flow: r.name,
        stale: r.stale === true,
        baseSecs: r.in_state_secs ?? 0,
        held: r.held_by ?? [],
        shutdownSkip: r.shutdown_skip,
        stopCls: r.stop_cls,
        ...links(rrepo, r.issue),
      });
    }
  }
  for (const [repo, rows] of Object.entries(snap.tickets ?? {})) {
    for (const t of rows) {
      // A split parent's card (above) stands for its ticket row.
      if (splitParents.has(`${repo}-${t.issue}`)) continue;
      const ready = t.kind === "epic" && t.state === "ready_to_close";
      if (!ready && (t.state !== "queued" || running.has(`${repo}-${t.issue}`)))
        continue;
      items.push({
        key: `${repo}-queued-${t.issue}`,
        repo,
        issue: t.issue,
        title: t.title,
        epic: t.epic,
        priority: toPriority(t.priority),
        created: t.added,
        status: ready ? "ready_to_close" : null,
        isEpic: t.kind === "epic",
        stage: "queued",
        flow: null,
        stale: false,
        baseSecs: null,
        requires: t.requires ?? [],
        requiredBy: t.required_by ?? [],
        held: t.held_by ?? [],
        shutdownSkip: t.shutdown_skip,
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
  const snapQ = useQuery({
    queryKey: ["snapshot"],
    queryFn: getSnapshot,
    refetchInterval: 5000,
  });
  const [, setTick] = useState(0);
  useEffect(() => {
    const t = setInterval(() => setTick((n) => n + 1), 1000);
    return () => clearInterval(t);
  }, []);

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
      if (!found.has(key)) found.set(key, { repo: i.repo, epic: n, label: i.epic });
    }
    return [...found.values()];
  })();

  // Apply search to the pre-search visible list
  const visible = preSearchVisible.filter((i) =>
    matchesQuery(boardFields(i), query),
  );

  const elapsed = Math.max(
    0,
    Math.floor((Date.now() - snapQ.dataUpdatedAt) / 1000),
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
              {open.repo} #{open.issue}: {open.title}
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
                href={`/flow/${encodeURIComponent(open.repo)}/${encodeURIComponent(open.flow)}`}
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
