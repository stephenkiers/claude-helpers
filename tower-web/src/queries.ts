import {
  replaceEqualDeep,
  type UseQueryResult,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import { useCallback } from "react";
import {
  getCheckLimits,
  getCheckQueue,
  getCommand,
  getDisk,
  getFlow,
  getFlowLog,
  getMergeRecap,
  getPrecedents,
  getReceipt,
  getRef,
  getSnapshot,
  getTimeline,
  getViews,
  holdPreview,
  postViews,
} from "./api";
import type {
  CheckLimit,
  HoldScope,
  LineupTicket,
  Receipt,
  Snapshot,
  ViewsRequest,
  ViewsResponse,
} from "./types";
import {
  applyWindowView,
  isWindowed,
  useWindowViewContext,
} from "./windowView";

/** The command query family's key prefix (see useCommand and inflight.ts). */
export const COMMAND_KEY = "command";

/** Poll interval for a command's status, in ms. */
export const COMMAND_POLL_MS = 1000;

/** Every query key the UI uses, built in one place so the tuples stay identical everywhere. */
export const qk = {
  snapshot: ["snapshot"],
  views: ["views"],
  flow: (repo: string, flow: string) => ["flow", repo, flow],
  flowPrefix: (repo: string) => ["flow", repo],
  receipt: (repo: string, id: string | null) => ["receipt", repo, id],
  command: (repo: string | undefined, id: string | undefined) => [
    COMMAND_KEY,
    repo,
    id,
  ],
  checkQueue: ["check-queue"],
  checkLimits: ["check-limits"],
  timeline: (repo: string, flow: string) => ["timeline", repo, flow],
  holdPreview: (
    repo: string,
    scope: string,
    target: string | number | null,
  ) => ["hold-preview", repo, scope, target],
  mergeRecap: (repo: string, flow: string) => ["merge-recap", repo, flow],
  stepPrompt: (repo: string, issue: number, step: string) => [
    "step-prompt",
    repo,
    issue,
    step,
  ],
  ref: (repo: string, target: string, number: number) => [
    "ref",
    repo,
    target,
    number,
  ],
  flowLog: (repo: string, flow: string, name: string) => [
    "flow-log",
    repo,
    flow,
    name,
  ],
  heldStop: (repo: string, issue: number) => ["held-stop", repo, issue],
  disk: (repo: string) => ["disk", repo],
  precedents: (repo: string) => ["precedents", repo],
};

/** How often the live snapshot is re-fetched, in ms. */
export const SNAPSHOT_POLL_MS = 5000;

/** The snapshot as this window shows it: `view.repos[r].shown` follows the address (see windowView.ts). */
function useApplyWindowView(): (snapshot: Snapshot) => Snapshot {
  const view = useWindowViewContext();
  return useCallback(
    (snapshot) => (view ? applyWindowView(snapshot, view.param) : snapshot),
    [view],
  );
}

/**
 * Unchanged parts keep their identity between fetches, as by default. A windowed snapshot is already built from
 * shared parts and passes through as it is, so every observer holds the same object.
 */
function shareSnapshot(prev: unknown, next: unknown): unknown {
  return isWindowed(next) ? next : replaceEqualDeep(prev, next);
}

/** What every snapshot hook shares. The key and the request never name the repos, so a view change fetches nothing. */
const snapshotQuery = {
  queryKey: qk.snapshot,
  queryFn: () => getSnapshot(),
  structuralSharing: shareSnapshot,
};

/** The snapshot, fetched once and then kept until something invalidates it. */
export function useSnapshot(): UseQueryResult<Snapshot> {
  const select = useApplyWindowView();
  return useQuery({ ...snapshotQuery, select });
}

/** The snapshot, re-fetched every SNAPSHOT_POLL_MS. */
export function useLiveSnapshot(): UseQueryResult<Snapshot> {
  const select = useApplyWindowView();
  return useQuery({
    ...snapshotQuery,
    select,
    refetchInterval: SNAPSHOT_POLL_MS,
  });
}

/** Part of the snapshot as other hooks last fetched it; never fetches it itself. */
export function useCachedSnapshot<T>(
  select: (snapshot: Snapshot) => T,
): T | undefined {
  const apply = useApplyWindowView();
  return useQuery({
    ...snapshotQuery,
    enabled: false,
    select: useCallback(
      (snapshot: Snapshot) => select(apply(snapshot)),
      [select, apply],
    ),
  }).data;
}

/** Refresh the snapshot. The returned function is stable and resolves once the refetch has finished. */
export function useInvalidateSnapshot(): () => Promise<void> {
  const qc = useQueryClient();
  return useCallback(
    () => qc.invalidateQueries({ queryKey: qk.snapshot }),
    [qc],
  );
}

/** One flow's detail, re-fetched every 5 s. */
export function useFlow(repo: string, flow: string) {
  return useQuery({
    queryKey: qk.flow(repo, flow),
    queryFn: () => getFlow(repo, flow),
    refetchInterval: 5000,
  });
}

/** One flow's timeline of transitions. */
export function useTimeline(repo: string, flow: string) {
  return useQuery({
    queryKey: qk.timeline(repo, flow),
    queryFn: () => getTimeline(repo, flow),
  });
}

function isLimit(x: unknown): x is CheckLimit {
  if (!x || typeof x !== "object") return false;
  const o = x as Record<string, unknown>;
  return (
    typeof o.repo === "string" &&
    typeof o.value === "number" &&
    typeof o.source === "string" &&
    typeof o.editable === "boolean" &&
    typeof o.min === "number" &&
    typeof o.max === "number"
  );
}

/** The check limits of every repo, re-fetched every 5 s. */
export function useCheckLimits() {
  return useQuery({
    queryKey: qk.checkLimits,
    queryFn: async () => (await getCheckLimits()).filter(isLimit),
    refetchInterval: 5000,
  });
}

/** One shared query: the panel and every open ticket page read the same cached answer. */
export function useCheckQueue(): UseQueryResult<LineupTicket[]> {
  return useQuery({
    queryKey: qk.checkQueue,
    queryFn: getCheckQueue,
    refetchInterval: 5000,
  });
}

const pollUntilData = (q: { state: { data: unknown } }) =>
  q.state.data ? false : COMMAND_POLL_MS;

/**
 * One receipt. Disabled while `id` is null; with `pollUntilData` it is re-read every COMMAND_POLL_MS
 * until it arrives.
 */
export function useReceipt(
  repo: string,
  id: string | null,
  options: { enabled: boolean; pollUntilData: boolean },
): UseQueryResult<Receipt> {
  return useQuery({
    queryKey: qk.receipt(repo, id),
    queryFn: () => getReceipt(repo, id ?? ""),
    enabled: options.enabled && id !== null,
    retry: false,
    refetchInterval: options.pollUntilData ? pollUntilData : undefined,
  });
}

/** Key and fetcher of one command's status; spread it into a query and add the caller's options. */
export function commandQuery(repo: string | undefined, id: string | undefined) {
  return {
    queryKey: qk.command(repo, id),
    queryFn: () => getCommand(repo ?? "", id ?? ""),
  };
}

/** Key and fetcher of one hold preview. */
export function holdPreviewQuery(
  repo: string,
  scope: HoldScope,
  target: number | null,
) {
  return {
    queryKey: qk.holdPreview(repo, scope, target),
    queryFn: () => holdPreview(repo, scope, target),
  };
}

/** Key and fetcher of one held stop's hold preview (scope "ticket"). */
export function heldStopQuery(repo: string, issue: number) {
  return {
    queryKey: qk.heldStop(repo, issue),
    queryFn: () => holdPreview(repo, "ticket", issue),
  };
}

/** Key and fetcher of one ref check. */
export function refQuery(repo: string, target: string, number: number) {
  return {
    queryKey: qk.ref(repo, target, number),
    queryFn: () => getRef(repo, target, number),
  };
}

/** Key and fetcher of one flow's check log. */
export function flowLogQuery(repo: string, flow: string, name: string) {
  return {
    queryKey: qk.flowLog(repo, flow, name),
    queryFn: () => getFlowLog(repo, flow, name),
  };
}

/** Key and fetcher of one merge recap. */
export function mergeRecapQuery(repo: string, flow: string) {
  return {
    queryKey: qk.mergeRecap(repo, flow),
    queryFn: () => getMergeRecap(repo, flow),
  };
}

/** Key and fetcher of one repo's worktree disk usage. */
export function diskQuery(repo: string) {
  return {
    queryKey: qk.disk(repo),
    queryFn: () => getDisk(repo),
  };
}

/** Key and fetcher of one repo's precedents. */
export function precedentsQuery(repo: string) {
  return {
    queryKey: qk.precedents(repo),
    queryFn: () => getPrecedents(repo),
  };
}

/** The saved filters, re-fetched as often as the snapshot so every window follows a change. Use it once. */
export function useViews(): UseQueryResult<ViewsResponse> {
  return useQuery({
    queryKey: qk.views,
    queryFn: () => getViews(),
    refetchInterval: SNAPSHOT_POLL_MS,
    retry: false,
  });
}

/**
 * Posts one filter change. `beforeShown` runs between the server's reply and the reply reaching the page.
 * A fetch that was already under way is dropped, so an older answer cannot replace the reply.
 */
export function useSaveViews() {
  const qc = useQueryClient();
  return useMutation({
    mutationFn: async ({
      body,
      beforeShown,
    }: {
      body: ViewsRequest;
      beforeShown?: () => Promise<void>;
    }) => {
      await qc.cancelQueries({ queryKey: qk.views });
      const { id, ...reply } = await postViews(body);
      await beforeShown?.();
      await qc.cancelQueries({ queryKey: qk.views });
      qc.setQueryData<ViewsResponse>(qk.views, reply);
      return id;
    },
  });
}
