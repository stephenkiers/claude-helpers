// The Board's last URL in this browser tab, so "‹ Board" goes back to the same filters.
const KEY = "tower:board-href";

function isBoardHref(href: string | null): href is string {
  return href !== null && /^\/board(?=$|[?#])/.test(href);
}

export function saveBoardHref(href: string): void {
  if (!isBoardHref(href)) return;
  try {
    sessionStorage.setItem(KEY, href);
  } catch {
    // No storage: the link falls back to the plain Board.
  }
}

export function boardHref(): string {
  try {
    const saved = sessionStorage.getItem(KEY);
    return isBoardHref(saved) ? saved : "/board";
  } catch {
    return "/board";
  }
}
