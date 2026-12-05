export function RepoChips(props: {
  repos: string[];
  view: { repos: Record<string, { shown?: boolean }> };
  paused: Record<string, boolean>;
  onToggleShown: (repo: string, shown: boolean) => void;
  onTogglePause: (repo: string, paused: boolean) => void;
}) {
  const { repos, view, paused, onToggleShown, onTogglePause } = props;
  return (
    <div className="flex flex-wrap gap-2">
      {repos.map((repo) => {
        const shown = view.repos[repo]?.shown !== false;
        const isPaused = paused[repo] === true;
        return (
          <span
            key={repo}
            className="inline-flex items-center gap-2 rounded-full border border-slate-300 px-3 py-1 text-sm"
          >
            <span>{repo}</span>
            <button
              type="button"
              className="underline"
              onClick={() => onToggleShown(repo, !shown)}
            >
              {shown ? `Hide ${repo}` : `Show ${repo}`}
            </button>
            <button
              type="button"
              className="underline"
              onClick={() => onTogglePause(repo, !isPaused)}
            >
              {isPaused ? `Resume ${repo}` : `Pause ${repo}`}
            </button>
          </span>
        );
      })}
    </div>
  );
}
