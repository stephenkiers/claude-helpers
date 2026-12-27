import {
  type UseQueryResult,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { useCallback } from "react";
import { getSnapshot } from "./api";
import type { Snapshot } from "./types";

/** The command query family's key prefix (see useCommand and inflight.ts). */
export const COMMAND_KEY = "command";

/** Every query key the UI uses, built in one place so the tuples stay identical everywhere. */
export const qk = {
  snapshot: ["snapshot"],
  flow: (repo: string, flow: string) => ["flow", repo, flow],
  flowPrefix: (repo: string) => ["flow", repo],
  receipt: (repo: string, id: string) => ["receipt", repo, id],
  command: (repo: string, id: string) => ["command", repo, id],
  checkQueue: ["check-queue"],
  checkLimits: ["check-limits"],
  timeline: (repo: string, flow: string) => ["timeline", repo, flow],
  holdPreview: (repo: string, scope: string, target: string | number) =>
    ["hold-preview", repo, scope, target],
  mergeRecap: (repo: string, flow: string) => ["merge-recap", repo, flow],
  ref: (repo: string, target: string, number: number) =>
    ["ref", repo, target, number],
  flowLog: (repo: string, flow: string, name: string) =>
    ["flow-log", repo, flow, name],
  heldStop: (repo: string, issue: number) => ["held-stop", repo, issue],
  disk: (repo: string) => ["disk", repo],
  precedents: (repo: string) => ["precedents", repo],
};

/** How often the live snapshot is re-fetched, in ms. */
export const SNAPSHOT_POLL_MS = 5000;

/** The snapshot, fetched once and then kept until something invalidates it. */
export function useSnapshot(): UseQueryResult<Snapshot> {
  return useQuery({ queryKey: qk.snapshot, queryFn: getSnapshot });
}

/** The snapshot, re-fetched every SNAPSHOT_POLL_MS. */
export function useLiveSnapshot(): UseQueryResult<Snapshot> {
  return useQuery({
    queryKey: qk.snapshot,
    queryFn: getSnapshot,
    refetchInterval: SNAPSHOT_POLL_MS,
  });
}

/** Refresh the snapshot. The returned function is stable and resolves once the refetch has finished. */
export function useInvalidateSnapshot(): () => Promise<void> {
  const qc = useQueryClient();
  return useCallback(
    () => qc.invalidateQueries({ queryKey: qk.snapshot }),
    [qc],
  );
}
