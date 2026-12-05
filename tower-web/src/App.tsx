import {
  QueryClient,
  QueryClientProvider,
  useMutation,
  useQuery,
  useQueryClient,
} from "@tanstack/react-query";
import {
  createRootRoute,
  createRoute,
  createRouter,
  Link,
  Outlet,
  RouterProvider,
  useParams,
  useRouterState,
} from "@tanstack/react-router";
import { useEffect, useRef, useState } from "react";
import {
  controlOrchestrator,
  getSnapshot,
  postCommand,
  setRepoShown,
} from "./api";
import { RepoChips } from "./components/RepoChips";
import {
  createNotifier,
  notificationPermission,
  requestNotificationPermission,
} from "./notify";
import { Board } from "./routes/Board";
import { Disk } from "./routes/Disk";
import { FlowPage } from "./routes/FlowPage";
import { NeedsYou } from "./routes/NeedsYou";
import { Precedents } from "./routes/Precedents";

const queryClient = new QueryClient();

function useSnapshot() {
  return useQuery({
    queryKey: ["snapshot"],
    queryFn: getSnapshot,
    refetchInterval: 5000,
  });
}

const tabs = [
  { to: "/", label: "Needs you" },
  { to: "/board", label: "Board" },
  { to: "/precedents", label: "Precedents" },
  { to: "/disk", label: "Disk" },
] as const;

function Layout() {
  const qc = useQueryClient();
  const snap = useSnapshot();
  const refresh = () => qc.invalidateQueries({ queryKey: ["snapshot"] });
  const shown = useMutation({
    mutationFn: (v: { repo: string; shown: boolean }) =>
      setRepoShown(v.repo, v.shown),
    onSuccess: refresh,
  });
  const pause = useMutation({
    mutationFn: (v: { repo: string; paused: boolean }) =>
      postCommand(v.repo, "pause", { paused: v.paused }),
    onSuccess: refresh,
  });
  const control = useMutation({
    mutationFn: (v: {
      repo: string;
      action: "start" | "stop";
      repoRoot?: string;
    }) => controlOrchestrator(v.repo, v.action, v.repoRoot),
    onSuccess: refresh,
  });
  const data = snap.data;
  const onBoard = useRouterState({
    select: (s) => s.location.pathname === "/board",
  });
  const [permission, setPermission] = useState(notificationPermission);
  const notifier = useRef(createNotifier());
  useEffect(() => {
    if (data) notifier.current.update(data);
  }, [data]);
  return (
    <div className="space-y-4 p-6">
      <div className="mx-auto max-w-4xl space-y-4">
        {data?.dry_run === true && (
          <div
            role="status"
            className="rounded bg-amber-300 px-3 py-2 text-center font-bold"
          >
            DRY RUN: commands are recorded but nothing is executed
          </div>
        )}
        <h1 className="text-xl font-semibold">Tower</h1>
        {permission === "default" && (
          <button
            type="button"
            className="rounded border border-slate-400 px-3 py-1 text-sm"
            onClick={async () =>
              setPermission(await requestNotificationPermission())
            }
          >
            Enable notifications
          </button>
        )}
        {data && (
          <RepoChips
            repos={data.repos}
            view={data.view}
            paused={data.paused ?? {}}
            orchestrators={data.orchestrators}
            onToggleShown={(repo, s) => shown.mutate({ repo, shown: s })}
            onTogglePause={(repo, p) => pause.mutate({ repo, paused: p })}
            onControl={(repo, action, repoRoot) =>
              control.mutate({ repo, action, repoRoot })
            }
          />
        )}
        {shown.isError && (
          <p role="alert" className="text-sm text-red-700">
            Could not change what Needs you shows: {shown.error.message}
          </p>
        )}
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
              className="px-1 py-2"
              activeProps={{
                className: "px-1 py-2 border-b-2 border-blue-600",
              }}
              activeOptions={{ exact: true }}
            >
              {t.label}
            </Link>
          ))}
        </nav>
      </div>
      <div className={onBoard ? "w-full" : "mx-auto max-w-4xl"}>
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

function FlowRoute() {
  const { repo, flow } = useParams({ strict: false });
  if (!repo || !flow) return <p className="text-slate-500">No such flow.</p>;
  return <FlowPage repo={repo} flow={flow} />;
}

const rootRoute = createRootRoute({ component: Layout });
const routeTree = rootRoute.addChildren([
  createRoute({
    getParentRoute: () => rootRoute,
    path: "/",
    component: NeedsYouRoute,
  }),
  createRoute({
    getParentRoute: () => rootRoute,
    path: "/board",
    component: Board,
  }),
  createRoute({
    getParentRoute: () => rootRoute,
    path: "/flow/$repo/$flow",
    component: FlowRoute,
  }),
  createRoute({
    getParentRoute: () => rootRoute,
    path: "/precedents",
    component: Precedents,
  }),
  createRoute({
    getParentRoute: () => rootRoute,
    path: "/disk",
    component: Disk,
  }),
]);

const router = createRouter({ routeTree });

declare module "@tanstack/react-router" {
  interface Register {
    router: typeof router;
  }
}

export function App() {
  return (
    <QueryClientProvider client={queryClient}>
      <RouterProvider router={router} />
    </QueryClientProvider>
  );
}
