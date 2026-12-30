import { Link } from "@tanstack/react-router";
import { useEffect, useRef, useState } from "react";
import { tickError } from "../embeddedErrors";
import type { Hold, OrchestratorState, Snapshot } from "../types";
import { ErrorNotice } from "./ErrorNotice";
import { HoldControl } from "./HoldControl";
import { hasControlProblem } from "./OrchestratorNotice";
import { RepoColorPicker } from "./RepoColorPicker";
import { colorStyle } from "./repoColors";

/** Orchestrator health for one repo as a short phrase, or null when it is healthy or unknown. */
function orchestratorNote(state: OrchestratorState | undefined): string | null {
  if (!state) return null;
  if (!state.alive) {
    return state.last_error
      ? `orchestrator not running (last error: ${state.last_error})`
      : "orchestrator not running";
  }
  return state.last_error ? `orchestrator error: ${state.last_error}` : null;
}

/** An eye when this window shows the repo, the same eye crossed out when it is hidden. */
function Eye(props: { shown: boolean }) {
  return (
    <svg
      aria-hidden="true"
      viewBox="0 0 24 24"
      className="h-4 w-4 shrink-0"
      fill="none"
      stroke="currentColor"
      strokeWidth="2"
      strokeLinecap="round"
      strokeLinejoin="round"
    >
      <path d="M2 12s3.5-7 10-7 10 7 10 7-3.5 7-10 7S2 12 2 12z" />
      <circle cx="12" cy="12" r="3" />
      {!props.shown && <path d="M3 3l18 18" />}
    </svg>
  );
}

/**
 * One compact row of repo chips. Each chip opens a small menu holding everything per repo:
 * whether this window shows it, whether new launches are paused, and the
 * orchestrator's health, and the repo's colour. Many repos stay one wrapped line instead of one block of controls each.
 */
