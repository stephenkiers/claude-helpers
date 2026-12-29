import type { StoredColor } from "./components/repoColors";
import type {
  AddPlan,
  CheckLimit,
  CheckLog,
  CheckMoveRequest,
  CommandKind,
  CommandPayloads,
  CommandRecord,
  Decision,
  DiskRow,
  FeedbackKind,
  FlowDetail,
  HoldPreview,
  HoldScope,
  LineupTicket,
  MergeRecap,
  NeedsEntry,
  Priority,
  Receipt,
  Snapshot,
  TimelineRow,
  ViewsRequest,
  ViewsResponse,
} from "./types";

export const TOKEN_KEY = "tower-token";

export class ApiError extends Error {
  status: number;
  constructor(status: number, message: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

/** Save a token to localStorage; if that is refused (full), keep it for this tab in sessionStorage. */
function saveToken(token: string): void {
  try {
    localStorage.setItem(TOKEN_KEY, token);
  } catch {
    // localStorage is shared with the drafts and may be full, and an old saved token must not win over the new one.
    localStorage.removeItem(TOKEN_KEY);
    sessionStorage.setItem(TOKEN_KEY, token);
  }
}

/** The token sent with every request, or "" when there is none. */
export function currentToken(): string {
  return (
    localStorage.getItem(TOKEN_KEY) ?? sessionStorage.getItem(TOKEN_KEY) ?? ""
  );
}

export function captureToken(): void {
  // `tower up` prints "/#<token>", so the bare form is read only on "/".
  // On other pages a bare fragment is an anchor, such as "/orchestrators#<repo>".
  // "#token=<token>" is accepted on any path.
  const match =
    /(?:^#|&)token=([^&]+)/.exec(window.location.hash) ??
    (window.location.pathname === "/"
      ? /^#([A-Za-z0-9_-]+)$/.exec(window.location.hash)
      : null);
  if (!match?.[1]) return;
  saveToken(decodeURIComponent(match[1]));
  window.history.replaceState(
    null,
    "",
    window.location.pathname + window.location.search,
  );
  if (window.location.hash !== "") window.location.hash = "";
}

async function request<T>(url: string, init: RequestInit = {}): Promise<T> {
  const headers = new Headers(init.headers);
  // The sessionStorage read serves tabs opened before the token moved, and the full-storage case.
  // The sessionStorage value is not copied into localStorage.
  headers.set("X-Tower-Token", currentToken());
  if (init.method === "POST") headers.set("Content-Type", "application/json");
  const res = await fetch(url, { ...init, headers });
  if (!res.ok) {
    let message = res.statusText || `HTTP ${res.status}`;
    try {
      const body: unknown = await res.json();
      if (body && typeof body === "object" && "error" in body) {
        message = String((body as { error: unknown }).error);
      }
    } catch {
      // keep the status text
    }
    throw new ApiError(res.status, message);
  }
  return (await res.json()) as T;
}

function post<T>(url: string, body: unknown): Promise<T> {
  return request<T>(url, { method: "POST", body: JSON.stringify(body) });
}

export interface GitRef {
  url: string;
  open: boolean;
  title: string;
}

/** Whether `<target>#<number>` on a card of `repo` is a real issue or PR. */
export function getRef(
  repo: string,
  target: string,
  number: number,
): Promise<{ ref: GitRef | null }> {
  const q = new URLSearchParams({ repo, target, number: String(number) });
  return request<{ ref: GitRef | null }>(`/api/ref?${q}`);
}

export function getSnapshot(): Promise<Snapshot> {
  return request<Snapshot>("/api/snapshot");
}

/**
 * POST /api/add-plan. Writes nothing; the caller then sends `accept` or `decline`.
 * A null or missing priority leaves the `priority` key out, so the server keeps a stored one.
 */
export function postAddPlan(
  repo: string,
  issue: number,
  priority?: Priority | null,
): Promise<AddPlan> {
  const body =
    priority === null || priority === undefined
      ? { repo, issue }
      : { repo, issue, priority };
  return post<AddPlan>("/api/add-plan", body);
}

/** POST /api/command. The payload type follows the kind (CommandPayloads). */
export function postCommand<K extends CommandKind>(
  repo: string,
  kind: K,
  payload: CommandPayloads[K],
): Promise<{ id: string }> {
  return post<{ id: string }>("/api/command", { repo, kind, payload });
}

/** POST /api/card-feedback: keep a "This card isn't helping" note on this machine (never sent anywhere). */
export function postCardFeedback(
  repo: string,
  issue: number,
  kind: FeedbackKind,
  text: string,
  entry: NeedsEntry,
): Promise<{ ok: boolean }> {
  return post<{ ok: boolean }>("/api/card-feedback", {
    repo,
    issue,
    kind,
    text,
    entry,
  });
}

/** GET /api/command?repo=&id=. Resolves null while the server does not know the id (404). */
export async function getCommand(
  repo: string,
  id: string,
): Promise<CommandRecord | null> {
  const q = new URLSearchParams({ repo, id });
  try {
    return await request<CommandRecord>(`/api/command?${q.toString()}`);
  } catch (err) {
    if (err instanceof ApiError && err.status === 404) return null;
    throw err;
  }
}

export function getReceipt(repo: string, id: string): Promise<Receipt> {
  const q = new URLSearchParams({ repo, id });
  return request<Receipt>(`/api/receipt?${q.toString()}`);
}

/** A `POST /api/view` change: at least one of `shown` and `color`; `color: null` clears the colour. */
export type ViewChange =
  | { shown: boolean; color?: StoredColor | null }
  | { shown?: boolean; color: StoredColor | null };

/**
 * Post only the keys given. The page only sends `color` (the shared RepoColorPicker). `shown` is the stored
 * default that the macOS alert and `flow3 inbox` follow; what a window shows is in its address (windowView.ts).
 */
export function setView(repo: string, change: ViewChange): Promise<unknown> {
  const body: Record<string, unknown> = { repo };
  if (change.shown !== undefined) body.shown = change.shown;
  if (change.color !== undefined) body.color = change.color;
  return post<unknown>("/api/view", body);
}

/** Start or stop one repo's orchestrator. The first start of a repo needs its checkout path. */
export function controlOrchestrator(
  repo: string,
  action: "start" | "stop",
  repoRoot?: string,
): Promise<unknown> {
  return post<unknown>("/api/orchestrator", {
    repo,
    action,
    ...(repoRoot ? { repo_root: repoRoot } : {}),
  });
}

/** Take an idle repo off the board (POST /api/repo/remove). Its state is moved aside, not deleted. */
export function removeRepo(
  repo: string,
): Promise<{ ok: boolean; repo: string; moved_to: string }> {
  return post<{ ok: boolean; repo: string; moved_to: string }>(
    "/api/repo/remove",
    { repo },
  );
}

/** Register a repo and its checkout path (POST /api/repo). Starts nothing; refused while it runs. */
export function registerRepo(
  repo: string,
  repoRoot: string,
): Promise<{ ok: boolean; repo: string; repo_root: string }> {
  return post<{ ok: boolean; repo: string; repo_root: string }>("/api/repo", {
    repo,
    repo_root: repoRoot,
  });
}

/** GET /api/hold-preview: the tickets a hold on `scope`/`target` would cover, and any hold in place. */
export function holdPreview(
  repo: string,
  scope: HoldScope,
  target: number | null,
): Promise<HoldPreview> {
  const q = new URLSearchParams({ repo, scope });
  if (target !== null) q.set("target", String(target));
  return request<HoldPreview>(`/api/hold-preview?${q.toString()}`);
}

export function getTimeline(
  repo: string,
  flow: string,
): Promise<TimelineRow[]> {
  const q = new URLSearchParams({ repo, flow });
  return request<TimelineRow[]>(`/api/timeline?${q.toString()}`);
}

export function getPrecedents(repo: string): Promise<Decision[]> {
  const q = new URLSearchParams({ repo });
  return request<Decision[]>(`/api/precedents?${q.toString()}`);
}

export function getMergeRecap(repo: string, flow: string): Promise<MergeRecap> {
  const q = new URLSearchParams({ repo, flow });
  return request<MergeRecap>(`/api/merge-gate?${q.toString()}`);
}

export function getFlow(repo: string, flow: string): Promise<FlowDetail> {
  const q = new URLSearchParams({ repo, flow });
  return request<FlowDetail>(`/api/flow?${q.toString()}`);
}

export function getFlowLog(
  repo: string,
  flow: string,
  name: string,
): Promise<CheckLog> {
  const q = new URLSearchParams({ repo, flow, name });
  return request<CheckLog>(`/api/flow-log?${q.toString()}`);
}

/** GET /api/check-queue: the live check queue (running first, then waiting). */
export async function getCheckQueue(): Promise<LineupTicket[]> {
  const data = await request<unknown>("/api/check-queue");
  return Array.isArray(data) ? (data as LineupTicket[]) : [];
}

export async function getCheckLimits(): Promise<CheckLimit[]> {
  const data = await request<unknown>("/api/check-queue/limits");
  return Array.isArray(data) ? (data as CheckLimit[]) : [];
}

export function moveCheck(
  body: CheckMoveRequest,
): Promise<{ id: string; repo: string }> {
  return post<{ id: string; repo: string }>("/api/check-queue/move", body);
}

export function setCheckLimit(body: {
  repo: string;
  value: number;
}): Promise<{ id: string }> {
  return post<{ id: string }>("/api/check-queue/limit", body);
}

/** GET /api/step-prompt: the prompt that copies a human step into Claude (no result is sent). */
export function stepPrompt(
  repo: string,
  issue: number,
  step: string,
): Promise<{ prompt: string }> {
  const q = new URLSearchParams({ repo, issue: String(issue), step });
  return request<{ prompt: string }>(`/api/step-prompt?${q.toString()}`);
}

export function getDisk(repo: string): Promise<DiskRow[]> {
  const q = new URLSearchParams({ repo });
  return request<DiskRow[]>(`/api/disk?${q.toString()}`);
}

/** A reply without filters is a failed load: the page then shows everything instead of guessing. */
function checkViews(reply: ViewsResponse): ViewsResponse {
  if (!Array.isArray(reply?.filters) || reply.filters.length === 0) {
    throw new Error("the server sent no filters");
  }
  return reply;
}

export async function getViews(): Promise<ViewsResponse> {
  return checkViews(await request<ViewsResponse>("/api/views"));
}

/** Save one change to the filters; the reply holds every filter as it now is. */
export async function postViews(body: ViewsRequest): Promise<ViewsResponse> {
  return checkViews(await post<ViewsResponse>("/api/views", body));
}
