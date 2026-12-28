import type { CSSProperties } from "react";
import { type Marker, markerText } from "../ticketStatus";
import type { NeedsYouKind } from "../types";

function solid(kind: string): CSSProperties {
  return {
    backgroundColor: `var(--st-${kind}-bg)`,
    color: `var(--st-${kind}-fg)`,
  };
}

const NEEDS_STYLE: Record<NeedsYouKind, CSSProperties> = {
  problem: solid("problem"),
  decision: solid("decision"),
  merge: solid("merge"),
  information: solid("information"),
  // Human steps wait for a person like a decision does, so they share its colours.
  your_steps: solid("decision"),
};

const BLOCKED_STYLE: CSSProperties = {
  ...solid("blocked"),
  borderColor: "currentColor",
};

/** A ticket's status chip: solid for what needs you, a grey outline for Blocked, nothing for none. */
export function StatusChip({
  marker,
  testId,
}: {
  marker: Marker;
  testId?: string;
}) {
  const text = markerText(marker);
  if (text === null || marker.tag === "none") return null;
  return (
    <span
      data-testid={testId}
      className="inline-flex items-center gap-1 rounded border border-transparent px-1 text-xs font-medium"
      style={
        marker.tag === "blocked" ? BLOCKED_STYLE : NEEDS_STYLE[marker.kind]
      }
    >
      <span aria-hidden="true">{text.icon}</span>
      {text.word}
    </span>
  );
}
