import { useEffect, useRef, useState } from "react";
import { OrchestratorNotice } from "../components/OrchestratorNotice";
import { SearchBox } from "../components/SearchBox";
import { TicketRow } from "../components/TicketRow";
import { groupByEpic } from "../epicGroups";
import { matchesQuery, type SearchFields } from "../search";
import type { NeedsEntry, Snapshot } from "../types";

function visible(snapshot: Snapshot, e: NeedsEntry): boolean {
  const hidden = snapshot.view.repos[e.repo]?.shown === false;
  // A stop is never hidden (scripts/tower/needs.py): a quietly failed ticket must reach the human.
  return !hidden || e.priority === "urgent" || e.kind === "stop";
}

function keyOf(e: NeedsEntry): string {
  return `${e.repo}#${e.issue}`;
}

function worktreeOf(snapshot: Snapshot, e: NeedsEntry): string | null {
  const rows = snapshot.flows[e.repo] ?? [];
  return rows.find((r) => r.name === e.flow)?.worktree ?? null;
}

// The flow statuses the Board search uses, so `status:` means the same on both pages.
const STATUS_OF: Record<NeedsEntry["kind"], string> = {
  question: "waiting_human",
  merge_gate: "merge_gate",
  stop: "stopped",
};

function needsFields(e: NeedsEntry): SearchFields {
  return {
    issue: e.issue,
    title: e.title,
    stage: e.stage,
    priority: e.priority,
    repo: e.repo,
    epic: e.epic ?? null,
    kind: e.kind,
    status: STATUS_OF[e.kind],
    reason: e.reason,
  };
}

export function NeedsYou(props: { snapshot: Snapshot }) {
  const { snapshot } = props;

  const [query, setQuery] = useState("");
  const [byEpic, setByEpic] = useState(false);

  // Every waiting ticket is a row: the full list when the server sends it, else the top tickets.
  // "Left the snapshot" (read-only until Re-sort) is judged against this unfiltered list; the repo filter
  // (visible) is applied only when building `listed`, so hiding a repo hides its rows instead of
  // turning them into false "No longer waiting here" rows.
  const serverList = snapshot.needs.entries ?? snapshot.needs.top;
  const serverKeys = serverList.map(keyOf);
  const serverSet = new Set(serverKeys);
  const serverShown = serverList.filter((e) => visible(snapshot, e));
  const serverShownKeys = serverShown.map(keyOf);

  // Sticky order: rows on screen keep their place; new rows append in server order. Re-sort adopts the server order.
  // New keys are appended during render (adjust-state-while-rendering), not in an effect, so a refetch never
  // paints a frame with the stale order.
  const [storedOrder, setStoredOrder] = useState<string[]>(() => serverKeys);
  const fresh = serverKeys.filter((k) => !storedOrder.includes(k));
  const order = fresh.length > 0 ? [...storedOrder, ...fresh] : storedOrder;
  if (fresh.length > 0) setStoredOrder(order);
  // The last entry seen per key, so a row that left the snapshot stays in place (read-only) until Re-sort.
  // Written during render on purpose: each write stores the current props' entry under its own key, so it is
  // idempotent and a StrictMode double render writes the same values. Keep any write added here idempotent.
  const lastSeen = useRef<Map<string, NeedsEntry>>(new Map());
  for (const entry of serverList) lastSeen.current.set(keyOf(entry), entry);
  // Keys that already got the expanded default; a key gets it once, the first time it is the listed top.
  const defaulted = useRef<Set<string>>(new Set());
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(new Set());

  const listed = order.flatMap((key) => {
    const entry = lastSeen.current.get(key);
    if (!entry || !visible(snapshot, entry)) return [];
    return [{ key, entry, readOnly: !serverSet.has(key) }];
  });

  const shown = listed.filter(({ entry }) =>
    matchesQuery(needsFields(entry), query),
  );

  const top = listed[0]?.key;
  useEffect(() => {
    if (top === undefined || defaulted.current.has(top)) return;
    defaulted.current.add(top);
    setExpanded((prev) => new Set(prev).add(top));
  }, [top]);

  // Changed rows: every listed row that left the snapshot, plus every listed live row whose index differs
  // from its index in the server's (filtered) order. The count is positional (the plan's "keys whose position
  // differs"), so one new ticket the server ranks first, which appends at the bottom, shifts and counts every row.
  // Rows hidden by the repo filter are not counted.
  const present = listed.filter((d) => !d.readOnly).map((d) => d.key);
  const moved = present.filter((k, i) => serverShownKeys[i] !== k).length;
  const vanished = listed.length - present.length;
  const changed = moved + vanished;
  const hasChanges = changed > 0;

  // Count urgent entries that are hidden by the search
  const urgentHidden = listed.filter(
    ({ entry }) =>
      entry.priority === "urgent" && !matchesQuery(needsFields(entry), query),
  ).length;

  // Render OrchestratorNotice for each repo in serverShown
  const repoNotices = [...new Set(serverShown.map((e) => e.repo))];

  const isSearching = query.trim() !== "";

  const row = ({ key, entry, readOnly }: (typeof shown)[number]) => (
    <TicketRow
      key={key}
      entry={entry}
      worktree={worktreeOf(snapshot, entry)}
      expanded={expanded.has(key)}
      onToggle={() => {
        setExpanded((prev) => {
          const next = new Set(prev);
          if (next.has(key)) {
            next.delete(key);
          } else {
            next.add(key);
          }
          return next;
        });
      }}
      color={snapshot.repo_meta?.[entry.repo]?.color ?? null}
      issueUrlBase={snapshot.repo_meta?.[entry.repo]?.issue_url_base ?? null}
      readOnly={readOnly}
    />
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
        shown={shown.length}
        total={listed.length}
        urgentHidden={urgentHidden > 0 ? urgentHidden : undefined}
      />
      <label className="flex items-center gap-1 text-sm">
        <input
          type="checkbox"
          checked={byEpic}
          onChange={(e) => setByEpic(e.target.checked)}
        />
        Group by epic
      </label>
      {listed.length === 0 && !isSearching && (
        <p className="text-slate-500">Nothing is waiting on you.</p>
      )}
      {hasChanges && (
        <button
          type="button"
          className="rounded border border-slate-300 px-3 py-1 text-sm"
          onClick={() => {
            for (const k of order) {
              if (!serverSet.has(k)) lastSeen.current.delete(k);
            }
            setStoredOrder(serverKeys);
          }}
        >
          Re-sort ({changed} changed)
        </button>
      )}
      {byEpic
        ? groupByEpic(shown, (d) => d.entry.epic).map((g) => (
            <section
              key={g.label}
              data-testid="epic-group"
              className="space-y-2"
            >
              <h2 className="text-xs font-semibold uppercase text-slate-500">
                {g.label}
              </h2>
              {g.items.map(row)}
            </section>
          ))
        : shown.map(row)}
    </div>
  );
}
