import {
  type QueryClient,
  useMutation,
  useMutationState,
  useQueryClient,
} from "@tanstack/react-query";
import {
  controlOrchestrator,
  postCommand,
  removeRepo,
  setRepoShown,
  setView,
} from "./api";
import { useInvalidateSnapshot } from "./queries";
import type { CommandRecord, Priority } from "./types";
import { useCommand } from "./useCommand";
import type { StoredColor } from "./components/repoColors";

/**
 * The per-repo controls on the orchestrator and top-bar UI. Every mutation carries its repo in the
 * variables and refreshes the snapshot on success. Per-caller effects go in the mutate options.
 */
export function useRepoControls() {
  const invalidate = useInvalidateSnapshot();
  const queryClient = useQueryClient();
  const control = useMutation({
    mutationFn: (v: {
      repo: string;
      action: "start" | "stop";
      root?: string;
    }) => controlOrchestrator(v.repo, v.action, v.root),
    onSuccess: () => invalidate(),
  });
  const pause = useMutation({
    mutationFn: (v: { repo: string; paused: boolean }) =>
      postCommand(v.repo, "pause", { paused: v.paused }),
    onSuccess: () => invalidate(),
  });
  const shown = useMutation({
    mutationFn: (v: { repo: string; shown: boolean }) =>
      setRepoShown(v.repo, v.shown),
    onSuccess: () => invalidate(),
  });
  const color = useMutation({
    mutationKey: ["repo-color"],
    mutationFn: (v: { repo: string; color: StoredColor | null }) =>
      setView(v.repo, { color: v.color }),
    // The new save is already pending here, so it is kept; older settled saves for the repo go.
    onMutate: (v) => clearSettledRepoColorSaves(queryClient, v.repo),
    onSuccess: () => invalidate(),
  });
  const remove = useMutation({
    mutationFn: (v: { repo: string }) => removeRepo(v.repo),
    onSuccess: () => invalidate(),
  });
  return { control, pause, shown, color, remove };
}

/**
 * The colour save in flight for one repo, from any picker. The mutation stays pending until the snapshot
 * refetch ends, so the pending value hands over to the server value without a flash.
 */
export function usePendingRepoColor(
  repo: string,
): { color: StoredColor | null } | undefined {
  const matches = useMutationState({
    filters: { mutationKey: ["repo-color"], status: "pending" },
    select: (m) =>
      m.state.variables as { repo: string; color: StoredColor | null },
  });
  const mine = matches.filter((v) => v.repo === repo);
  const last = mine[mine.length - 1];
  return last ? { color: last.color } : undefined;
}

/** Removes every settled (not pending) colour save for one repo from the mutation cache. Pending saves stay. */
function clearSettledRepoColorSaves(queryClient: QueryClient, repo: string) {
  const cache = queryClient.getMutationCache();
  for (const m of cache.findAll({ mutationKey: ["repo-color"] })) {
    const v = m.state.variables as { repo: string } | undefined;
    if (m.state.status !== "pending" && v?.repo === repo) cache.remove(m);
  }
}

/**
 * The latest colour save for one repo, if it failed. Read from the mutation cache, so a failure still shows
 * after the picker that made the save has unmounted. A later save for the repo, from any picker, clears it.
 */
export function useRepoColorFailure(
  repo: string,
): { id: number; message: string } | undefined {
  const saves = useMutationState({
    filters: { mutationKey: ["repo-color"] },
    select: (m) => ({
      id: m.mutationId,
      repo: (m.state.variables as { repo: string } | undefined)?.repo,
      status: m.state.status,
      error: m.state.error,
    }),
  });
  const mine = saves.filter((s) => s.repo === repo);
  const last = mine[mine.length - 1];
  if (!last || last.status !== "error") return undefined;
  const err = last.error;
  return {
    id: last.id,
    message: err instanceof Error ? err.message : "The colour could not be saved",
  };
}

/** Dismisses the shown save failure for one repo by clearing its settled saves from the cache. */
export function useDismissRepoColorFailure(repo: string): () => void {
  const queryClient = useQueryClient();
  return () => clearSettledRepoColorSaves(queryClient, repo);
}

/** Sends set_priority for one ticket; wraps useCommand so the caller keeps its send state. */
export function usePriorityMutation(options: {
  onSettled?: (record: CommandRecord) => void;
} = {}) {
  const cmd = useCommand("", options);
  return {
    ...cmd,
    setPriority(repo: string, issue: number, priority: Priority) {
      cmd.send(
        { kind: "set_priority", payload: { issue, priority } },
        repo,
      );
    },
  };
}
