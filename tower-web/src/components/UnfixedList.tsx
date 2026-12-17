import type { UnfixedFindings, UnfixedItem } from "../types";

function plural(n: number, word: string): string {
  return `${n} ${word}${n === 1 ? "" : "s"}`;
}

function notes(of: { asked: boolean; tried: boolean }): string[] {
  if (of.asked) return ["You asked for this to be fixed, and it was not."];
  return of.tried ? ["A fix was attempted and it is still open."] : [];
}

function Item({ item }: { item: UnfixedItem }) {
  const extra = [...notes(item), item.why].filter(Boolean).join(" ");
  return (
    <li>
      {item.title}
      {extra && <span className="block opacity-70">{extra}</span>}
    </li>
  );
}

/** What the review left unfixed: grouped problems when there are any, else one bullet per finding. */
export function UnfixedList({ unfixed }: { unfixed: UnfixedFindings }) {
  const { problems, items } = unfixed;
  if (items.length === 0) return null;
  const grouped = problems.length > 0;
  const heading = grouped
    ? `${plural(problems.length, "problem")} left unfixed`
    : `${plural(items.length, "review finding")} left unfixed`;
  return (
    <div className="mt-2 space-y-2 break-words">
      <p className="font-semibold">{heading}</p>
      {grouped ? (
        <ol className="list-decimal space-y-3 pl-5">
          {problems.map((p) => (
            <li key={p.finding_ids.join()}>
              <p className="font-medium">{p.headline}</p>
              <ul className="mt-1 list-disc space-y-1 pl-5">
                {[...p.points, ...notes(p)].map((point) => (
                  <li key={point}>{point}</li>
                ))}
              </ul>
              <p className="mt-1 opacity-70">
                {p.severity && `${p.severity} severity · `}
                {plural(p.count, "report")}
              </p>
            </li>
          ))}
        </ol>
      ) : (
        <ul className="list-disc space-y-1 pl-5">
          {items.map((item) => (
            <Item key={item.id} item={item} />
          ))}
        </ul>
      )}
      <details>
        <summary className="cursor-pointer opacity-70">
          Technical details
        </summary>
        <ul className="mt-1 space-y-1 pl-3">
          {items.map((item) => (
            <li key={item.id}>
              <code>{[item.id, ...item.copies].join(", ")}</code> {item.title}
              {item.why && `: ${item.why}`}
            </li>
          ))}
        </ul>
      </details>
    </div>
  );
}
