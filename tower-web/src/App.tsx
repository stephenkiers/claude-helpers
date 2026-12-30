import {
  QueryClient,
  QueryClientProvider,
  useQueryClient,
} from "@tanstack/react-query";
import {
  createRootRoute,
  createRoute,
  createRouter,
  Link,
  Navigate,
  Outlet,
  type RouterHistory,
  RouterProvider,
  redirect,
  retainSearchParams,
  useNavigate,
  useParams,
  useRouterState,
  useSearch,
} from "@tanstack/react-router";
import { useEffect, useMemo, useRef, useState } from "react";
import type { ErrorPlace } from "./claudePrompts";
import { ErrorNotice } from "./components/ErrorNotice";
import {
  FilterMenu,
  NEWER_TEXT,
  type PickFilter,
  type SavedFilters,
  ViewsFileNotice,
} from "./components/FilterMenu";
import { MonitorLink } from "./components/MonitorLink";
import { RepoChips } from "./components/RepoChips";
import { queryErrorId, watchQuerySuccess } from "./dismissStore";
import { fileError, viewsFileError } from "./embeddedErrors";
import { KnownPathsContext } from "./knownPaths";
import { useRepoControls } from "./mutations";
import { repoNeedsCount } from "./needsYouView";
import {
  createNotifier,
  notificationPermission,
  requestNotificationPermission,
  updateTitle,
} from "./notify";
import { qk, useLiveSnapshot, useSnapshot, useViews } from "./queries";
import { Board } from "./routes/Board";
import { saveBoardHref } from "./routes/board/boardReturn";
import { overridesOf } from "./routes/board/boardSearch";
import { Disk } from "./routes/Disk";
import { FlowPage } from "./routes/FlowPage";
import { Lineup } from "./routes/Lineup";
import { Monitor } from "./routes/Monitor";
import { NeedsYou } from "./routes/NeedsYou";
import { Orchestrators } from "./routes/Orchestrators";
import { Precedents } from "./routes/Precedents";
import { Running } from "./routes/Running";
import { Timings } from "./routes/Timings";
import { TicketPage } from "./routes/ticket/TicketPage";
import { parseIssue, parseTicketSearch } from "./routes/ticket/ticketModel";
import { slowRepos } from "./slowReads";
import { isReadable } from "./types";
import {
  ADDRESS_KEYS,
  DEFAULT_ID,
  filterAddress,
  PLAIN_DEFAULT,
  parseWindowAddress,
  resolveWindowView,
  useWindowView,
  useWindowViewContext,
  type WindowAddress,
  WindowViewContext,
} from "./windowView";

const queryClient = new QueryClient();

const tabs = [
  { to: "/", label: "Needs you" },
  { to: "/board", label: "Board" },
  { to: "/precedents", label: "Precedents" },
] as const;

/** The filters every page needs before it can show anything; `null` while they load for the first time. */
function useSavedFilters(): SavedFilters | null {
  const views = useViews();
  const message = views.error?.message;
  // The query forgets its error while it tries again; the line on the page must not flicker.
  const [lastError, setLastError] = useState("");
  if (message !== undefined && message !== lastError) setLastError(message);
  const { data, isFetched } = views;
  return useMemo(() => {
    if (data) return data;
    if (!isFetched) return null;
    return { state: "failed", filters: [PLAIN_DEFAULT], error: lastError };
  }, [data, isFetched, lastError]);
}

/** The repo a start, stop, pause or resume was for. */
function repoPlace(repo: string | undefined): ErrorPlace {
  return repo === undefined ? { kind: "tower" } : { kind: "repo", repo };
}

