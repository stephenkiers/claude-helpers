import { issueUrl } from "../links";

export function IssueLink(props: {
  issue: number;
  base?: string | null;
  title?: string;
}) {
  const { issue, base, title } = props;

  if (typeof base === "string" && base.startsWith("https://")) {
    return (
      <a
        href={issueUrl(base, issue)}
        target="_blank"
        rel="noreferrer"
        title={title}
        className="relative z-10 underline"
      >
        #{issue}
      </a>
    );
  }

  return <span title={title}>#{issue}</span>;
}
