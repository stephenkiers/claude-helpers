// The saved filters: switch between them, save what this window shows, rename and delete.
import {
  type FormEvent,
  type KeyboardEvent,
  type ReactNode,
  type RefObject,
  useEffect,
  useId,
  useRef,
  useState,
} from "react";
import { type EmbeddedError, viewsFileError } from "../embeddedErrors";
import { filterCount } from "../needsYouView";
import { useSaveViews } from "../queries";
import type {
  FilterValues,
  SavedFilter,
  Snapshot,
  ViewsRequest,
  ViewsResponse,
} from "../types";
import {
  covers,
  DEFAULT_ID,
  useWindowView,
  useWindowViewContext,
  type WindowView,
} from "../windowView";
import { ErrorNotice } from "./ErrorNotice";

/** The loaded filters, or Default alone with `failed` when they could not be loaded. */
export type SavedFilters =
  | ViewsResponse
  | { state: "failed"; filters: SavedFilter[]; error: string };

/** Shows a filter with nothing changed on top; resolves once the address says so. */
export type PickFilter = (
  id: string,
  options?: { replace?: boolean },
) => Promise<void>;

interface Props {
  snapshot: Snapshot;
  saved: SavedFilters;
  onPick: PickFilter;
}

const MAX_NAME = 60;
const BUTTON =
  "rounded border border-slate-300 px-2 py-0.5 text-sm disabled:opacity-50";

export function FilterMenu(props: Props) {
  const view = useWindowViewContext();
  const { differs } = useWindowView(props.snapshot);
  const [open, setOpen] = useState(false);
  const rootRef = useRef<HTMLDivElement>(null);
  const triggerRef = useRef<HTMLButtonElement>(null);
  // Here and not in the panel, so a save that is refused after the panel closed is still shown.
  const save = useSaveViews();
  // For replies that arrive late: what is true then, not when the button was clicked.
  const inUse = useRef<string | null>(null);
  inUse.current = view?.filter.id ?? null;
  const closings = useRef(0);

  // Cmd+K only: Ctrl+K deletes to the end of the line in a text field on macOS.
  useEffect(() => {
    function onKey(ev: globalThis.KeyboardEvent) {
      if (ev.key.toLowerCase() !== "k" || !ev.metaKey) return;
      if (ev.ctrlKey || ev.altKey || ev.shiftKey) return;
      ev.preventDefault();
      if (!ev.repeat) setOpen((was) => !was);
    }
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  }, []);

  useEffect(() => {
    if (!open) return;
    function onKey(ev: globalThis.KeyboardEvent) {
      if (ev.key === "Escape" && !ev.isComposing) setOpen(false);
    }
    function onClick(ev: MouseEvent) {
      if (!rootRef.current?.contains(ev.target as Node)) setOpen(false);
    }
    document.addEventListener("keydown", onKey);
    // Before React's own handlers, which may take the clicked button off the page.
    document.addEventListener("click", onClick, true);
    return () => {
      closings.current += 1;
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("click", onClick, true);
      // A click on another control keeps the focus it just got.
      const at = document.activeElement;
      if (at === null || at === document.body || rootRef.current?.contains(at))
        triggerRef.current?.focus();
    };
  }, [open]);

  if (view === null) return null;
  const { name } = view.filter;
  return (
    <div ref={rootRef} className="relative shrink-0">
      <button
        ref={triggerRef}
        type="button"
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-label={differs ? `Filter: ${name}, changed` : `Filter: ${name}`}
        title="Quick filters (Cmd+K)"
        className="max-w-60 truncate rounded border border-slate-400 px-3 py-1 text-sm"
        onClick={() => setOpen(!open)}
      >
        {name}
        {differs && " · changed"}
      </button>
      {open && (
        <FilterPanel
          {...props}
          view={view}
          differs={differs}
          save={save}
          inUse={inUse}
          closings={closings}
          onClose={() => setOpen(false)}
        />
      )}
      {!open && <SaveError save={save} className="mt-1 max-w-96" />}
    </div>
  );
}

type Save = ReturnType<typeof useSaveViews>;

function SaveError({ save, className }: { save: Save; className?: string }) {
  if (!save.isError) return null;
  return (
    <div className={className}>
      <ErrorNotice
        message={save.error.message}
        doing="Saving a filter"
        place={{ kind: "home", file: "views.json" }}
        dismiss={{ kind: "reset", run: save.reset }}
      />
    </div>
  );
}

/** What replaces a button while it asks for more. */
type Asking =
  | { what: "create" }
  | { what: "rename"; id: string }
  | { what: "delete"; id: string }
  | { what: "narrow" };

function askingKey(asking: Asking): string {
  return "id" in asking ? `${asking.what} ${asking.id}` : asking.what;
}

