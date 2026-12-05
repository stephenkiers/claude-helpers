import { useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { getSnapshot } from "../api";
import { CheckLineup } from "../components/CheckLineup";
import { CommandState } from "../components/CommandState";
import { FlowDetail } from "../components/FlowDetail";
import { type BoardItem, TicketCard } from "../components/TicketCard";
import { Timeline } from "../components/Timeline";
import {
  isReadable,
  type Priority,
  type Snapshot,
  type UnreadableFlowRow,
} from "../types";
import { useCommand } from "../useCommand";

const COLUMNS = [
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
  "stopped",
] as const;
const PRIORITIES: Priority[] = ["urgent", "high", "normal", "low"];
const DAY = 86400;
/** Flow statuses that wait on the human ("Needs me only"). */
const NEEDS_ME = new Set(["waiting_human", "merge_gate", "stopped"]);

function toPriority(v: unknown): Priority {
  return PRIORITIES.find((p) => p === v) ?? "normal";
}

function buildItems(snap: Snapshot): BoardItem[] {
  const items: BoardItem[] = [];
  const running = new Set<string>();
  for (const [repo, rows] of Object.entries(snap.flows)) {
    for (const r of rows) {
      if (!isReadable(r)) continue;
      const rrepo = r.repo || repo;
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
        stage: r.status === "stopped" ? "stopped" : r.stage,
        flow: r.name,
        stale: r.stale === true,
        baseSecs: r.in_state_secs ?? 0,
      });
    }
  }
  for (const [repo, rows] of Object.entries(snap.tickets ?? {})) {
    for (const t of rows) {
      if (t.state !== "queued" || running.has(`${repo}-${t.issue}`)) continue;
      items.push({
        key: `${repo}-queued-${t.issue}`,
        repo,
        issue: t.issue,
        title: t.title,
        epic: t.epic,
        priority: toPriority(t.priority),
        created: t.added,
        status: null,
        stage: "queued",
        flow: null,
        stale: false,
        baseSecs: null,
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
  const rank = (p: Priority) => PRIORITIES.indexOf(p);
  return [...items].sort((a, b) => {
    if (order === "priority" && a.priority !== b.priority) {
      return rank(a.priority) - rank(b.priority);
    }
    return a.created < b.created ? -1 : a.created > b.created ? 1 : 0;
  });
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

  const [epic, setEpic] = useState("");
  const [priority, setPriority] = useState("");
  const [needsMe, setNeedsMe] = useState(false);
  const [order, setOrder] = useState("priority");
  const [selected, setSelected] = useState<string | null>(null);
  const [chosen, setChosen] = useState<Record<string, Priority>>({});
  const prioKey = useRef<string | null>(null);
  const forget = (key: string | null) => {
    if (key === null) return;
    setChosen((c) => {
      if (!(key in c)) return c;
      const { [key]: _, ...rest } = c;
      return rest;
    });
  };
  const setPrio = useCommand("", {
    // A command that did not change anything (failed, expired, dry run) leaves nothing to wait for.
    onSettled: (rec) => {
      if (rec.status !== "ok") forget(prioKey.current);
    },
  });
  const failedKey = setPrio.phase === "failed" ? prioKey.current : null;
  useEffect(() => forget(failedKey), [failedKey]);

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
  const visible = all.filter(
    (i) =>
      !hiddenRepo(i.repo) &&
      (epic === "" || i.epic === epic) &&
      (priority === "" || i.priority === priority) &&
      (!needsMe || (i.status !== null && NEEDS_ME.has(i.status))),
  );
  const elapsed = Math.max(
    0,
    Math.floor((Date.now() - snapQ.dataUpdatedAt) / 1000),
  );
  const isOld = (i: BoardItem) => i.stage === "done" && (i.baseSecs ?? 0) > DAY;
  const collapsed = visible.filter(isOld).length;
  const sorted = sortItems(
    visible.filter((i) => !isOld(i)),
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
          options={PRIORITIES}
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
      <CheckLineup hidden={hiddenRepo} repos={snap.repos} />
      <div className="flex gap-3 overflow-x-auto">
        {COLUMNS.map((col) => (
          <section
            key={col}
            data-testid={`column-${col}`}
            className="w-56 shrink-0 space-y-2"
          >
            <h3 className="text-xs font-semibold uppercase text-slate-500">
              {col.replace("_", " ")}
            </h3>
            {sorted
              .filter((i) => i.stage === col)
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
          <Select
            label="Priority"
            value={chosen[open.key] ?? open.priority}
            onChange={(v) => {
              const p = toPriority(v);
              setChosen((c) => ({ ...c, [open.key]: p }));
              prioKey.current = open.key;
              setPrio.send(
                {
                  kind: "set_priority",
                  payload: { issue: open.issue, priority: p },
                },
                open.repo,
              );
            }}
            options={PRIORITIES}
          />
          <CommandState phase={setPrio.phase} error={setPrio.error} />
          {open.flow ? (
            <>
              <a
                className="text-sm text-blue-700 underline"
                href={`/flow/${encodeURIComponent(open.repo)}/${encodeURIComponent(open.flow)}`}
              >
                Open as a page
              </a>
              <FlowDetail repo={open.repo} flow={open.flow} hideTitle />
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
