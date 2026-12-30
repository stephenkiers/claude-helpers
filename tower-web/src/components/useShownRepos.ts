import { useSnapshot } from "../queries";

/**
 * The repos this window currently shows, in snapshot order. Every tab reads this instead of keeping
 * its own repo picker, so hiding a repo in the bar hides it on every tab of this window.
 */
export function useShownRepos(): { repos: string[]; loaded: boolean } {
  const snap = useSnapshot();
  const data = snap.data;
  const repos = (data?.repos ?? []).filter(
    (r) => data?.view?.repos?.[r]?.shown !== false,
  );
  return { repos, loaded: data !== undefined };
}