function Layout({
  saved,
  onPick,
}: {
  saved: SavedFilters | null;
  onPick: PickFilter;
}) {
  const snap = useLiveSnapshot();
  const qc = useQueryClient();
  // Here and not in the notices, so a dismissal also ends while its page is not open.
  useEffect(() => watchQuerySuccess(qc.getQueryCache()), [qc]);
  const { control, pause } = useRepoControls();
  // Nothing is shown or announced before this window knows which repos it shows.
  const data = saved ? snap.data : undefined;
  const view = useWindowView(data);
  const context = useWindowViewContext();
  const filterName =
    context && context.filter.id !== DEFAULT_ID
      ? context.filter.name
      : undefined;
  const unusable = saved && viewsFileError(saved);
  const slow = slowRepos(data?.timings).length > 0;
  const [permission, setPermission] = useState(notificationPermission);
  const navigate = useNavigate();
  const notifier = useRef(
    createNotifier(
      (repo, issue) =>
        void navigate({
          to: "/ticket/$repo/$issue",
          params: { repo, issue: String(issue) },
          search: { tab: "needs" },
        }),
    ),
  );
  useEffect(() => {
    if (data) notifier.current.update(data);
  }, [data]);
  // After the notifier, which sets the title without a filter's name.
  useEffect(() => {
    if (data) updateTitle(data, filterName);
  }, [data, filterName]);
  return (
    <KnownPathsContext.Provider value={snap.data?.paths}>
      <div className="space-y-4 p-6">
        {data?.dry_run === true && (
          <div
            role="status"
            className="rounded bg-amber-300 px-3 py-2 text-center font-bold"
          >
            DRY RUN: commands are recorded but nothing is executed
          </div>
        )}
        <div data-testid="top-bar" className="flex items-start gap-3">
          <Link
            to="/orchestrators"
            aria-label="Manage orchestrators"
            title="Manage orchestrators"
            className="shrink-0 rounded border border-slate-300 p-1.5 text-slate-700 hover:bg-slate-100"
          >
            <svg
              aria-hidden="true"
              viewBox="0 0 24 24"
              className="h-5 w-5"
              fill="none"
              stroke="currentColor"
              strokeWidth="2"
              strokeLinecap="round"
              strokeLinejoin="round"
            >
              <circle cx="12" cy="12" r="3" />
              <path d="M19.4 15a1.7 1.7 0 0 0 .3 1.8l.1.1a2 2 0 1 1-2.8 2.8l-.1-.1a1.7 1.7 0 0 0-1.8-.3 1.7 1.7 0 0 0-1 1.5V21a2 2 0 1 1-4 0v-.1a1.7 1.7 0 0 0-1.1-1.5 1.7 1.7 0 0 0-1.8.3l-.1.1a2 2 0 1 1-2.8-2.8l.1-.1a1.7 1.7 0 0 0 .3-1.8 1.7 1.7 0 0 0-1.5-1H3a2 2 0 1 1 0-4h.1a1.7 1.7 0 0 0 1.5-1.1 1.7 1.7 0 0 0-.3-1.8l-.1-.1a2 2 0 1 1 2.8-2.8l.1.1a1.7 1.7 0 0 0 1.8.3H9a1.7 1.7 0 0 0 1-1.5V3a2 2 0 1 1 4 0v.1a1.7 1.7 0 0 0 1 1.5 1.7 1.7 0 0 0 1.8-.3l.1-.1a2 2 0 1 1 2.8 2.8l-.1.1a1.7 1.7 0 0 0-.3 1.8V9a1.7 1.7 0 0 0 1.5 1H21a2 2 0 1 1 0 4h-.1a1.7 1.7 0 0 0-1.5 1z" />
            </svg>
          </Link>
          <MonitorLink slow={slow} />
          <div className="min-w-0 flex-1">
            {data && (
              <RepoChips
                repos={data.repos}
                view={data.view}
                paused={data.paused ?? {}}
                orchestrators={data.orchestrators}
                holds={data.holds}
                repoMeta={data.repo_meta}
                needsCounts={Object.fromEntries(
                  data.repos.map((repo) => [repo, repoNeedsCount(data, repo)]),
                )}
                onToggleShown={view.setShown}
                onOnlyShow={view.only}
                onShowAll={view.showAll}
                onTogglePause={(repo, p) => pause.mutate({ repo, paused: p })}
                onControl={(repo, action) => control.mutate({ repo, action })}
              />
            )}
          </div>
          {data && saved && (
            <FilterMenu snapshot={data} saved={saved} onPick={onPick} />
          )}
          {permission === "default" && (
            <button
              type="button"
              className="shrink-0 rounded border border-slate-400 px-3 py-1 text-sm"
              onClick={async () =>
                setPermission(await requestNotificationPermission())
              }
            >
              Enable notifications
            </button>
          )}
        </div>
        <div className="space-y-4">
          {control.isError && (
            <ErrorNotice
              message={`Could not start or stop the orchestrator: ${control.error.message}`}
              doing="Starting or stopping the orchestrator"
              place={repoPlace(control.variables?.repo)}
              dismiss={{ kind: "reset", run: control.reset }}
            />
          )}
          {pause.isError && (
            <ErrorNotice
              message={`Could not pause or resume launches: ${pause.error.message}`}
              doing="Pausing or resuming launches"
              place={repoPlace(pause.variables?.repo)}
              dismiss={{ kind: "reset", run: pause.reset }}
            />
          )}
          <nav className="flex gap-4 border-b border-slate-300">
            {tabs.map((t) => (
              <Link
                key={t.to}
                to={t.to}
                className="px-1 py-2"
                activeProps={{
                  className: "px-1 py-2 border-b-2 border-blue-600",
                }}
                activeOptions={{ exact: true, includeSearch: false }}
              >
                {t.label}
              </Link>
            ))}
          </nav>
        </div>
        <div>
          {snap.isError && (
            <ErrorNotice
              message={snap.error.message}
              doing="Loading Tower's data"
              place={{ kind: "tower" }}
              dismiss={{ kind: "hide", id: queryErrorId(qk.snapshot) }}
              fallback={
                snap.data ? null : (
                  <p className="text-slate-500">
                    Tower's data could not be loaded.
                  </p>
                )
              }
            />
          )}
          {(snap.data?.file_errors ?? []).map((file) => {
            const { id, message } = fileError(file.path, file.message);
            return (
              <ErrorNotice
                key={id}
                message={message}
                doing="Looking at Tower"
                place={{ kind: "home", file: file.path }}
                dismiss={{ kind: "hide", id }}
              />
            );
          })}
          {saved?.state === "failed" && (
            <ErrorNotice
              blocked="Saving filters is off until they load."
              message={`Saved filters could not be loaded: ${saved.error}`}
              doing="Loading the saved filters"
              place={{ kind: "home", file: "views.json" }}
              dismiss={{ kind: "hide", id: queryErrorId(qk.views) }}
              fallback={
                <p className="text-sm text-slate-500">
                  Saved filters could not be loaded.
                </p>
              }
            />
          )}
          {unusable && <ViewsFileNotice error={unusable} />}
          {saved?.state === "newer" && (
            <p role="status" className="text-sm text-slate-600">
              {NEWER_TEXT}
            </p>
          )}
          {context?.isUnknown &&
            (saved?.state === "ok" || saved?.state === "missing") && (
              <p role="status" className="text-sm text-slate-600">
                That filter no longer exists. Showing Default.
              </p>
            )}
          {saved ? <Outlet /> : <p className="text-slate-500">Loading.</p>}
        </div>
      </div>
    </KnownPathsContext.Provider>
  );
}

