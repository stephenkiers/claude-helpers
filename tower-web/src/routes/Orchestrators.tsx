import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { type FormEvent, useEffect, useRef, useState } from "react";
import {
  controlOrchestrator,
  getSnapshot,
  postCommand,
  registerRepo,
  removeRepo,
  setRepoShown,
  setView,
} from "../api";
import { OrchestratorControl } from "../components/OrchestratorControl";
import { REPO_COLORS, type RepoColor } from "../components/repoColors";
import { formatDuration } from "../time";
import {
  type CommandRecord,
  isReadable,
  type OrchestratorState,
  type Snapshot,
} from "../types";

/** Live flows: readable flows still in progress (running, waiting on a human, or at the merge gate). */
const LIVE_STATUSES = new Set(["running", "waiting_human", "merge_gate"]);
/** Open commands: not yet finished. Every other status is final. */
const OPEN_COMMAND_STATUSES = new Set(["pending", "running"]);

function liveFlowCount(snap: Snapshot, repo: string): number {
  return (snap.flows[repo] ?? []).filter(
    (f) => isReadable(f) && LIVE_STATUSES.has(f.status),
  ).length;
}

function openCommandCount(records: CommandRecord[] | undefined): number {
  return (records ?? []).filter((c) => OPEN_COMMAND_STATUSES.has(c.status))
    .length;
}

function ago(iso: string | null): string {
  if (!iso) return "never";
  const ms = Date.parse(iso);
  if (Number.isNaN(ms)) return iso;
  return `${formatDuration((Date.now() - ms) / 1000)} ago`;
}

function stateLabel(state: OrchestratorState | undefined): string {
  const err = state?.last_error ? " (with an error)" : "";
  if (state?.alive) return `running${err}`;
  return state?.last_error ? "errored" : "stopped";
}

