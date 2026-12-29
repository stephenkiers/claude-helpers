import type { OrchestratorState } from "./types";

export function stateLabel(state: OrchestratorState | undefined): string {
  const err = state?.last_error ? " (with an error)" : "";
  if (state?.alive) return `running${err}`;
  return state?.last_error ? "errored" : "stopped";
}
