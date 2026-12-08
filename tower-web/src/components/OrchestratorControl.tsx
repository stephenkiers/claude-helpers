import { useState } from "react";
import type { OrchestratorState } from "../types";

export type ControlAction = (
  action: "start" | "stop",
  repoRoot?: string,
) => void;

/**
 * Start or stop one repo's orchestrator from the page. A repo Tower has not run before asks for its
 * checkout path once (prefilled with a guess); after that it is remembered and Start is one click.
 */
export function OrchestratorControl(props: {
  repo: string;
  state: OrchestratorState | undefined;
  onControl: ControlAction;
  busy?: boolean;
  /**
   * Manage-page mode: the page owns the path editor and the not-controllable banner, so this
   * renders only Start/Stop. Start stays disabled until a path is saved and while this Tower
   * cannot start repos.
   */
  bare?: boolean;
}) {
  const { repo, state, onControl, busy, bare } = props;
  const known = state?.repo_root ?? null;
  const [root, setRoot] = useState(state?.suggested_root ?? "");
  if (!state) return null;
  if (bare) {
    const button =
      "rounded border border-slate-300 px-2 py-1 disabled:opacity-50";
    if (state.alive) {
      return (
        <button
          type="button"
          className={button}
          disabled={busy || state.controllable !== true}
          onClick={() => onControl("stop")}
        >
          Stop orchestrator for {repo}
        </button>
      );
    }
    const why =
      state.controllable !== true
        ? "This Tower cannot start repos; see the banner"
        : known === null
          ? "Save a checkout path first"
          : undefined;
    return (
      <button
        type="button"
        className={button}
        title={why}
        disabled={busy || why !== undefined}
        onClick={() => onControl("start")}
      >
        Start orchestrator for {repo}
      </button>
    );
  }
  if (state.controllable !== true) {
    // An older Tower process (or one without a supervisor) cannot start anything from the page.
    const root = known ?? state.suggested_root ?? "<path to the repo checkout>";
    return (
      <p className="px-2 text-xs text-slate-500">
        This Tower was started without start/stop support, so it cannot start{" "}
        {repo} from the page. Stop it and run{" "}
        <code className="break-all">
          python3 -m scripts.tower up --live --repo {repo} --repo-root {root}
        </code>{" "}
        from your claude-helpers checkout. Repos it has run before restart on
        their own after that, and this page can start the rest.
      </p>
    );
  }
  const button =
    "rounded border border-slate-300 px-2 py-1 disabled:opacity-50";
  if (state.alive) {
    return (
      <button
        type="button"
        className={`${button} block w-full text-left`}
        disabled={busy}
        onClick={() => onControl("stop")}
      >
        Stop orchestrator for {repo}
      </button>
    );
  }
  return (
    <div className="space-y-1">
      {known === null && (
        <label className="block text-xs">
          Checkout path for {repo}
          <input
            type="text"
            className="mt-1 w-full rounded border border-slate-300 px-2 py-1 text-sm"
            value={root}
            onChange={(e) => setRoot(e.target.value)}
          />
        </label>
      )}
      <button
        type="button"
        className={`${button} block w-full text-left`}
        disabled={busy || (known === null && root.trim() === "")}
        onClick={() =>
          onControl("start", known === null ? root.trim() : undefined)
        }
      >
        Start orchestrator for {repo}
      </button>
    </div>
  );
}