function Card(props: {
  repo: string;
  snap: Snapshot;
  refresh: () => void;
  onRemoved: (message: string) => void;
}) {
  const { repo, snap, refresh, onRemoved } = props;
  const state = snap.orchestrators?.[repo];
  const paused = snap.paused?.[repo] === true;
  const shown = snap.view.repos[repo]?.shown !== false;
  const alive = state?.alive === true;
  const serverRoot = state?.repo_root ?? state?.suggested_root ?? "";
  const [path, setPath] = useState(serverRoot);
  const current = snap.repo_meta?.[repo]?.color ?? null;
  const [picked, setPicked] = useState<RepoColor | null | undefined>(undefined);
  const colorRefs = useRef<(HTMLButtonElement | null)[]>([]);

  const control = useMutation({
    mutationFn: (action: "start" | "stop") => controlOrchestrator(repo, action),
    onSuccess: refresh,
  });
  const save = useMutation({
    mutationFn: () => registerRepo(repo, path.trim()),
    onSuccess: refresh,
  });
  const pause = useMutation({
    mutationFn: () => postCommand(repo, "pause", { paused: !paused }),
    onSuccess: refresh,
  });
  const view = useMutation({
    mutationFn: () => setRepoShown(repo, !shown),
    onSuccess: refresh,
  });
  const colour = useMutation({
    mutationFn: (c: RepoColor | null) => setView(repo, { color: c }),
    onSuccess: refresh,
    onError: () => setPicked(undefined),
  });
  // One colour POST at a time: overlapping POSTs could commit out of order on the threaded server,
  // and an older request's error would clear a newer pick. A pick made while one is in flight is ignored.
  function pickColour(c: RepoColor | null) {
    if (colour.isPending) return;
    setPicked(c);
    colour.mutate(c);
  }

  useEffect(() => {
    if (current === picked) {
      setPicked(undefined);
    }
  }, [current, picked]);

  const shownValue = picked !== undefined ? picked : current;

  const [confirming, setConfirming] = useState(false);
  const remove = useMutation({
    mutationFn: () => removeRepo(repo),
    onSuccess: (done) => {
      onRemoved(`Removed ${repo}. Its files are in ${done.moved_to}`);
      refresh();
    },
    onSettled: () => setConfirming(false),
  });
  // An unreadable flow counts: it might be live, and the server refuses it too.
  const idle =
    !alive &&
    liveFlowCount(snap, repo) === 0 &&
    (snap.flows[repo] ?? []).every(isReadable) &&
    openCommandCount(snap.commands?.[repo]) === 0;
  const records = (snap.flows[repo] ?? []).length;
  const queued = (snap.tickets?.[repo] ?? []).length;

  const busy =
    remove.isPending ||
    control.isPending ||
    save.isPending ||
    pause.isPending ||
    view.isPending ||
    colour.isPending;
  const errors = [control, save, pause, view, colour, remove]
    .filter((m) => m.isError)
    .map((m) => (m.error as Error).message);
  const btn = "rounded border border-slate-300 px-2 py-1 disabled:opacity-50";
  return (
    <section
      id={repo}
      data-testid={`orchestrator-card-${repo}`}
      className="w-80 shrink-0 space-y-3 rounded border border-slate-300 p-3"
    >
      <h3 className="text-base font-semibold">{repo}</h3>
      <dl className="space-y-1 text-sm">
        <div>
          <dt className="inline text-slate-500">State: </dt>
          <dd className="inline" data-testid={`orchestrator-state-${repo}`}>
            {stateLabel(state)}
          </dd>
          {paused && (
            <span className="ml-2 rounded bg-amber-200 px-1">paused</span>
          )}
        </div>
        <div>
          <dt className="inline text-slate-500">Last tick: </dt>
          <dd className="inline">{ago(state?.last_tick ?? null)}</dd>
        </div>
        {state?.last_error && (
          <div className="text-red-700">Last error: {state.last_error}</div>
        )}
        <div data-testid={`orchestrator-counts-${repo}`}>
          {liveFlowCount(snap, repo)} live flows,{" "}
          {openCommandCount(snap.commands?.[repo])} open commands
        </div>
      </dl>
      <div className="space-y-1">
        <label className="block text-xs">
          Checkout path for {repo}
          <input
            type="text"
            className="mt-1 w-full rounded border border-slate-300 px-2 py-1 text-sm disabled:bg-slate-100"
            value={path}
            disabled={alive}
            onChange={(e) => setPath(e.target.value)}
          />
        </label>
        {alive && (
          <p className="text-xs text-slate-500">
            Stop the orchestrator first to change its path
          </p>
        )}
        {state?.root_exists === false && (
          <p className="text-xs text-amber-700">Directory does not exist</p>
        )}
        <button
          type="button"
          className={btn}
          disabled={alive || busy || path.trim() === ""}
          onClick={() => save.mutate()}
        >
          Save path for {repo}
        </button>
      </div>
      <div className="flex flex-wrap gap-2 text-sm">
        <OrchestratorControl
          bare
          repo={repo}
          state={state}
          busy={busy}
          onControl={(action) => control.mutate(action)}
        />
        <button
          type="button"
          className={btn}
          disabled={busy || !alive}
          title={alive ? undefined : "No orchestrator is running for this repo"}
          onClick={() => pause.mutate()}
        >
          {paused ? "Resume" : "Pause"} launches for {repo}
        </button>
        <button
          type="button"
          className={btn}
          disabled={busy}
          onClick={() => view.mutate()}
        >
          {shown ? "Hide" : "Show"} {repo}
        </button>
      </div>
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
            aria-checked={shownValue === name}
            aria-label={name}
            tabIndex={
              shownValue === name || (shownValue === null && i === 0) ? 0 : -1
            }
            style={{
              backgroundColor: `var(--repo-${name}-bg)`,
              border: `1px solid var(--repo-${name}-fg)`,
              color: `var(--repo-${name}-fg)`,
            }}
            className="h-6 w-6 rounded"
            onClick={() => pickColour(name)}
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
              if (nextIndex !== i && nextColor !== undefined) {
                if (colour.isPending) return;
                pickColour(nextColor);
                setTimeout(() => {
                  colorRefs.current[nextIndex]?.focus();
                });
              }
            }}
          >
            {/* R6: the check mark reads the server's validated repo_meta colour. */}
            {current === name ? "✓" : ""}
          </button>
        ))}
      </div>
      <button
        type="button"
        className={btn}
        disabled={busy || shownValue === null}
        onClick={() => pickColour(null)}
      >
        No colour
      </button>
      <div className="space-y-1 border-t border-slate-200 pt-2 text-sm">
        {confirming && idle ? (
          <>
            <p className="text-xs text-amber-700">
              {repo} has {records} flow records and {queued} tickets. They are
              moved aside, not deleted.
            </p>
            <div className="flex gap-2">
              <button
                type="button"
                className={`${btn} text-red-700`}
                disabled={busy}
                onClick={() => remove.mutate()}
              >
                Confirm removing {repo}
              </button>
              <button
                type="button"
                className={btn}
                onClick={() => setConfirming(false)}
              >
                Cancel
              </button>
            </div>
          </>
        ) : (
          <button
            type="button"
            className={btn}
            disabled={busy || !idle}
            title={
              idle
                ? undefined
                : "Needs a stopped orchestrator, no live or unreadable flows and no open commands"
            }
            onClick={() => setConfirming(true)}
          >
            Remove {repo}
          </button>
        )}
      </div>
      {errors.map((e) => (
        <p key={e} role="alert" className="text-sm text-red-700">
          {e}
        </p>
      ))}
    </section>
  );
}

