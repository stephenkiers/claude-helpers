import type { TicketLink } from "./types";

/**
 * https://github.com/<owner>/<repo>/issues/<n> from an issue URL base. The base may end in
 * "/issues/" (the server's issue_url_base shape) or be the bare repo URL.
 */
export function issueUrl(base: string, issue: number): string {
  const root = base.replace(/\/issues\/?$/, "").replace(/\/+$/, "");
  return `${root}/issues/${issue}`;
}

/** https://github.com/<owner>/<repo>/issues/<n>, derived from the PR link; null when there is none. */
export function issueUrlFromPr(
  pr: string | null,
  issue: number,
): string | null {
  const m = pr
    ? /^(https:\/\/github\.com\/[^/]+\/[^/]+)\/pull\//.exec(pr)
    : null;
  return m ? `${m[1]}/issues/${issue}` : null;
}

/** The PR link of a flow: a bare string, or an object with a url. null when there is none. */
export function prUrl(pr: unknown): string | null {
  if (typeof pr === "string") return pr || null;
  if (
    pr &&
    typeof pr === "object" &&
    typeof (pr as { url?: unknown }).url === "string"
  )
    return (pr as { url: string }).url;
  return null;
}

/** A flow's page: /flow/<repo>/<flow>, both parts encoded. */
export function flowUrl(repo: string, flow: string): string {
  return `/flow/${encodeURIComponent(repo)}/${encodeURIComponent(flow)}`;
}

/** The linked ticket's flow page, else its GitHub issue when the repo key is <owner>.<name> or issue_url_base is known. */
export function ticketHref(
  repo: string,
  link: TicketLink,
  issueUrlBase: string | null = null,
): string | null {
  if (link.has_flow) return flowUrl(repo, link.flow ?? String(link.issue));
  if (issueUrlBase) return issueUrl(issueUrlBase, link.issue);
  const m = /^([^.]+)\.(.+)$/.exec(repo);
  return m ? `https://github.com/${m[1]}/${m[2]}/issues/${link.issue}` : null;
}
