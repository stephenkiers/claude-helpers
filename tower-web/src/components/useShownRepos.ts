import { useQuery } from "@tanstack/react-query";
import { getSnapshot } from "../api";

/**
 * The repos the top bar currently shows, in snapshot order. Every tab reads this instead of keeping
 * its own repo picker, so hiding a repo in the bar hides it everywhere.
 */
export function useShownRepos(): { repos: string[]; loaded: boolean } {
  const snap = useQuery({ queryKey: ["snapshot"], queryFn: getSnapshot });
  const data = snap.data;
  const repos = (data?.repos ?? []).filter(
    (r) => data?.view?.repos?.[r]?.shown !== false,
  );
  return { repos, loaded: data !== undefined };
}
