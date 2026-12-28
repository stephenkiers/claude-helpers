import { Link, Outlet } from "@tanstack/react-router";
import { SlowBadge } from "../components/SlowBadge";
import { useSnapshot } from "../queries";
import { slowRepos } from "../slowReads";

export const MONITOR_TABS = [
  { to: "/monitor/disk", label: "Disk" },
  { to: "/monitor/running", label: "Running" },
  { to: "/monitor/lineup", label: "Lineup" },
  { to: "/monitor/timings", label: "Timings" },
] as const;

export function Monitor() {
  const slow = slowRepos(useSnapshot().data?.timings).length > 0;
  return (
    <section className="space-y-4">
      <h2 className="text-lg font-bold">Monitor</h2>
      <nav
        aria-label="Monitor sections"
        className="flex gap-4 border-b border-slate-300"
      >
        {MONITOR_TABS.map((t) => (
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
            {t.to === "/monitor/timings" && slow && <SlowBadge />}
          </Link>
        ))}
      </nav>
      <Outlet />
    </section>
  );
}