function matchesFind(filter: SavedFilter, find: string): boolean {
  const word = find.trim().toLowerCase();
  return [filter.name, ...(filter.repos ?? [])].some((text) =>
    text.toLowerCase().includes(word),
  );
}

/** The repos to save, from what this window shows. A repo Tower does not know now stays in the filter. */
function reposToSave(
  snapshot: Snapshot,
  keepUnknownOf: SavedFilter | null,
): string[] | null {
  const known = snapshot.repos;
  const shown = known.filter((r) => snapshot.view.repos[r]?.shown !== false);
  if (shown.length === known.length) return null;
  const unknown = (keepUnknownOf?.repos ?? []).filter(
    (r) => !known.includes(r),
  );
  return [...shown, ...unknown];
}

function FilterPanel(
  props: Props & {
    view: WindowView;
    differs: boolean;
    save: Save;
    /** The id of the filter this window shows now. */
    inUse: RefObject<string | null>;
    /** How often the panel was closed. */
    closings: RefObject<number>;
    onClose: () => void;
  },
) {
  const { snapshot, saved, view, save, inUse, closings, onPick, onClose } =
    props;
  const current = view.filter;
  const { filters } = saved;
  const [find, setFind] = useState("");
  const [at, setAt] = useState(() =>
    Math.max(
      0,
      filters.findIndex((f) => f.id === current.id),
    ),
  );
  const [asking, setAsking] = useState<Asking | null>(null);
  const panelRef = useRef<HTMLDivElement>(null);
  const findRef = useRef<HTMLInputElement>(null);
  const lastAsked = useRef<string | null>(null);

  // The find field first; after a question, the button that asked it, if it is still there.
  useEffect(() => {
    if (asking !== null) {
      lastAsked.current = askingKey(asking);
      return;
    }
    const button = [
      ...(panelRef.current?.querySelectorAll<HTMLElement>("[data-asks]") ?? []),
    ].find((el) => el.dataset.asks === lastAsked.current);
    (button ?? findRef.current)?.focus();
  }, [asking]);

  const rows = filters.filter((f) => matchesFind(f, find));
  const highlighted = Math.min(at, rows.length - 1);
  const isOff = saved.state !== "ok" && saved.state !== "missing";
  const disabled = isOff || save.isPending;
  const listId = useId();
  const highlightedRow = rows[highlighted];
  const highlightedId = highlightedRow && `${listId} ${highlightedRow.id}`;
  useEffect(() => {
    if (highlightedId === undefined) return;
    // Optional: jsdom has no scrollIntoView.
    document
      .getElementById(highlightedId)
      ?.scrollIntoView?.({ block: "nearest" });
  }, [highlightedId]);

  const ask = (next: Asking | null) => {
    save.reset();
    setAsking(next);
  };
  const pick = (id: string) => {
    void onPick(id);
    onClose();
  };
  /** Sends one change. A refused one leaves everything as it is, with the server's message. */
  const send = (
    body: ViewsRequest,
    then: { beforeShown?: () => Promise<void>; done: (id?: string) => void },
  ) => {
    save
      .mutateAsync({ body, beforeShown: then.beforeShown })
      .then(then.done, () => {}); // shown from save.error
  };

  const values = (repos: string[] | null): FilterValues => ({
    repos,
    board: view.board,
    needs: view.needs,
  });
  const updatedRepos =
    view.address.repos === undefined
      ? current.repos
      : reposToSave(snapshot, current);
  // The alerts and the inbox follow Default, so taking a repo out of it silences that repo.
  const leftOut =
    current.id === DEFAULT_ID
      ? snapshot.repos.filter(
          (r) => covers(current.repos, r) && !covers(updatedRepos, r),
        )
      : [];

  /** Runs `move` and closes the panel, unless the person has since closed it or gone to another filter. */
  const unlessMoved = (move: (id?: string) => void) => {
    const wasClosed = closings.current;
    return (id?: string) => {
      if (closings.current !== wasClosed) return;
      if (inUse.current === current.id) move(id);
      onClose();
    };
  };
  const create = (name: string) =>
    send(
      { op: "create", name, ...values(reposToSave(snapshot, null)) },
      { done: unlessMoved((id) => id !== undefined && void onPick(id)) },
    );
  const update = () =>
    send(
      { op: "update", id: current.id, ...values(updatedRepos) },
      {
        done: unlessMoved(() => void onPick(current.id, { replace: true })),
      },
    );
  const rename = (id: string, name: string) =>
    send({ op: "rename", id, name }, { done: () => setAsking(null) });
  const remove = (id: string) =>
    send(
      { op: "delete", id },
      {
        // Leave it before it goes, so the page never says the filter no longer exists.
        beforeShown: async () => {
          if (inUse.current === id) await onPick(DEFAULT_ID);
        },
        done: () => setAsking(null),
      },
    );

  function onFindKey(ev: KeyboardEvent<HTMLInputElement>) {
    if (ev.nativeEvent.isComposing) return;
    if (ev.key === "ArrowDown") {
      ev.preventDefault();
      setAt(Math.min(highlighted + 1, rows.length - 1));
    } else if (ev.key === "ArrowUp") {
      ev.preventDefault();
      setAt(Math.max(highlighted - 1, 0));
    } else if (ev.key === "Enter") {
      ev.preventDefault();
      const row = rows[highlighted];
      if (row) pick(row.id);
    }
  }

  return (
    <div
      ref={panelRef}
      role="dialog"
      aria-label="Quick filters"
      className="absolute right-0 z-20 mt-1 w-96 space-y-2 rounded border border-slate-300 bg-white p-3 shadow-lg"
    >
      <input
        ref={findRef}
        type="text"
        autoComplete="off"
        aria-label="Find a filter"
        aria-controls={listId}
        aria-activedescendant={highlightedId}
        placeholder="Find a filter"
        className="w-full rounded border border-slate-300 px-2 py-1 text-sm"
        value={find}
        onChange={(ev) => {
          setFind(ev.target.value);
          setAt(0);
        }}
        onKeyDown={onFindKey}
      />
      <ul id={listId} className="max-h-80 space-y-1 overflow-y-auto">
        {rows.map((f, i) => (
          <li key={f.id} id={`${listId} ${f.id}`}>
            <FilterRow
              filter={f}
              count={filterCount(snapshot, f)}
              isCurrent={f.id === current.id}
              isHighlighted={i === highlighted}
              disabled={disabled}
              asking={
                asking !== null && "id" in asking && asking.id === f.id
                  ? asking.what
                  : null
              }
              onPick={() => pick(f.id)}
              onAsk={(what) => ask({ what, id: f.id })}
              onCancel={() => ask(null)}
              onRename={(name) => rename(f.id, name)}
              onDelete={() => remove(f.id)}
            />
          </li>
        ))}
      </ul>
      {rows.length === 0 && (
        <p className="text-sm text-slate-600">No filter matches.</p>
      )}
      <StatusText saved={saved} />
      <div className="space-y-2 border-t border-slate-200 pt-2">
        {props.differs &&
          (asking?.what === "narrow" ? (
            <Confirm
              text={`Mac stop alerts and flow3 inbox will follow these repos. Left out: ${leftOut.join(", ")}, and any repo added later.`}
              action="Update Default"
              disabled={disabled}
              onConfirm={update}
              onCancel={() => ask(null)}
            />
          ) : (
            <button
              type="button"
              data-asks="narrow"
              className={BUTTON}
              disabled={disabled}
              onClick={() =>
                leftOut.length > 0 ? ask({ what: "narrow" }) : update()
              }
            >
              Update {current.name}
            </button>
          ))}
        {asking?.what === "create" ? (
          <NameForm
            label="Name of the new filter"
            action="Save"
            initial=""
            disabled={disabled}
            onSubmit={create}
            onCancel={() => ask(null)}
          />
        ) : (
          <button
            type="button"
            data-asks="create"
            className={`${BUTTON} block`}
            disabled={disabled}
            onClick={() => ask({ what: "create" })}
          >
            Save as new filter
          </button>
        )}
      </div>
      <SaveError save={save} />
    </div>
  );
}

