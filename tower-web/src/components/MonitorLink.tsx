import { Link, useRouterState } from "@tanstack/react-router";
import { SlowBadge } from "./SlowBadge";

const gearClasses =
  "shrink-0 rounded border border-slate-300 p-1.5 text-slate-700 hover:bg-slate-100";

export function MonitorLink({ slow }: { slow: boolean }) {
  const pathname = useRouterState({ select: (s) => s.location.pathname });
  const current = pathname === "/monitor" || pathname.startsWith("/monitor/");
  return (
    <Link
      to={slow ? "/monitor/timings" : "/monitor/disk"}
      title="Monitor"
      aria-current={current ? "page" : undefined}
      className={
        current
          ? "flex shrink-0 items-center gap-1 rounded border border-blue-600 p-1.5 text-sm text-slate-700 hover:bg-slate-100"
          : `${gearClasses} flex items-center gap-1 text-sm`
      }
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
        <rect x="3" y="4" width="18" height="16" rx="2" />
        <path d="M7 9l3 3-3 3" />
        <path d="M13 15h4" />
      </svg>
      Monitor
      {slow && <SlowBadge />}
    </Link>
  );
}