function NeedsYouRoute() {
  const snap = useSnapshot();
  const view = useWindowViewContext();
  const filter = view?.filter ?? PLAIN_DEFAULT;
  const navigate = useNavigate();
  if (!snap.data) return <p className="text-slate-500">Loading.</p>;
  return (
    <NeedsYou
      snapshot={snap.data}
      search={view?.needs}
      resetKey={view?.resetKey}
      onSearchChange={(next) => {
        const { q, byEpic } = overridesOf(next, filter.needs);
        void navigate({
          to: "/",
          search: () => ({ nq: q, byEpic }),
          replace: true,
          resetScroll: false,
        });
      }}
    />
  );
}

function BoardRoute() {
  const view = useWindowViewContext();
  const filter = view?.filter ?? PLAIN_DEFAULT;
  const navigate = useNavigate();
  const href = useRouterState({ select: (s) => s.location.href });
  // Ignores any other path, so leaving the Board does not overwrite it.
  useEffect(() => saveBoardHref(href), [href]);
  return (
    <Board
      search={view?.board}
      resetKey={view?.resetKey}
      onSearchChange={(next) =>
        void navigate({
          to: "/board",
          search: () => overridesOf(next, filter.board),
          replace: true,
          // A filter change is not a new page: stay where the reader is.
          resetScroll: false,
        })
      }
    />
  );
}

function FlowRoute() {
  const { repo, flow } = useParams({ strict: false });
  if (!repo || !flow) return <p className="text-slate-500">No such flow.</p>;
  return <FlowRedirect repo={repo} flow={flow} />;
}

/** Goes to the ticket page once the flow's issue is known; a flow Tower cannot place keeps its own page. */
function FlowRedirect({ repo, flow }: { repo: string; flow: string }) {
  const snap = useSnapshot();
  if (!snap.data && !snap.isError)
    return <p className="text-slate-500">Loading flow...</p>;
  const row = (snap.data?.flows[repo] ?? [])
    .filter(isReadable)
    .find((f) => f.name === flow);
  if (!row) return <FlowPage repo={repo} flow={flow} />;
  return (
    <Navigate
      to="/ticket/$repo/$issue"
      params={{ repo, issue: String(row.issue) }}
      search={{ flow }}
      replace
    />
  );
}

