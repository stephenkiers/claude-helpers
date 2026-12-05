import { useEffect, useRef, useState } from "react";
import { OrchestratorNotice } from "../components/OrchestratorNotice";
import { TicketRow } from "../components/TicketRow";
import type { NeedsEntry, Snapshot } from "../types";

function visible(snapshot: Snapshot, e: NeedsEntry): boolean {
  const hidden = snapshot.view.repos[e.repo]?.shown === false;
  return !hidden || e.priority === "urgent";
}

function keyOf(e: NeedsEntry): string {
  return `${e.repo}#${e.issue}`;
}

function worktreeOf(snapshot: Snapshot, e: NeedsEntry): string | null {
  const rows = snapshot.flows[e.repo] ?? [];
  return rows.find((r) => r.name === e.flow)?.worktree ?? null;
}

export function NeedsYou(props: { snapshot: Snapshot }) {
  const { snapshot } = props;

  // Every waiting ticket is a row: the full list when the server sends it, else the top tickets.
  const serverList = snapshot.needs.entries ?? snapshot.needs.top;
  const serverShown = serverList.filter((e) => visible(snapshot, e));
  const serverKeys = serverShown.map(keyOf);
  const serverKey = serverKeys.join("\n");

  // Sticky order: rows on screen keep their place; new rows append in server order. Re-sort adopts the server order.
  const [order, setOrder] = useState<string[]>(() => serverKeys);
  // The last entry seen per key, so a row that left the snapshot stays in place (read-only) until Re-sort.
  const lastSeen = useRef<Map<string, NeedsEntry>>(new Map());
  for (const entry of serverShown) lastSeen.current.set(keyOf(entry), entry);
  // Keys that already got the expanded default; a key gets it once, the first time it is the displayed top.
  const defaulted = useRef<Set<string>>(new Set());
  const [expanded, setExpanded] = useState<ReadonlySet<string>>(new Set());

  useEffect(() => {
    const keys = serverKey === "" ? [] : serverKey.split("\n");
    setOrder((prev) => {
      const fresh = keys.filter((k) => !prev.includes(k));
      return fresh.length > 0 ? [...prev, ...fresh] : prev;
    });
  }, [serverKey]);

  const top = order[0];
  useEffect(() => {
    if (top === undefined || defaulted.current.has(top)) return;
    defaulted.current.add(top);
    setExpanded((prev) => new Set(prev).add(top));
  }, [top]);

  const serverSet = new Set(serverKeys);
  const displayed = order.flatMap((key) => {
    const entry = lastSeen.current.get(key);
    return entry ? [{ key, entry, readOnly: !serverSet.has(key) }] : [];
  });

  // Changed rows: every row that left the snapshot, plus every present row whose place differs from the server order.
  const present = order.filter((k) => serverSet.has(k));
  const moved = present.filter((k, i) => serverKeys[i] !== k).length;
  const vanished = order.length - present.length;
  const changed = moved + vanished;
  const hasChanges = changed > 0;

  // Render OrchestratorNotice for each repo in serverShown
  const repoNotices = [...new Set(serverShown.map((e) => e.repo))];

  return (
    <div className="space-y-4">
      {repoNotices.map((repo) => (
        <OrchestratorNotice
          key={repo}
          repo={repo}
          state={snapshot.orchestrators?.[repo]}
        />
      ))}
      {displayed.length === 0 && (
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
            setOrder(serverKeys);
          }}
        >
          Re-sort ({changed} changed)
        </button>
      )}
      {displayed.map(({ key, entry, readOnly }) => (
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
          issueUrlBase={
            snapshot.repo_meta?.[entry.repo]?.issue_url_base ?? null
          }
          readOnly={readOnly}
        />
      ))}
    </div>
  );
}
