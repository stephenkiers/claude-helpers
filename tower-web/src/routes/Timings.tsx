import { TimingsFooter } from "../components/TimingsFooter";
import { useSnapshot } from "../queries";

export function Timings() {
  const snap = useSnapshot();
  if (!snap.data) return <p className="text-slate-500">Loading.</p>;
  return <TimingsFooter timings={snap.data.timings} />;
}
