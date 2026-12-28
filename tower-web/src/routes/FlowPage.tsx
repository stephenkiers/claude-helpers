import { AppLink } from "../components/AppLink";
import { FlowDetail } from "../components/FlowDetail";

/** /flow/<repo>/<flow>: the same detail as the Board drawer, as a page that survives a reload. */
export function FlowPage({ repo, flow }: { repo: string; flow: string }) {
  return (
    <div className="space-y-3">
      <AppLink className="text-sm text-blue-700 underline" href="/board">
        Back to the board
      </AppLink>
      <FlowDetail repo={repo} flow={flow} />
    </div>
  );
}
