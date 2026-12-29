import { SearchBox } from "../../components/SearchBox";
import { activeFilters, BOARD_DEFAULTS, type BoardSearch } from "./boardSearch";
import { PriorityFilter } from "./PriorityFilter";

function Toggle({
  label,
  checked,
  onChange,
}: {
  label: string;
  checked: boolean;
  onChange: (v: boolean) => void;
}) {
  return (
    <label className="flex items-center gap-1 text-sm">
      <input
        type="checkbox"
        checked={checked}
        onChange={(e) => onChange(e.target.checked)}
      />
      {label}
    </label>
  );
}

/** The Board's filter row. Controlled: the Board holds the values. A card must pass every filter set. */
export function BoardFilters({
  search,
  onTextChange,
  onMinPrioritySlide,
  onChange,
  epics,
  shown,
  total,
}: {
  search: BoardSearch;
  /** Typing and sliding report every step; the caller decides when to store it. */
  onTextChange: (v: string) => void;
  onMinPrioritySlide: (v: number) => void;
  onChange: (part: Partial<BoardSearch>) => void;
  /** The epic labels on the board. */
  epics: string[];
  /** Cards shown, and cards before the search. */
  shown: number;
  total: number;
}) {
  const { epic } = search;
  // An epic from the URL may have left the board: list it, so the select shows what is filtering.
  const options =
    epic === "" || epics.includes(epic) ? epics : [...epics, epic];
  return (
    <div data-testid="filters" className="flex flex-wrap items-center gap-3">
      <SearchBox
        query={search.q}
        onChange={onTextChange}
        shown={shown}
        total={total}
      />
      <label className="flex items-center gap-1 text-sm">
        Epic
        <select
          className="rounded border border-slate-300 px-1"
          value={epic}
          onChange={(e) => onChange({ epic: e.target.value })}
        >
          <option value="">All</option>
          {options.map((o) => (
            <option key={o} value={o}>
              {o}
            </option>
          ))}
        </select>
      </label>
      <PriorityFilter
        value={search.minPriority}
        onSlide={onMinPrioritySlide}
        onCommit={(minPriority) => onChange({ minPriority })}
      />
      <Toggle
        label="Needs me only"
        checked={search.needsMe}
        onChange={(needsMe) => onChange({ needsMe })}
      />
      <Toggle
        label="Blocking"
        checked={search.blocking}
        onChange={(blocking) => onChange({ blocking })}
      />
      <Toggle
        label="Blocked"
        checked={search.blocked}
        onChange={(blocked) => onChange({ blocked })}
      />
      {activeFilters(search).length > 0 ? (
        <button
          type="button"
          className="rounded border border-slate-300 px-2 text-sm hover:bg-slate-100"
          onClick={() => onChange(BOARD_DEFAULTS)}
        >
          Clear filters
        </button>
      ) : null}
    </div>
  );
}
