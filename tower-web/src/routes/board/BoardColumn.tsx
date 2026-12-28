import { type BoardItem, TicketCard } from "../../components/TicketCard";
import { COLUMN_LABEL, type COLUMNS } from "./columns";

/** One column of the Board: its heading and its cards. */
export function BoardColumn({
  col,
  items,
  collapsed,
  elapsed,
  isPending,
  onOpen,
}: {
  col: (typeof COLUMNS)[number];
  items: BoardItem[];
  /** How many older done cards are left out; only the done column shows it. */
  collapsed: number;
  /** Seconds since the snapshot arrived, added to each card's time in state. */
  elapsed: number;
  isPending: (item: BoardItem) => boolean;
  onOpen: (key: string) => void;
}) {
  return (
    <section
      data-testid={`column-${col}`}
      className={`w-56 shrink-0 space-y-2 ${col === "needs_action" ? "rounded border border-blue-300 bg-blue-50 p-2" : ""}`}
    >
      <h3
        className={`text-xs font-semibold uppercase ${col === "needs_action" ? "text-blue-800" : "text-slate-500"}`}
      >
        {COLUMN_LABEL[col] ?? col.replace("_", " ")}
      </h3>
      {items.map((i) => (
        <TicketCard
          key={i.key}
          item={i}
          liveSecs={i.baseSecs === null ? null : i.baseSecs + elapsed}
          pending={isPending(i)}
          onOpen={() => onOpen(i.key)}
        />
      ))}
      {col === "done" && collapsed > 0 ? (
        <p data-testid="done-collapsed" className="text-xs text-slate-500">
          {collapsed} older done
        </p>
      ) : null}
    </section>
  );
}
