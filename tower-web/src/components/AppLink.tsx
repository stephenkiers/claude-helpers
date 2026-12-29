import { useRouter } from "@tanstack/react-router";
import type { AnchorHTMLAttributes, MouseEvent } from "react";
import { isInApp, useWindowViewContext, withRepos } from "../windowView";

/**
 * An `<a href>` that opens Tower's own pages without reloading the app. Modified clicks, external links,
 * and links with a `target` or `download` are left to the browser, and so is every click when there is no router.
 * The page it opens shows the same repos as this window.
 */
export function AppLink(
  props: AnchorHTMLAttributes<HTMLAnchorElement> & { href: string },
) {
  const { href: plainHref, onClick, children, ...rest } = props;
  const href = withRepos(plainHref, useWindowViewContext());
  // Typed as always set, but undefined or null outside a RouterProvider (many component tests).
  const router = useRouter({ warn: false }) as
    | ReturnType<typeof useRouter>
    | null
    | undefined;

  function follow(ev: MouseEvent<HTMLAnchorElement>) {
    onClick?.(ev);
    if (ev.defaultPrevented || !router || !isInApp(href)) return;
    if (ev.button !== 0 || ev.metaKey || ev.ctrlKey || ev.shiftKey || ev.altKey)
      return;
    if (rest.target && rest.target !== "_self") return;
    if (rest.download !== undefined) return;
    ev.preventDefault();
    router.history.push(href);
  }

  return (
    <a {...rest} href={href} onClick={follow}>
      {children}
    </a>
  );
}
