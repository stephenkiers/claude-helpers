import { type FormEvent, useEffect, useRef, useState } from "react";
import {
  useDismissRepoColorFailure,
  usePendingRepoColor,
  useRepoColorFailure,
  useRepoControls,
} from "../mutations";
import { ErrorNotice } from "./ErrorNotice";
import { RepoPill } from "./RepoPill";
import {
  colorStyle,
  isHexColor,
  isRepoColor,
  parseHexInput,
  REPO_COLORS,
  type StoredColor,
} from "./repoColors";

const INVALID_HEX = "Enter a hex colour like #1a7f5c";
const btn = "rounded border border-slate-300 px-2 py-1 disabled:opacity-50";

/**
 * The colour picker for one repo: eight presets, No colour, and a Custom… hex input. `current` is the
 * server's value; while a save is in flight (from any picker for this repo) the pending colour is shown.
 */
export function RepoColorPicker(props: {
  repo: string;
  current: StoredColor | null;
  disabled?: boolean;
}) {
  const { repo, current, disabled = false } = props;
  const { color } = useRepoControls();
  const pending = usePendingRepoColor(repo);
  const failure = useRepoColorFailure(repo);
  const dismissRepoFailure = useDismissRepoColorFailure(repo);
  const shown: StoredColor | null =
    pending !== undefined ? pending.color : current;

  const colorRefs = useRef<(HTMLButtonElement | null)[]>([]);
  const inputRef = useRef<HTMLInputElement>(null);
  const [open, setOpen] = useState(false);
  const [draft, setDraft] = useState("");
  const [invalid, setInvalid] = useState<string | null>(null);

  useEffect(() => {
    if (open) inputRef.current?.focus();
  }, [open]);

  // Every save path goes through here. One save per repo is in flight at a time, so a pick made while
  // one is pending is ignored, and nothing is saved while the card is busy.
  function pick(value: StoredColor | null) {
    if (disabled || pending !== undefined) return;
    setInvalid(null);
    color.mutate({ repo, color: value });
  }

  // The tab stop is the shown preset, or the first swatch for null or a hex.
  const activeIndex = isRepoColor(shown) ? REPO_COLORS.indexOf(shown) : 0;
  const parsed = parseHexInput(draft);
  const saving = pending !== undefined;
  const serverError = failure?.message ?? null;

  function dismissFailure() {
    if (failure !== undefined) dismissRepoFailure();
  }

  function toggleCustom() {
    dismissFailure();
    if (open) {
      setOpen(false);
      setDraft("");
      setInvalid(null);
      return;
    }
    setDraft(isHexColor(shown) ? shown : "");
    setInvalid(null);
    setOpen(true);
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    if (saving || disabled) return;
    const value = parseHexInput(draft);
    if (value === null) {
      setInvalid(INVALID_HEX);
      return;
    }
    setInvalid(null);
    pick(value);
    // Apply turns disabled while the save runs, so keep focus on the input.
    inputRef.current?.focus();
  }

  return (
    <div data-testid={`repo-colour-picker-${repo}`} className="space-y-1">
      <div
        role="radiogroup"
        aria-label={`Colour for ${repo}`}
        className="flex items-center gap-1"
      >
        {REPO_COLORS.map((name, i) => (
          // biome-ignore lint/a11y/useSemanticElements: button with radio role for custom styling
          <button
            key={name}
            ref={(el) => {
              colorRefs.current[i] = el;
            }}
            type="button"
            role="radio"
            aria-checked={shown === name}
            aria-label={name}
            aria-disabled={disabled || saving}
            tabIndex={i === activeIndex ? 0 : -1}
            style={colorStyle(name)}
            className="h-6 w-6 rounded aria-disabled:opacity-50"
            onClick={() => pick(name)}
            onKeyDown={(e) => {
              let nextIndex = i;
              if (e.key === "ArrowRight" || e.key === "ArrowDown") {
                e.preventDefault();
                nextIndex = (i + 1) % REPO_COLORS.length;
              } else if (e.key === "ArrowLeft" || e.key === "ArrowUp") {
                e.preventDefault();
                nextIndex = (i - 1 + REPO_COLORS.length) % REPO_COLORS.length;
              }
              const nextColor = REPO_COLORS[nextIndex];
              if (nextIndex === i || nextColor === undefined) return;
              if (saving) return;
              if (disabled || isHexColor(shown)) {
                // Focus only: while the card is busy, or a save here would overwrite a typed colour
                // no swatch can restore.
                setTimeout(() => {
                  colorRefs.current[nextIndex]?.focus();
                });
                return;
              }
              pick(nextColor);
              setTimeout(() => {
                colorRefs.current[nextIndex]?.focus();
              });
            }}
          >
            {/* The check mark reads the server's value, not the pending one. */}
            {current === name ? "✓" : ""}
          </button>
        ))}
      </div>
      <button
        type="button"
        className={btn}
        disabled={disabled || saving || shown === null}
        onClick={() => {
          pick(null);
          // No colour turns disabled once it saves; move focus to the first swatch, which stays enabled.
          colorRefs.current[0]?.focus();
        }}
      >
        No colour
      </button>
      {isHexColor(shown) && (
        <span
          data-testid={`repo-colour-custom-${repo}`}
          className="ml-1 inline-block rounded px-1.5 text-xs font-medium"
          style={colorStyle(shown)}
        >
          {shown}
          {current === shown ? " ✓" : ""}
        </span>
      )}
      <button
        type="button"
        className={btn}
        aria-expanded={open}
        onClick={toggleCustom}
      >
        Custom…
      </button>
      {open && (
        <form onSubmit={submit} className="flex flex-wrap items-center gap-2">
          <input
            ref={inputRef}
            type="text"
            aria-label={`Hex colour for ${repo}`}
            className="w-28 rounded border border-slate-300 px-2 py-1 text-sm"
            value={draft}
            onChange={(e) => {
              dismissFailure();
              setDraft(e.target.value);
              setInvalid(null);
            }}
          />
          {parsed !== null && <RepoPill repo={repo} color={parsed} />}
          <button type="submit" className={btn} disabled={saving || disabled}>
            {saving ? "Saving…" : "Apply"}
          </button>
        </form>
      )}
      {invalid !== null ? (
        <p role="alert" className="text-sm text-red-700">
          {invalid}
        </p>
      ) : serverError !== null ? (
        <ErrorNotice
          message={serverError}
          doing="Saving a repo's colour"
          place={{ kind: "home", file: "view.json" }}
          dismiss={{ kind: "reset", run: dismissFailure }}
        />
      ) : null}
    </div>
  );
}
