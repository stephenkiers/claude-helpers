import { AppLink } from "../components/AppLink";
import { FlowDetail } from "../components/FlowDetail";
import { boardHref } from "./board/boardReturn";

/** /flow/<repo>/<flow> for a flow with no ticket page to go to (unknown or unreadable). */
export function FlowPage({ repo, flow }: { repo: string; flow: string }) {
  return (
    <div className="space-y-3">
      <AppLink className="text-sm text-blue-700 underline" href={boardHref()}>
        ‹ Board
      </AppLink>
      <FlowDetail repo={repo} flow={flow} />
    </div>
  );
}
