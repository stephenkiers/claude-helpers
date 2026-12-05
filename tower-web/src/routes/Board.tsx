import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { useEffect, useState } from "react";
import { getSnapshot, postCommand } from "../api";
import { type BoardItem, TicketCard } from "../components/TicketCard";
import { Timeline } from "../components/Timeline";
import type { Priority, Snapshot } from "../types";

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
  "done",
  "stopped",
] as const;
const PRIORITIES: Priority[] = ["urgent", "high", "normal", "low"];
const DAY = 86400;

function toPriority(v: unknown): Priority {
  return PRIORITIES.find((p) => p === v) ?? "normal";
}

function buildItems(snap: Snapshot): BoardItem[] {
  const items: BoardItem[] = [];
  const running = new Set<string>();
  for (const [repo, rows] of Object.entries(snap.flows)) {
    for (const r of rows) {
      running.add(`${r.repo ?? repo}-${r.issue}`);
      items.push({
        key: `${r.repo ?? repo}-${r.issue}`,
        repo: r.repo ?? repo,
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
        key: `${repo}-${t.issue}`,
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
  const qc = useQueryClient();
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

  const [repo, setRepo] = useState("");
  const [epic, setEpic] = useState("");
  const [priority, setPriority] = useState("");
  const [needsMe, setNeedsMe] = useState(false);
  const [order, setOrder] = useState("priority");
  const [selected, setSelected] = useState<string | null>(null);
  const [chosen, setChosen] = useState<Record<string, Priority>>({});

  const setPrio = useMutation({
    mutationFn: (v: { repo: string; issue: number; priority: Priority }) =>
      postCommand(v.repo, "set_priority", {
        issue: v.issue,
        priority: v.priority,
      }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["snapshot"] }),
  });

  const snap = snapQ.data;
  if (!snap) return <p className="text-slate-500">Loading board...</p>;

  const all = buildItems(snap);
  const epics = [...new Set(all.map((i) => i.epic).filter((e) => e !== null))];
  const visible = all.filter(
    (i) =>
      (repo === "" || i.repo === repo) &&
      (epic === "" || i.epic === epic) &&
      (priority === "" || i.priority === priority) &&
      (!needsMe || i.status === "waiting_human" || i.status === "stopped"),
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
  const isPending = (i: BoardItem) => {
    const c = chosen[i.key];
    return c !== undefined && c !== i.priority;
  };

  return (
    <div className="space-y-3">
      <div data-testid="filters" className="flex flex-wrap items-center gap-3">
        <Select
          label="Repo"
          value={repo}
          onChange={setRepo}
          options={snap.repos}
          all="All"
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
      {open ? (
        <aside
          data-testid="ticket-detail"
          className="space-y-2 rounded border border-slate-300 bg-white p-3"
        >
          <div className="flex items-center justify-between">
            <h3 className="font-semibold">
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
              setPrio.mutate({
                repo: open.repo,
                issue: open.issue,
                priority: p,
              });
            }}
            options={PRIORITIES}
          />
          {open.flow ? <Timeline repo={open.repo} flow={open.flow} /> : null}
        </aside>
      ) : null}
    </div>
  );
}
