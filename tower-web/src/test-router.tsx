import {
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
  RouterProvider,
} from "@tanstack/react-router";
import { render } from "@testing-library/react";
import type { ReactNode } from "react";

/** Render `ui` inside a minimal memory-history router so TanStack `Link`s work in tests. */
export async function renderInRouter(ui: ReactNode) {
  const rootRoute = createRootRoute({ component: () => <>{ui}</> });
  const orchestrators = createRoute({
    getParentRoute: () => rootRoute,
    path: "/orchestrators",
    component: () => <p>manage page</p>,
  });
  const router = createRouter({
    routeTree: rootRoute.addChildren([orchestrators]),
    history: createMemoryHistory({ initialEntries: ["/"] }),
  });
  await router.load();
  return render(<RouterProvider router={router} />);
}
