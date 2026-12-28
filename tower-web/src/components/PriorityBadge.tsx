import { type Band, band } from "../priority";
import type { Priority, PriorityReason } from "../types";

const BAND_CLASS: Record<Band, string> = {
  urgent: "bg-red-100 text-red-800",
  high: "bg-amber-100 text-amber-800",
  normal: "bg-slate-100 text-slate-700",
  low: "bg-slate-50 text-slate-500",
};

/**
 * A ticket's priority: the effective number (after inheritance, when a reason is given), its band,
 * and where any inherited part came from. Renders sibling spans; the caller supplies the wrapper.
 */
export function PriorityBadge({
  priority,
  reason,
  testId,
}: {
  priority: Priority;
  reason?: PriorityReason;
  testId?: string;
}) {
  const shown = reason ? reason.effective : priority;
  const b = band(shown);
  const raised = reason !== undefined && reason.effective > reason.own;
  return (
    <>
      <span
        data-testid={testId}
        className="rounded bg-slate-100 px-1 text-slate-700"
      >
        {shown}
      </span>
      <span
        data-testid="priority-band"
        className={`rounded px-1 ${BAND_CLASS[b]}`}
      >
        {b}
      </span>
      {raised && reason ? (
        <span data-testid="priority-reason" className="text-xs text-slate-500">
          raised from {reason.own}
          {reason.inherited_from.length > 0
            ? ` by ${reason.inherited_from.map((n) => `#${n}`).join(", ")}`
            : ""}
        </span>
      ) : null}
    </>
  );
}
