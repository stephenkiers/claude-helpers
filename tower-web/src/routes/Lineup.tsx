import { CheckLineup } from "../components/CheckLineup";
import { useSnapshot } from "../queries";
import { useNow } from "../useNow";

export function Lineup() {
  const snap = useSnapshot();
  // CheckLineup reads the clock only when it renders, so re-render every second.
  useNow();
  if (!snap.data) return <p className="text-slate-500">Loading.</p>;
  const data = snap.data;
  return (
    <CheckLineup
      hidden={(r) => data.view?.repos?.[r]?.shown === false}
      repos={data.repos}
    />
  );
}
