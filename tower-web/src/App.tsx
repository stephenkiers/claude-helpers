import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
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
  useRouter,
  useRouterState,
  useSearch,
} from "@tanstack/react-router";
import { useEffect, useMemo, useRef, useState } from "react";
import { MonitorLink } from "./components/MonitorLink";
import { RepoChips } from "./components/RepoChips";
import { useRepoControls } from "./mutations";
import { repoNeedsCount } from "./needsYouView";
import {
  createNotifier,
  notificationPermission,
  requestNotificationPermission,
} from "./notify";
import { useLiveSnapshot, useSnapshot } from "./queries";
import { Board } from "./routes/Board";
import { boardHref, saveBoardHref } from "./routes/board/boardReturn";
import { parseBoardSearch, toBoardParams } from "./routes/board/boardSearch";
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
import { useWindowView, WindowViewContext } from "./windowView";

const queryClient = new QueryClient();

const tabs = [
  { to: "/", label: "Needs you" },
  { to: "/board", label: "Board" },
  { to: "/precedents", label: "Precedents" },
] as const;

/** The Board tab keeps the Board's last filters. */
function useBoardParams() {
  const router = useRouter();
  const here = useRouterState({ select: (s) => s.location });
  const href = here.pathname === "/board" ? here.href : boardHref();
  const at = href.indexOf("?");
  const query = at < 0 ? "" : href.slice(at).replace(/#.*$/, "");
  return toBoardParams(parseBoardSearch(router.options.parseSearch(query)));
}

function Layout() {
  const snap = useLiveSnapshot();
  const { control, pause } = useRepoControls();
  const data = snap.data;
  const view = useWindowView(data);
  const slow = slowRepos(data?.timings).length > 0;
  const [permission, setPermission] = useState(notificationPermission);
  const navigate = useNavigate();
  const boardParams = useBoardParams();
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
  return (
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
          <p role="alert" className="text-sm text-red-700">
            Could not start or stop the orchestrator: {control.error.message}
          </p>
        )}
        {pause.isError && (
          <p role="alert" className="text-sm text-red-700">
            Could not pause or resume launches: {pause.error.message}
          </p>
        )}
        <nav className="flex gap-4 border-b border-slate-300">
          {tabs.map((t) => (
            <Link
              key={t.to}
              to={t.to}
              search={t.to === "/board" ? boardParams : undefined}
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
        {snap.isError && <p className="text-red-700">{snap.error.message}</p>}
        <Outlet />
      </div>
    </div>
  );
}

function NeedsYouRoute() {
  const snap = useSnapshot();
  if (!snap.data) return <p className="text-slate-500">Loading.</p>;
  return <NeedsYou snapshot={snap.data} />;
}

function BoardRoute() {
  const params = useSearch({ strict: false });
  const search = useMemo(() => parseBoardSearch(params), [params]);
  const navigate = useNavigate();
  const href = useRouterState({ select: (s) => s.location.href });
  // Ignores any other path, so leaving the Board does not overwrite it.
  useEffect(() => saveBoardHref(href), [href]);
  return (
    <Board
      search={search}
      onSearchChange={(next) =>
        void navigate({
          to: "/board",
          search: () => toBoardParams(next),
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

/** Gives every page this window's view, read from the address. */
function Root() {
  const param = useRouterState({
    select: (s) => {
      const { repos } = s.location.search;
      return repos === undefined ? undefined : String(repos);
    },
  });
  const view = useMemo(() => ({ param }), [param]);
  return (
    <WindowViewContext.Provider value={view}>
      <Layout />
    </WindowViewContext.Provider>
  );
}

const rootRoute = createRootRoute({
  // The router JSON-parses search values, so a repo named 2048 arrives as a number.
  validateSearch: (raw: Record<string, unknown>): { repos?: string } =>
    raw.repos === undefined ? {} : { repos: String(raw.repos) },
  // Links and navigations keep this window's repos. Plain hrefs need withRepos (AppLink does it).
  search: { middlewares: [retainSearchParams(["repos"])] },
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
    // The router writes everything this returns into the URL, so the defaults are left out.
    validateSearch: (raw: Record<string, unknown>) =>
      toBoardParams(parseBoardSearch(raw)),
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