export const NEWER_TEXT =
  "The saved filters file was written by a newer Tower. Saving is off.";

/** The saved filters file cannot be read. On the page and in the dropdown; one dismissal hides both. */
export function ViewsFileNotice(props: {
  error: EmbeddedError;
  fallback?: ReactNode;
}) {
  return (
    <ErrorNotice
      blocked="Saving filters is off until the file can be read."
      message={props.error.message}
      doing="Reading the saved filters"
      place={{ kind: "home", file: "views.json" }}
      dismiss={{ kind: "hide", id: props.error.id }}
      fallback={props.fallback}
    />
  );
}

function StatusText({ saved }: { saved: SavedFilters }) {
  const line = (text: string) => (
    <p className="text-sm text-slate-600">{text}</p>
  );
  const off = line("Saving filters is off.");
  const unusable = viewsFileError(saved);
  if (unusable) return <ViewsFileNotice error={unusable} fallback={off} />;
  if (saved.state === "failed") return off;
  if (saved.state === "newer") return line(NEWER_TEXT);
  if (saved.state !== "missing") return null;
  const muted = saved.muted ?? [];
  return line(
    muted.length === 0
      ? "No saved filters yet."
      : `No saved filters yet. Saving a filter ends the old hiding of ${muted.join(", ")}: alerts and flow3 inbox will include them until you hide them and update Default.`,
  );
}

