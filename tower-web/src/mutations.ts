import { useMutation } from "@tanstack/react-query";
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
import type { RepoColor } from "./components/repoColors";

/**
 * The per-repo controls on the orchestrator and top-bar UI. Every mutation carries its repo in the
 * variables and refreshes the snapshot on success. Per-caller effects go in the mutate options.
 */
export function useRepoControls() {
  const invalidate = useInvalidateSnapshot();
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
    mutationFn: (v: { repo: string; color: RepoColor | null }) =>
      setView(v.repo, { color: v.color }),
    onSuccess: () => invalidate(),
  });
  const remove = useMutation({
    mutationFn: (v: { repo: string }) => removeRepo(v.repo),
    onSuccess: () => invalidate(),
  });
  return { control, pause, shown, color, remove };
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