function TicketRoute() {
  const params = useParams({ strict: false });
  const raw = useSearch({ strict: false });
  const search = useMemo(() => parseTicketSearch(raw), [raw]);
  const navigate = useNavigate();
  const { repo } = params;
  const issue = parseIssue(params.issue);
  if (!repo || issue === null)
    return <p className="text-slate-500">No such ticket.</p>;
  return (
    <TicketPage
      repo={repo}
      issue={issue}
      search={search}
      onSearchChange={(next) =>
        void navigate({
          to: "/ticket/$repo/$issue",
          params: { repo, issue: String(issue) },
          search: next,
          replace: true,
          resetScroll: false,
        })
      }
    />
  );
}

/** Gives every page this window's view: its filter, and the changes in the address on top. */
function Root() {
  const saved = useSavedFilters();
  // As text, so that a navigation that changes none of it gives the same view object.
  const key = useRouterState({
    select: (s) => JSON.stringify(parseWindowAddress(s.location.search)),
  });
  const [picks, setPicks] = useState(0);
  const filters = saved?.filters;
  const view = useMemo(
    () =>
      resolveWindowView(
        filters ?? [PLAIN_DEFAULT],
        JSON.parse(key) as WindowAddress,
        picks,
      ),
    [filters, key, picks],
  );
  const navigate = useNavigate();
  const pick: PickFilter = (id, options) => {
    setPicks((n) => n + 1);
    return navigate({
      to: ".",
      search: (prev: Record<string, unknown>) => ({
        ...prev,
        ...filterAddress(id),
      }),
      hash: true,
      replace: options?.replace,
      resetScroll: false,
      hashScrollIntoView: false,
    });
  };
  return (
    <WindowViewContext.Provider value={view}>
      <Layout saved={saved} onPick={pick} />
    </WindowViewContext.Provider>
  );
}

const rootRoute = createRootRoute({
  // The router writes everything this returns into the URL, so a value that is not understood is left out.
  validateSearch: parseWindowAddress,
  // Links and navigations keep this window's filters. Plain hrefs need withRepos (AppLink does it).
  search: { middlewares: [retainSearchParams([...ADDRESS_KEYS])] },
  component: Root,
});
const monitorRoute = createRoute({
  getParentRoute: () => rootRoute,
  path: "/monitor",
  beforeLoad: ({ location }) => {
    if (location.pathname.replace(/\/$/, "") === "/monitor") {
      throw redirect({ to: "/monitor/disk", replace: true });
    }
  },
  component: Monitor,
});
const routeTree = rootRoute.addChildren([
  createRoute({
    getParentRoute: () => rootRoute,
    path: "/",
    component: NeedsYouRoute,
  }),
  createRoute({
    getParentRoute: () => rootRoute,
    path: "/board",
    component: BoardRoute,
  }),
  createRoute({
    getParentRoute: () => rootRoute,
    path: "/flow/$repo/$flow",
    component: FlowRoute,
  }),
  createRoute({
    getParentRoute: () => rootRoute,
    path: "/ticket/$repo/$issue",
    validateSearch: parseTicketSearch,
    component: TicketRoute,
  }),
  createRoute({
    getParentRoute: () => rootRoute,
    path: "/precedents",
    component: Precedents,
  }),
  createRoute({
    getParentRoute: () => rootRoute,
    path: "/orchestrators",
    component: Orchestrators,
  }),
  monitorRoute,
]);

monitorRoute.addChildren([
  createRoute({
    getParentRoute: () => monitorRoute,
    path: "/disk",
    component: Disk,
  }),
  createRoute({
    getParentRoute: () => monitorRoute,
    path: "/running",
    component: Running,
  }),
  createRoute({
    getParentRoute: () => monitorRoute,
    path: "/lineup",
    component: Lineup,
  }),
  createRoute({
    getParentRoute: () => monitorRoute,
    path: "/timings",
    component: Timings,
  }),
]);

/** A router over the whole app; tests pass a memory history. */
export function createAppRouter(history?: RouterHistory) {
  return createRouter({ routeTree, history, scrollRestoration: true });
}

const router = createAppRouter();

declare module "@tanstack/react-router" {
  interface Register {
    router: ReturnType<typeof createAppRouter>;
  }
}

export function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  );
}
