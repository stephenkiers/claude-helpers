import { useSnapshot } from "../queries";

/**
 * The repos the top bar currently shows, in snapshot order. Every tab reads this instead of keeping
 * its own repo picker, so hiding a repo in the bar hides it everywhere.
 */
export function useShownRepos(): { repos: string[]; loaded: boolean } {
  const snap = useSnapshot();
  const data = snap.data;
  const repos = (data?.repos ?? []).filter(
    (r) => data?.view?.repos?.[r]?.shown !== false,
  );
  return { repos, loaded: data !== undefined };
}
