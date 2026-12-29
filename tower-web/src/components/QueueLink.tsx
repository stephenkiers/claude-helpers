import { useCheckQueue } from "../queries";
import { useWindowViewContext, withRepos } from "../windowView";
import { isHiddenTicket } from "./CheckLineup";

export function QueueLink({
  hidden,
  repos,
}: {
  hidden: (repo: string) => boolean;
  repos: string[];
}) {
  const q = useCheckQueue();
  const view = useWindowViewContext();
  let text: string;
  if (q.isError) {
    text = "Queue unavailable";
  } else if (!q.data) {
    text = "Queue: loading";
  } else {
    const shown = q.data.filter((t) => !isHiddenTicket(t, hidden, repos));
    const running = shown.filter((t) => t.state === "running").length;
    const waiting = shown.filter((t) => t.state === "waiting").length;
    text = `Queue: ${running} running, ${waiting} waiting`;
  }
  return (
    <a
      href={withRepos("/monitor/lineup", view)}
      className="text-sm text-blue-700 underline"
    >
      {text}
    </a>
  );
}