function FilterRow(props: {
  filter: SavedFilter;
  count: number;
  isCurrent: boolean;
  isHighlighted: boolean;
  disabled: boolean;
  asking: "rename" | "delete" | null;
  onPick: () => void;
  onAsk: (what: "rename" | "delete") => void;
  onCancel: () => void;
  onRename: (name: string) => void;
  onDelete: () => void;
}) {
  const { filter, asking, disabled } = props;
  const { id, name } = filter;
  if (asking === "rename") {
    return (
      <NameForm
        label={`New name for ${name}`}
        action="Rename"
        initial={name}
        disabled={disabled}
        onSubmit={props.onRename}
        onCancel={props.onCancel}
      />
    );
  }
  if (asking === "delete") {
    return (
      <Confirm
        text={`Delete ${name}?`}
        action="Delete"
        disabled={disabled}
        onConfirm={props.onDelete}
        onCancel={props.onCancel}
      />
    );
  }
  return (
    <div
      data-highlighted={props.isHighlighted}
      className={`flex items-center gap-1 rounded px-1 ${props.isHighlighted ? "bg-blue-100" : ""}`}
    >
      <button
        type="button"
        aria-current={props.isCurrent ? "true" : undefined}
        className={`flex min-w-0 flex-1 items-center gap-2 py-1 text-left text-sm ${props.isCurrent ? "font-bold" : ""}`}
        onClick={props.onPick}
      >
        <span className="truncate">{name}</span>
        {props.count > 0 && (
          <span
            title="Tickets that need you"
            className="rounded-full bg-slate-200 px-1.5 text-xs font-normal"
          >
            {props.count}
          </span>
        )}
      </button>
      {id !== DEFAULT_ID && (
        <>
          <button
            type="button"
            data-asks={`rename ${id}`}
            aria-label={`Rename ${name}`}
            className={BUTTON}
            disabled={disabled}
            onClick={() => props.onAsk("rename")}
          >
            Rename
          </button>
          <button
            type="button"
            data-asks={`delete ${id}`}
            aria-label={`Delete ${name}`}
            className={BUTTON}
            disabled={disabled}
            onClick={() => props.onAsk("delete")}
          >
            Delete
          </button>
        </>
      )}
    </div>
  );
}

/** Escape inside goes back to the list; the dialog stays open. */
function EscapeToCancel(props: { onCancel: () => void; children: ReactNode }) {
  return (
    // biome-ignore lint/a11y/noStaticElementInteractions: the key only adds Escape (cancel) to the controls inside
    <div
      onKeyDown={(ev) => {
        if (ev.key !== "Escape" || ev.nativeEvent.isComposing) return;
        ev.stopPropagation();
        props.onCancel();
      }}
    >
      {props.children}
    </div>
  );
}

function Confirm(props: {
  text: string;
  action: string;
  disabled: boolean;
  onConfirm: () => void;
  onCancel: () => void;
}) {
  const ref = useRef<HTMLDivElement>(null);
  useEffect(() => ref.current?.focus(), []);
  return (
    <EscapeToCancel onCancel={props.onCancel}>
      <div
        ref={ref}
        tabIndex={-1}
        className="flex flex-wrap items-center gap-2 text-sm"
      >
        <span>{props.text}</span>
        <button
          type="button"
          className={`${BUTTON} border-amber-600 text-amber-800`}
          disabled={props.disabled}
          onClick={props.onConfirm}
        >
          {props.action}
        </button>
        <button type="button" className={BUTTON} onClick={props.onCancel}>
          Cancel
        </button>
      </div>
    </EscapeToCancel>
  );
}

function NameForm(props: {
  label: string;
  action: string;
  initial: string;
  disabled: boolean;
  onSubmit: (name: string) => void;
  onCancel: () => void;
}) {
  const [name, setName] = useState(props.initial);
  const ref = useRef<HTMLInputElement>(null);
  useEffect(() => {
    ref.current?.focus();
    ref.current?.select();
  }, []);
  function submit(ev: FormEvent) {
    ev.preventDefault();
    if (!props.disabled && name.trim() !== "") props.onSubmit(name.trim());
  }
  return (
    <EscapeToCancel onCancel={props.onCancel}>
      <form className="flex items-center gap-2" onSubmit={submit}>
        <input
          ref={ref}
          type="text"
          autoComplete="off"
          aria-label={props.label}
          maxLength={MAX_NAME}
          className="min-w-0 flex-1 rounded border border-slate-300 px-2 py-0.5 text-sm"
          value={name}
          onChange={(ev) => setName(ev.target.value)}
        />
        <button
          type="submit"
          className={BUTTON}
          disabled={props.disabled || name.trim() === ""}
        >
          {props.action}
        </button>
        <button type="button" className={BUTTON} onClick={props.onCancel}>
          Cancel
        </button>
      </form>
    </EscapeToCancel>
  );
}
