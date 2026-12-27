import { useMutation, useQuery } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import { getCommand, postCommand } from "./api";
import { useInvalidateSnapshot } from "./queries";
import type { CommandInput, CommandRecord, CommandStatus } from "./types";

/**
 * Where one command is in its lifecycle, as the UI shows it.
 *   idle     nothing sent yet (or reset)
 *   sending  the POST is in flight
 *   queued   accepted; the orchestrator has not claimed it (status "pending", or not yet visible)
 *   running  the orchestrator is acting on it
 *   ok       done
 *   dry_run  recorded only (dry-run gateway)
 *   failed   the POST was refused, or the command ended "error", "expired" or "rejected"
 */
export type CommandPhase =
  | "idle"
  | "sending"
  | "queued"
  | "running"
  | "ok"
  | "dry_run"
  | "failed";

const TERMINAL: ReadonlySet<CommandStatus> = new Set([
  "ok",
  "error",
  "dry_run",
  "expired",
  "rejected",
]);
const FAILED: ReadonlySet<CommandStatus> = new Set([
  "error",
  "expired",
  "rejected",
]);

export function isTerminal(rec: CommandRecord | null | undefined): boolean {
  return rec != null && TERMINAL.has(rec.status);
}

export function isFailure(rec: CommandRecord | null | undefined): boolean {
  return rec != null && FAILED.has(rec.status);
}

export function errorText(err: unknown): string {
  return err instanceof Error ? err.message : "request failed";
}

export function failureText(rec: CommandRecord): string {
  const what =
    rec.status === "expired"
      ? "expired before an orchestrator picked it up"
      : rec.status === "rejected"
        ? "rejected"
        : "failed";
  return rec.detail ? `Command ${what}: ${rec.detail}` : `Command ${what}`;
}

export const PHASE_TEXT: Record<CommandPhase, string> = {
  idle: "",
  sending: "Sending...",
  queued: "Sent, waiting for the orchestrator...",
  running: "Running...",
  ok: "Done",
  dry_run: "Recorded (dry run, nothing executed)",
  failed: "",
};

/** Every send carries this mutation key, so a page can see what is on its way (see inflight.ts). */
export const SEND_KEY = ["command-send"];

/** Poll interval for a command's status, in ms. */
export const COMMAND_POLL_MS = 1000;

/**
 * Send one command at a time and follow it through GET /api/command until it settles.
 * On settle the snapshot is invalidated and `onSettled` runs once with the final record.
 */
export function useCommand(
  repo: string,
  opts: {
    onSettled?: (rec: CommandRecord) => void;
    /** A command in flight from an earlier mount, followed again from the first render. */
    initialId?: string | null;
    /** Called with the id once the POST is accepted. Runs even if the caller has unmounted. */
    onAccepted?: (id: string) => void;
  } = {},
) {
  const invalidateSnapshot = useInvalidateSnapshot();
  // The repo and id of the command being followed; the repo may differ per send (see `send`).
  const [target, setTarget] = useState<{ repo: string; id: string } | null>(
    () => (opts.initialId ? { repo, id: opts.initialId } : null),
  );
  const onAccepted = useRef(opts.onAccepted);
  onAccepted.current = opts.onAccepted;
  const send = useMutation({
    mutationKey: SEND_KEY,
    mutationFn: (v: { repo: string; c: CommandInput }) =>
      postCommand(v.repo, v.c.kind, v.c.payload as never),
    onSuccess: (r, v) => {
      setTarget({ repo: v.repo, id: r.id });
      onAccepted.current?.(r.id);
    },
  });
  const status = useQuery({
    queryKey: ["command", target?.repo, target?.id],
    queryFn: () => getCommand(target?.repo ?? "", target?.id ?? ""),
    enabled: target !== null,
    retry: false,
    refetchInterval: (q) =>
      isTerminal(q.state.data) ? false : COMMAND_POLL_MS,
  });
  const id = target?.id ?? null;
  const record = target !== null ? (status.data ?? null) : null;
  const settledFor = useRef<string | null>(null);
  const onSettled = useRef(opts.onSettled);
  onSettled.current = opts.onSettled;
  useEffect(() => {
    if (record && isTerminal(record) && settledFor.current !== record.id) {
      settledFor.current = record.id;
      void invalidateSnapshot();
      onSettled.current?.(record);
    }
  }, [record, invalidateSnapshot]);

  let phase: CommandPhase = "idle";
  if (send.isPending) phase = "sending";
  else if (send.isError) phase = "failed";
  else if (id !== null) {
    // A record not visible yet, or with a status this client does not know, counts as queued.
    const st = record?.status;
    if (st === "running") phase = "running";
    else if (st === "ok") phase = "ok";
    else if (st === "dry_run") phase = "dry_run";
    else if (st !== undefined && FAILED.has(st)) phase = "failed";
    else phase = "queued";
  }
  const error = send.isError
    ? errorText(send.error)
    : record && isFailure(record)
      ? failureText(record)
      : null;

  return {
    id,
    phase,
    record,
    error,
    /** True when the status lookup for the followed command failed. */
    statusError: target !== null && status.isError,
    /** True when the status lookup completed and the server has no record of the command (404). */
    statusMissing: target !== null && status.isSuccess && status.data === null,
    /** True while the command is on its way (sending, queued or running). */
    busy: phase === "sending" || phase === "queued" || phase === "running",
    /** True once the command was accepted and has not failed: do not offer it again. */
    sent:
      phase === "queued" ||
      phase === "running" ||
      phase === "ok" ||
      phase === "dry_run",
    /** Send `c` to `toRepo` (default: the hook's repo), replacing whatever was followed before. */
    send(c: CommandInput, toRepo: string = repo) {
      settledFor.current = null;
      setTarget(null);
      send.mutate({ repo: toRepo, c });
    },
    reset() {
      settledFor.current = null;
      setTarget(null);
      send.reset();
    },
  };
}
