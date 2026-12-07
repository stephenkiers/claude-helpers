import { type ChangeEvent } from "react";

export function SearchBox(props: {
  query: string;
  onChange: (q: string) => void;
  shown: number;
  total: number;
  urgentHidden?: number;
}) {
  const hasQuery = props.query.trim() !== "";

  const handleChange = (e: ChangeEvent<HTMLInputElement>) => {
    props.onChange(e.target.value);
  };

  const handleClear = () => {
    props.onChange("");
  };

  return (
    <>
      <label className="flex items-center gap-1 text-sm">
        Search
        <input
          type="search"
          autoComplete="off"
          className="rounded border border-slate-300 px-1"
          value={props.query}
          onChange={handleChange}
        />
      </label>
      {hasQuery && (
        <p role="status" className="text-sm text-slate-600">
          Showing {props.shown} of {props.total}
          {props.urgentHidden !== undefined && props.urgentHidden > 0
            ? ` · ${props.urgentHidden} urgent hidden`
            : ""}
          {" · "}
          <button
            type="button"
            onClick={handleClear}
            className="text-blue-700 underline"
          >
            Clear
          </button>
        </p>
      )}
    </>
  );
}
