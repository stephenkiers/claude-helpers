import { useQuery } from "@tanstack/react-query";
import { getMergeRecap } from "../api";
import type { MergeRecap, NeedsEntry } from "../types";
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

function when(iso: string | null): string {
  if (!iso) return "unknown";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString();
}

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
    [`Has ${recap.base} up to`, when(f.branched_at)],
    ["Last commit", when(f.head_at)],
    [`${recap.base} last fetched`, when(f.fetched_at)],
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
    queryKey: ["merge-recap", entry.repo, flow],
    queryFn: () => {
      // Only enabled with a flow; the fetch never runs without one.
      if (flow === null) throw new Error("no flow to recap");
      return getMergeRecap(entry.repo, flow);
    },
    refetchInterval: 30_000,
    retry: false,
    enabled: enabled && flow !== null,
  });
}

export function MergeRecapPanel({ entry }: { entry: NeedsEntry }) {
  const query = useMergeRecap(entry, true);
  if (query.isError) {
    return (
      <p role="alert" className="text-sm text-red-600">
        Could not load the merge recap. Nothing has been checked.
      </p>
    );
  }
  const recap = query.data;
  if (!recap?.facts) {
    return <p className="text-sm opacity-70">Loading the merge recap…</p>;
  }
  const tone = TONES[recap.level];
  const files = recap.facts.files;
  return (
    <section aria-label="Merge recap" className="mb-3 space-y-3 text-sm">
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
