import { isRepoColor } from "./repoColors";

export function RepoPill(props: { repo: string; color?: string | null }) {
  const c = isRepoColor(props.color) ? props.color : "slate";

  return (
    <span
      data-testid={`repo-pill-${props.repo}`}
      data-color={c}
      className="relative z-10 inline-block rounded px-1.5 text-xs font-medium"
      style={{
        backgroundColor: `var(--repo-${c}-bg)`,
        color: `var(--repo-${c}-fg)`,
        border: `1px solid var(--repo-${c}-fg)`,
      }}
    >
      {props.repo}
    </span>
  );
}
