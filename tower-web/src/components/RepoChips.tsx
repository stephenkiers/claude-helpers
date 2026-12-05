import { useEffect, useRef } from "react";
import type { OrchestratorState } from "../types";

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

/**
 * One compact row of repo chips. Each chip opens a small menu holding everything per repo:
 * whether it shows on Needs you and the Board, whether new launches are paused, and the
 * orchestrator's health. Many repos stay one wrapped line instead of one block of controls each.
 */
export function RepoChips(props: {
  repos: string[];
  view: { repos: Record<string, { shown?: boolean }> };
  paused: Record<string, boolean>;
  orchestrators?: Record<string, OrchestratorState>;
  onToggleShown: (repo: string, shown: boolean) => void;
  onTogglePause: (repo: string, paused: boolean) => void;
}) {
  const { repos, view, paused, orchestrators, onToggleShown, onTogglePause } =
    props;
  const root = useRef<HTMLDivElement>(null);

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
      if (e.key === "Escape") close(null);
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
        const note = orchestratorNote(orchestrators?.[repo]);
        return (
          <details key={repo} className="relative">
            <summary
              className={`flex cursor-pointer list-none items-center gap-2 rounded-full border border-slate-300 px-3 py-1 text-sm ${
                shown ? "" : "text-slate-500 line-through"
              }`}
              title={note ?? undefined}
            >
              <span
                aria-hidden="true"
                className={`inline-block h-2 w-2 rounded-full ${
                  note ? "bg-amber-500" : "bg-green-500"
                }`}
              />
              <span>{repo}</span>
              {isPaused && (
                <span className="text-xs text-slate-500 no-underline">
                  paused
                </span>
              )}
              <span aria-hidden="true" className="text-xs text-slate-500">
                ▾
              </span>
            </summary>
            <div className="absolute left-0 z-10 mt-1 w-72 space-y-2 rounded border border-slate-300 bg-white p-2 text-sm text-slate-900 shadow dark:bg-slate-900 dark:text-slate-100">
              <button
                type="button"
                className="block w-full rounded px-2 py-1 text-left hover:bg-slate-100 dark:hover:bg-slate-800"
                title="Hidden repos are left off the Board and Needs you, except urgent items"
                onClick={() => onToggleShown(repo, !shown)}
              >
                {shown
                  ? `Hide ${repo} from Needs you`
                  : `Show ${repo} in Needs you`}
              </button>
              <button
                type="button"
                className="block w-full rounded px-2 py-1 text-left hover:bg-slate-100 dark:hover:bg-slate-800"
                title="Running flows continue; pausing only stops new launches"
                onClick={() => onTogglePause(repo, !isPaused)}
              >
                {isPaused
                  ? `Resume launches for ${repo}`
                  : `Pause new launches for ${repo}`}
              </button>
              {note && (
                <p className="px-2 text-xs text-slate-500">
                  {note}. See the notice on Needs you for how to start it.
                </p>
              )}
            </div>
          </details>
        );
      })}
    </div>
  );
}
