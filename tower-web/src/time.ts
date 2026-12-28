export function formatDuration(secs: number): string {
  if (!Number.isFinite(secs) || secs < 0) return "0s";
  const s = Math.floor(secs);
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`;
  if (s < 86400)
    return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
  return `${Math.floor(s / 86400)}d ${Math.floor((s % 86400) / 3600)}h`;
}

/** "12 min ago" style text for an ISO timestamp, relative to `now` (ms). Empty when unparseable. */
export function formatAgo(iso: string | null | undefined, now: number): string {
  const t = iso ? Date.parse(iso) : Number.NaN;
  if (Number.isNaN(t)) return "";
  const secs = Math.round((now - t) / 1000);
  if (secs < 45) return "just now";
  const mins = Math.round(secs / 60);
  if (mins < 60) return `${mins} min ago`;
  const hours = Math.round(secs / 3600);
  if (hours < 36) return `${hours} h ago`;
  return `${Math.round(secs / 86400)} d ago`;
}

/** The exact local time, for a hover title. */
export function formatExact(iso: string | null | undefined): string {
  const t = iso ? Date.parse(iso) : Number.NaN;
  return Number.isNaN(t) ? "" : new Date(t).toLocaleString();
}

/** A wait in seconds, in the coarsest unit that reads well: "45s", "12m", "1.5h". */
export function formatWaited(secs: number): string {
  if (secs < 90) return `${Math.round(secs)}s`;
  if (secs < 5400) return `${Math.round(secs / 60)}m`;
  return `${(secs / 3600).toFixed(1)}h`;
}

/** A duration, with a "~" prefix when it is an estimate. "" when there is no duration. */
export function formatOptionalDuration(
  secs: number | null | undefined,
  estimated = false,
): string {
  if (secs === null || secs === undefined) return "";
  return `${estimated ? "~" : ""}${formatDuration(secs)}`;
}

/** The date part (YYYY-MM-DD) of an ISO timestamp. */
export function formatDay(ts: string): string {
  return ts.slice(0, 10);
}

/** A local date and time for an ISO timestamp; "unknown" when missing, the input when unparseable. */
export function formatWhen(iso: string | null): string {
  if (!iso) return "unknown";
  const date = new Date(iso);
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString();
}

/** "3m 0s ago" style text for an ISO timestamp, relative to `now` (ms). "never" when missing, the input when unparseable. */
export function formatAgoFrom(iso: string | null, now: number): string {
  if (!iso) return "never";
  const ms = Date.parse(iso);
  if (Number.isNaN(ms)) return iso;
  return `${formatDuration((now - ms) / 1000)} ago`;
}
