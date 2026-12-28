import { SearchBox } from "../../components/SearchBox";
import { BANDS } from "../../priority";
import { ORDERS } from "./boardSearch";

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

/** The Board's filter row. Controlled: the Board holds the values. */
export function BoardFilters({
  query,
  onQueryChange,
  epic,
  onEpicChange,
  epics,
  priority,
  onPriorityChange,
  needsMe,
  onNeedsMeChange,
  order,
  onOrderChange,
  shown,
  total,
}: {
  query: string;
  onQueryChange: (v: string) => void;
  epic: string;
  onEpicChange: (v: string) => void;
  /** The epic labels on the board. */
  epics: string[];
  /** A band label from BANDS, or "" for all. */
  priority: string;
  onPriorityChange: (v: string) => void;
  needsMe: boolean;
  onNeedsMeChange: (v: boolean) => void;
  order: string;
  onOrderChange: (v: string) => void;
  /** Cards shown, and cards before the search. */
  shown: number;
  total: number;
}) {
  return (
    <div data-testid="filters" className="flex flex-wrap items-center gap-3">
      <SearchBox
        query={query}
        onChange={onQueryChange}
        shown={shown}
        total={total}
      />
      <Select
        label="Epic"
        value={epic}
        onChange={onEpicChange}
        // An epic from the URL may have left the board: list it, so the select shows what is filtering.
        options={epic === "" || epics.includes(epic) ? epics : [...epics, epic]}
        all="All"
      />
      <Select
        label="Priority"
        value={priority}
        onChange={onPriorityChange}
        options={[...BANDS]}
        all="All"
      />
      <label className="flex items-center gap-1 text-sm">
        <input
          type="checkbox"
          checked={needsMe}
          onChange={(e) => onNeedsMeChange(e.target.checked)}
        />
        Needs me only
      </label>
      <Select
        label="Order"
        value={order}
        onChange={onOrderChange}
        options={[...ORDERS]}
      />
    </div>
  );
}