function AddRepo(props: { refresh: () => void }) {
  const [name, setName] = useState("");
  const [path, setPath] = useState("");
  const [clientError, setClientError] = useState<string | null>(null);
  const add = useMutation({
    mutationFn: () => registerRepo(name.trim(), path.trim()),
    onSuccess: () => {
      setName("");
      setPath("");
      props.refresh();
    },
  });
  const submit = (e: FormEvent) => {
    e.preventDefault();
    if (name.trim() === "" || path.trim() === "") {
      setClientError("Both a repo name and a checkout path are required");
      return;
    }
    setClientError(null);
    add.mutate();
  };
  const input = "mt-1 w-full rounded border border-slate-300 px-2 py-1 text-sm";
  return (
    <form
      data-testid="add-repo"
      onSubmit={submit}
      className="w-80 shrink-0 space-y-2 rounded border border-dashed border-slate-400 p-3"
    >
      <h3 className="text-base font-semibold">Add repo</h3>
      <label className="block text-xs">
        Repo name
        <input
          type="text"
          className={input}
          value={name}
          onChange={(e) => setName(e.target.value)}
        />
      </label>
      <label className="block text-xs">
        Checkout path
        <input
          type="text"
          className={input}
          value={path}
          onChange={(e) => setPath(e.target.value)}
        />
      </label>
      <button
        type="submit"
        className="rounded border border-slate-300 px-2 py-1 disabled:opacity-50"
        disabled={add.isPending}
      >
        Add repo
      </button>
      {(clientError ?? (add.isError ? add.error.message : null)) && (
        <p role="alert" className="text-sm text-red-700">
          {clientError ?? add.error?.message}
        </p>
      )}
    </form>
  );
}

/** Manage orchestrators page, reached from the gear in the top bar. One card per repo, side by side. */
export function Orchestrators() {
  const qc = useQueryClient();
  const snap = useQuery({
    queryKey: ["snapshot"],
    queryFn: getSnapshot,
    refetchInterval: 5000,
  });
  const refresh = () => qc.invalidateQueries({ queryKey: ["snapshot"] });
  const [removed, setRemoved] = useState<string | null>(null);
  const data = snap.data;
  // The router does not scroll to client-rendered content, so do it once the cards exist.
  const hash = typeof window === "undefined" ? "" : window.location.hash;
  const loaded = data !== undefined;
  useEffect(() => {
    if (!loaded || hash.length < 2) return;
    document
      .getElementById(decodeURIComponent(hash.slice(1)))
      ?.scrollIntoView?.({ block: "nearest", inline: "start" });
  }, [loaded, hash]);
  if (!data)
    return (
      <div className="space-y-4">
        <h2 className="text-lg font-semibold">Orchestrators</h2>
        <p className="text-slate-500">Loading.</p>
      </div>
    );
  const first = data.repos[0];
  const blocked =
    first !== undefined && data.orchestrators?.[first]?.controllable !== true;
  return (
    <div className="space-y-4">
      <h2 className="text-lg font-semibold">Orchestrators</h2>
      {blocked && (
        <div
          role="status"
          data-testid="not-controllable-banner"
          className="space-y-1 rounded bg-amber-100 px-3 py-2 text-sm"
        >
          <p>
            This Tower was started without start/stop support, so it cannot
            start repos from this page. Stop it and run, from your
            claude-helpers checkout:
          </p>
          {data.repos.map((repo) => {
            const st = data.orchestrators?.[repo];
            const root =
              st?.repo_root ??
              st?.suggested_root ??
              "<path to the repo checkout>";
            return (
              <code key={repo} className="block break-all">
                python3 -m scripts.tower up --live --repo {repo} --repo-root{" "}
                {root}
              </code>
            );
          })}
        </div>
      )}
      {removed && (
        <p role="status" className="break-all text-sm">
          {removed}
        </p>
      )}
      <div className="flex gap-4 overflow-x-auto pb-2">
        {data.repos.map((repo) => (
          <Card
            key={repo}
            repo={repo}
            snap={data}
            refresh={refresh}
            onRemoved={setRemoved}
          />
        ))}
        <AddRepo refresh={refresh} />
      </div>
    </div>
  );
}
