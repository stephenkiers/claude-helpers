import { useId, useState } from "react";
import { type BoardItem, TicketCard } from "../../components/TicketCard";
import { type ColumnKey, columnLabel, columnTestId } from "./columns";

interface ColumnProps {
  col: ColumnKey;
  items: BoardItem[];
  /** How many older done cards are left out; only the done column shows it. */
  collapsed: number;
  /** Seconds since the snapshot arrived, added to each card's time in state. */
  elapsed: number;
  isPending: (item: BoardItem) => boolean;
  /** Some filter is set. */
  filtering: boolean;
}

/** One column of the Board: its heading and its cards. */
export function BoardColumn(props: ColumnProps) {
  const { col, collapsed } = props;
  if (col === "not_started") return <NotStartedColumn {...props} />;
  return (
    <section
      data-testid={columnTestId(col)}
      className="w-56 shrink-0 space-y-2"
    >
      <h3 className="text-xs font-semibold uppercase text-slate-500">
        {columnLabel(col)}
      </h3>
      <Cards {...props} />
      {col === "done" && collapsed > 0 ? (
        <p data-testid="done-collapsed" className="text-xs text-slate-500">
          {collapsed} older done
        </p>
      ) : null}
    </section>
  );
}

function Cards({
  items,
  elapsed,
  isPending,
  narrow,
}: Pick<ColumnProps, "items" | "elapsed" | "isPending"> & {
  narrow?: boolean;
}) {
  return items.map((i) => (
    <TicketCard
      key={i.key}
      item={i}
      liveSecs={i.baseSecs === null ? null : i.baseSecs + elapsed}
      pending={isPending(i)}
      narrow={narrow}
    />
  ));
}

const COLLAPSED_KEY = "tower:board:not-started-collapsed";

/** Whether the reader folded the column, kept in this browser. Without storage it lasts until the page goes. */
function useCollapsed(): [boolean, (next: boolean) => void] {
  const [collapsed, setCollapsed] = useState(() => {
    try {
      return localStorage.getItem(COLLAPSED_KEY) === "true";
    } catch {
      return false;
    }
  });
  return [
    collapsed,
    (next) => {
      setCollapsed(next);
      try {
        localStorage.setItem(COLLAPSED_KEY, String(next));
      } catch {
        // Storage full or blocked.
      }
    },
  ];
}

/** The first column: narrow, and foldable by its heading. */
function NotStartedColumn(props: ColumnProps) {
  const { col, items, filtering } = props;
  const [collapsed, setCollapsed] = useCollapsed();
  const listId = useId();
  // A filter that matches a card here opens the column; the stored choice returns when the filter goes.
  const forced = filtering && items.length > 0;
  const open = !collapsed || forced;
  return (
    <section
      data-testid={columnTestId(col)}
      className="w-40 shrink-0 space-y-2"
    >
      <h3 className="text-xs font-semibold text-slate-500">
        <button
          type="button"
          aria-expanded={open}
          aria-controls={listId}
          // Folding would do nothing visible while a filter holds the column open.
          aria-disabled={forced}
          className="flex items-center gap-1"
          onClick={() => {
            if (!forced) setCollapsed(!collapsed);
          }}
        >
          <span aria-hidden="true">{open ? "▾" : "▸"}</span>
          {`${columnLabel(col)} (${items.length})`}
        </button>
      </h3>
      <div id={listId} className="space-y-2">
        {open ? <Cards {...props} narrow /> : null}
      </div>
    </section>
  );
}
