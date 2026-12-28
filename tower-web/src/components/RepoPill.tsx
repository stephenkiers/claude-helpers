import { colorStyle, isHexColor, isRepoColor } from "./repoColors";

export function RepoPill(props: { repo: string; color?: string | null }) {
  const dataColor =
    isRepoColor(props.color) || isHexColor(props.color)
      ? props.color
      : "slate";

  return (
    <span
      data-testid={`repo-pill-${props.repo}`}
      data-color={dataColor}
      className="inline-block rounded px-1.5 text-xs font-medium"
      style={colorStyle(props.color)}
    >
      {props.repo}
    </span>
  );
}