export function RepoChips(props: {
  repos: string[];
  view: { repos: Record<string, { shown?: boolean }> };
  paused: Record<string, boolean>;
  orchestrators?: Record<string, OrchestratorState>;
  onToggleShown: (repo: string, shown: boolean) => void;
  /** Show this repo and hide every other one; omitted leaves the menu item out. */
  onOnlyShow?: (repo: string) => void;
  /** Show every repo; its button appears only while some repo is hidden. */
  onShowAll?: () => void;
  onTogglePause: (repo: string, paused: boolean) => void;
  /** Start or stop a repo's orchestrator; omitted when the page cannot. */
  onControl?: (repo: string, action: "start" | "stop") => void;
  /** Holds in place, by repo; the chip reads the whole-repo hold from it. Omitted reads as none. */
  holds?: Record<string, Hold[]>;
  /** Server-validated repo metadata; the chip reads each repo's colour from `color` here, never from the view. */
  repoMeta?: Snapshot["repo_meta"];
  /** How many tickets need the human, by repo. Nothing is drawn at zero. */
  needsCounts?: Record<string, number>;
}) {
  const {
    repos,
    view,
    paused,
    orchestrators,
    onToggleShown,
    onOnlyShow,
    onShowAll,
    onTogglePause,
    onControl,
    holds,
    repoMeta,
    needsCounts,
  } = props;
  const root = useRef<HTMLDivElement>(null);
  // Which repo menus are open, keyed by repo. Set only from each menu's onToggle.
  const [openMenus, setOpenMenus] = useState<Record<string, boolean>>({});

  // Clicking outside, or pressing Escape, folds any open repo menu.
  useEffect(() => {
    const close = (except: EventTarget | null) => {
      root.current?.querySelectorAll("details[open]").forEach((d) => {
        if (!(except instanceof Node) || !d.contains(except)) {
          d.removeAttribute("open");
        }
      });
    };
    const onClick = (e: MouseEvent) => close(e.target);
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") {
        // Return focus to the chip of any menu that holds focus before folding it.
        const active = document.activeElement;
        root.current?.querySelectorAll("details[open]").forEach((d) => {
          if (active && d.contains(active)) {
            d.querySelector("summary")?.focus();
          }
        });
        close(null);
      }
    };
    document.addEventListener("click", onClick);
    document.addEventListener("keydown", onKey);
    return () => {
      document.removeEventListener("click", onClick);
      document.removeEventListener("keydown", onKey);
    };
  }, []);

  return (
    <div ref={root} className="flex flex-wrap gap-2">
      {repos.map((repo) => {
        const shown = view.repos[repo]?.shown !== false;
        const isPaused = paused[repo] === true;
        const orch = orchestrators?.[repo];
        const note = orchestratorNote(orch);
        // A bad control.json means Tower cannot tell whether the repo is paused, so Pause/Resume is disabled.
        const brokenControl = hasControlProblem(orch);
        const problem = tickError(repo, orch);
        const waiting = needsCounts?.[repo] ?? 0;
        const waitingText = `${waiting} ${waiting === 1 ? "ticket needs" : "tickets need"} you in this ${shown ? "" : "hidden "}repo`;
        const colour = repoMeta?.[repo]?.color ?? null;
        return (
          <div
            key={repo}
            className="relative flex items-center rounded-full border border-slate-300"
          >
            <button
              type="button"
              aria-label={shown ? `Hide ${repo}` : `Show ${repo}`}
              aria-pressed={shown}
              title={
                shown
                  ? `Hide ${repo} in this window`
                  : `Show ${repo} in this window`
              }
              className={`rounded-l-full py-1 pl-3 pr-1 ${shown ? "" : "text-slate-500"}`}
              onClick={() => onToggleShown(repo, !shown)}
            >
              <Eye shown={shown} />
            </button>
            <details
              className="relative"
              onToggle={(e) => {
                const isOpen = e.currentTarget.open;
                setOpenMenus((m) => ({ ...m, [repo]: isOpen }));
              }}
            >
              <summary
                className={`flex cursor-pointer list-none items-center gap-2 rounded-r-full py-1 pl-1 pr-3 text-sm ${
                  shown ? "" : "text-slate-500"
                }`}
                title={note ?? undefined}
              >
                <span
                  aria-hidden="true"
                  className={`inline-block h-2 w-2 rounded-full ${
                    note ? "bg-amber-500" : "bg-green-500"
                  }`}
                />
                <span
                  data-testid={`repo-chip-name-${repo}`}
                  className={
                    colour
                      ? `rounded px-1.5${shown ? "" : " opacity-50"}`
                      : undefined
                  }
                  style={colour ? colorStyle(colour) : undefined}
                >
                  {repo}
                </span>
                {waiting > 0 && (
                  <span
                    data-testid={`hidden-count-${repo}`}
                    title={waitingText}
                    className="rounded-full border border-slate-400 px-1.5 text-xs font-medium text-slate-700"
                  >
                    <span aria-hidden="true">{waiting}</span>
                    <span className="sr-only">{waitingText}</span>
                  </span>
                )}
                {isPaused && (
                  <span className="text-xs text-slate-500">paused</span>
                )}
                <span aria-hidden="true" className="text-xs text-slate-500">
                  ▾
                </span>
              </summary>
              <div className="absolute left-0 z-10 mt-1 w-72 space-y-2 rounded border border-slate-300 bg-white p-2 text-sm text-slate-700 shadow">
                <button
                  type="button"
                  className="block w-full rounded px-2 py-1 text-left hover:bg-slate-100"
                  title="Hidden repos are left off every tab in this window (Needs you, Board, Precedents, Monitor's Disk, Running and Lineup)"
                  onClick={() => onToggleShown(repo, !shown)}
                >
                  {shown
                    ? `Hide ${repo} in this window`
                    : `Show ${repo} in this window`}
                </button>
                {onOnlyShow && (
                  <button
                    type="button"
                    className="block w-full rounded px-2 py-1 text-left hover:bg-slate-100"
                    onClick={(e) => {
                      onOnlyShow(repo);
                      const menu = e.currentTarget.closest("details");
                      menu?.removeAttribute("open");
                      menu?.querySelector("summary")?.focus();
                    }}
                  >
                    Only show {repo}
                  </button>
                )}
                <button
                  type="button"
                  className="block w-full rounded px-2 py-1 text-left hover:bg-slate-100 disabled:opacity-50 disabled:hover:bg-transparent"
                  title={
                    brokenControl
                      ? (orch?.last_error ?? undefined)
                      : "Running flows continue; pausing only stops new launches"
                  }
                  disabled={brokenControl}
                  onClick={() => onTogglePause(repo, !isPaused)}
                >
                  {isPaused
                    ? `Resume launches for ${repo}`
                    : `Pause new launches for ${repo}`}
                </button>
                {brokenControl && problem && (
                  <div className="px-2">
                    <ErrorNotice
                      message={problem.message}
                      doing="Looking at a repo's menu"
                      place={{ kind: "repo", repo }}
                      dismiss={{ kind: "hide", id: problem.id }}
                      blocked="Pausing is off until the file is fixed."
                    />
                  </div>
                )}
                <div className="flex flex-wrap items-center gap-2 px-2 py-1">
                  <span className="font-medium">Hold all flows</span>
                  <HoldControl
                    repo={repo}
                    scope="repo"
                    target={null}
                    held={holds?.[repo]?.find((h) => h.scope === "repo")}
                  />
                </div>
                {openMenus[repo] && (
                  <div className="space-y-1 px-2 py-1">
                    <span className="block font-medium">Colour</span>
                    <RepoColorPicker repo={repo} current={colour} />
                  </div>
                )}
                {onControl && orch?.repo_root && orch.controllable === true && (
                  <button
                    type="button"
                    className="block w-full rounded px-2 py-1 text-left hover:bg-slate-100"
                    onClick={() =>
                      onControl(repo, orch.alive ? "stop" : "start")
                    }
                  >
                    {orch.alive
                      ? `Stop orchestrator for ${repo}`
                      : `Start orchestrator for ${repo}`}
                  </button>
                )}
                <Link
                  to="/orchestrators"
                  hash={repo}
                  className="block w-full rounded px-2 py-1 text-left hover:bg-slate-100"
                  onClick={() =>
                    root.current
                      ?.querySelectorAll("details[open]")
                      .forEach((d) => {
                        d.removeAttribute("open");
                      })
                  }
                >
                  Open {repo} orchestrator
                </Link>
              </div>
            </details>
          </div>
        );
      })}
      {onShowAll && repos.some((r) => view.repos[r]?.shown === false) && (
        <button
          type="button"
          className="rounded-full border border-slate-300 px-3 py-1 text-sm hover:bg-slate-100"
          onClick={onShowAll}
        >
          Show all
        </button>
      )}
    </div>
  );
}
