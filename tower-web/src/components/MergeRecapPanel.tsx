import { useQuery } from "@tanstack/react-query";
import { queryErrorId } from "../dismissStore";
import { mergeRecapQuery } from "../queries";
import { formatWhen } from "../time";
import type { MergeRecap, MergeRepairView, NeedsEntry } from "../types";
import { ErrorNotice } from "./ErrorNotice";
import { UnfixedList } from "./UnfixedList";

const TONES: Record<MergeRecap["level"], { box: string; title: string }> = {
  danger: {
    box: "border-red-500 bg-red-500/10",
    title: "Do not merge without looking",
  },
  warn: {
    box: "border-amber-500 bg-amber-500/10",
    title: "Read before merging",
  },
  ok: {
    box: "border-green-500 bg-green-500/10",
    title: "Nothing found against merging",
  },
};

const OPEN_BY_DEFAULT = ["What changed", "Check", "Must-do list"];

function rows(recap: MergeRecap): [string, string][] {
  const f = recap.facts;
  const distance =
    f.ahead === null || f.behind === null
      ? "unknown"
      : `${f.behind} behind, ${f.ahead} ahead`;
  let conflicts = "unknown";
  if (f.conflicts !== null) {
    conflicts = f.conflicts.length ? f.conflicts.join(", ") : "none";
  }
  const out: [string, string][] = [
    [`Against origin/${recap.base}`, distance],
    ["Conflicts", conflicts],
    [`Has ${recap.base} up to`, formatWhen(f.branched_at)],
    ["Last commit", formatWhen(f.head_at)],
    [`${recap.base} last fetched`, formatWhen(f.fetched_at)],
  ];
  if (recap.cost_usd !== null) {
    out.push(["Cost", `$${recap.cost_usd.toFixed(2)}`]);
  }
  return out;
}

/** One recap per merge gate, shared by the panel and the buttons. */
export function useMergeRecap(entry: NeedsEntry, enabled: boolean) {
  const flow = entry.flow;
  return useQuery({
    // Only enabled with a flow; the fetch never runs without one.
    ...mergeRecapQuery(entry.repo, flow ?? ""),
    refetchInterval: 30_000,
    retry: false,
    enabled: enabled && flow !== null,
  });
}

/** What the merge repair did: the PR is not merged; the diff is plain text, never HTML. */
function RepairBlock({ repair }: { repair: MergeRepairView }) {
  const comparisonVerdict =
    typeof repair.comparison?.verdict === "string"
      ? repair.comparison.verdict
      : null;
  const comparisonReason =
    typeof repair.comparison?.reason === "string"
      ? repair.comparison.reason
      : null;
  return (
    <div
      data-testid="merge-repair"
      className="rounded border-l-4 border-amber-500 bg-amber-500/10 p-3 space-y-2"
    >
      <p className="font-semibold">{repair.headline}</p>
      <p className="font-semibold">The PR is not merged.</p>
      <p className="break-words">
        <span className="opacity-70">What failed: </span>
        {repair.what_failed}
      </p>
      {comparisonVerdict ? (
        <p className="break-words">
          <span className="opacity-70">Comparison with main: </span>
          {comparisonVerdict}
          {comparisonReason ? ` (${comparisonReason})` : ""}
        </p>
      ) : null}
      {repair.test_edits.length > 0 ? (
        <div>
          <p className="opacity-70">Existing tests it edited:</p>
          <ul className="list-disc pl-5 break-all">
            {repair.test_edits.map((f) => (
              <li key={f}>{f}</li>
            ))}
          </ul>
        </div>
      ) : null}
      {repair.outside_files.length > 0 ? (
        <div>
          <p className="opacity-70">
            Files it touched outside the earlier diff:
          </p>
          <ul className="list-disc pl-5 break-all">
            {repair.outside_files.map((f) => (
              <li key={f}>{f}</li>
            ))}
          </ul>
        </div>
      ) : null}
      <div>
        <p className="opacity-70">
          What the repair changed{repair.diff_truncated ? " (cut short)" : ""}:
        </p>
        <pre
          data-testid="merge-repair-diff"
          className="max-h-80 overflow-auto whitespace-pre rounded bg-slate-900 p-2 text-xs text-slate-100"
        >
          {repair.diff || "No change."}
        </pre>
        <p className="mt-1 text-xs">
          Full diff: <code>{repair.diff_command}</code>
        </p>
      </div>
    </div>
  );
}

export function MergeRecapPanel({ entry }: { entry: NeedsEntry }) {
  const query = useMergeRecap(entry, true);
  if (query.isError) {
    return (
      <ErrorNotice
        message={`Could not load the merge recap. Nothing has been checked. ${query.error.message}`}
        doing="Loading the merge recap"
        place={{ kind: "ticket", repo: entry.repo, issue: entry.issue }}
        dismiss={{
          kind: "hide",
          id: queryErrorId(
            mergeRecapQuery(entry.repo, entry.flow ?? "").queryKey,
          ),
        }}
      />
    );
  }
  const recap = query.data;
  if (!recap?.facts) {
    return <p className="text-sm opacity-70">Loading the merge recap…</p>;
  }
  const tone = TONES[recap.level];
  const files = recap.facts.files;
  const repair = recap.repair;
  return (
    <section aria-label="Merge recap" className="mb-3 space-y-3 text-sm">
      {recap.main_frozen ? (
        <p
          role="alert"
          data-testid="main-frozen"
          className="rounded border-l-4 border-red-500 bg-red-500/10 p-3 font-semibold break-words"
        >
          {recap.main_frozen}
        </p>
      ) : null}
      {repair ? <RepairBlock repair={repair} /> : null}
      <div className={`rounded border-l-4 p-3 ${tone.box}`}>
        <p className="font-semibold">{tone.title}</p>
        {recap.warnings.length > 0 && (
          <ul className="mt-1 list-disc space-y-1 pl-5 break-words">
            {recap.warnings.map((warning) => (
              <li key={warning}>{warning}</li>
            ))}
          </ul>
        )}
        {recap.unfixed && <UnfixedList unfixed={recap.unfixed} />}
      </div>
      <dl className="grid grid-cols-[max-content_1fr] gap-x-4 gap-y-1">
        {rows(recap).map(([name, value]) => (
          <div key={name} className="contents">
            <dt className="opacity-70">{name}</dt>
            <dd className="break-words">{value}</dd>
          </div>
        ))}
      </dl>
      {recap.pr_url && (
        <a
          className="underline"
          href={recap.pr_url}
          target="_blank"
          rel="noreferrer"
        >
          Open pull request
        </a>
      )}
      {recap.sections.map((section) => (
        <details
          key={section.title}
          open={OPEN_BY_DEFAULT.includes(section.title)}
        >
          <summary className="cursor-pointer font-semibold">
            {section.title}
          </summary>
          <ul className="mt-1 space-y-1 pl-3 break-words whitespace-pre-wrap">
            {section.lines.map((line, i) => (
              <li key={i}>{line}</li>
            ))}
          </ul>
        </details>
      ))}
      {files.length > 0 && (
        <details>
          <summary className="cursor-pointer font-semibold">
            Files changed ({files.length})
          </summary>
          <ul className="mt-1 space-y-1 pl-3 break-all">
            {files.map((file) => (
              <li key={file.path}>
                {file.path}{" "}
                <span className="opacity-70">
                  +{file.added ?? "?"} −{file.removed ?? "?"}
                </span>
              </li>
            ))}
          </ul>
        </details>
      )}
    </section>
  );
}
