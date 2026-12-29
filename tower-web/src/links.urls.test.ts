import { expect, test } from "vitest";
import { flowUrl, issueUrlFromPr, ticketHref, ticketUrl } from "./links";

test.each([
  ["https://github.com/o/r/pull/9", "https://github.com/o/r/issues/5"],
  [null, null],
  ["https://gitlab.com/o/r/pull/9", null],
  ["not a url", null],
])("issueUrlFromPr(%s) is %s", (pr, expected) => {
  expect(issueUrlFromPr(pr, 5)).toBe(expected);
});

test("flowUrl encodes the repo and the flow", () => {
  expect(flowUrl("a b/c", "5-x#y?")).toBe("/flow/a%20b%2Fc/5-x%23y%3F");
});

test("ticketUrl encodes the repo and adds only the given params", () => {
  expect(ticketUrl("a b/c", 5)).toBe("/ticket/a%20b%2Fc/5");
  expect(ticketUrl("a", 5, { tab: "journal", flow: "5-x#y" })).toBe(
    "/ticket/a/5?tab=journal&flow=5-x%23y",
  );
});

// The shape the server sends in repo_meta.issue_url_base: it ends in /issues/.
const BASE = "https://github.com/acme/alpha/issues/";
const withFlow = { issue: 5, has_flow: true, flow: "5-a b" };
const noFlow = { issue: 5, has_flow: false, flow: null };

test.each([
  ["the ticket page for a flow", "o.r", withFlow, BASE, "/ticket/o.r/5"],
  [
    "the ticket page for a stage",
    "o.r",
    { ...noFlow, stage: "launched" },
    BASE,
    "/ticket/o.r/5",
  ],
  [
    "the ticket page for a queued ticket",
    "o.r",
    { ...noFlow, queued: true },
    BASE,
    "/ticket/o.r/5",
  ],
  ["then the issue URL base", "o.r", noFlow, BASE, `${BASE}5`],
  [
    "then an <owner>.<name> repo key",
    "o.r",
    noFlow,
    null,
    "https://github.com/o/r/issues/5",
  ],
  ["else nothing", "alpha", noFlow, null, null],
])("ticketHref gives %s", (_name, repo, link, base, expected) => {
  expect(ticketHref(repo, link, base)).toBe(expected);
});
