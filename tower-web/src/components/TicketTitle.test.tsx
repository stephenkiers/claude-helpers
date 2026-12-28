import { render, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import {
  TicketTitle,
  type TicketTitleProps,
  ticketTitleText,
} from "./TicketTitle";

const LINK_CLASS = "text-blue-700 underline";
const HREF = "https://github.com/acme/alpha/issues/12";

function renderTitle(props: TicketTitleProps) {
  return render(<TicketTitle {...props} />).container;
}

test("card is a medium-weight div holding the title", () => {
  const box = renderTitle({ variant: "card", title: "Fix it" });
  expect(box.innerHTML).toBe('<div class="font-medium">Fix it</div>');
});

test("row is a truncated span with the title as its tooltip", () => {
  const box = renderTitle({ variant: "row", title: "Fix it" });
  expect(box.children).toHaveLength(1);
  const span = box.firstElementChild as HTMLElement;
  expect(span.tagName).toBe("SPAN");
  expect(span).toHaveClass("block", "min-w-0", "truncate", "font-semibold");
  expect(span).toHaveAttribute("title", "Fix it");
  expect(span.textContent).toBe("Fix it");
});

test.each<[TicketTitleProps, string]>([
  [{ variant: "plain", issue: 12, title: "Fix it" }, "#12 Fix it"],
  [
    { variant: "drawer", repo: "alpha", issue: 12, title: "Fix it" },
    "alpha #12: Fix it",
  ],
])("$variant is bare text with no wrapper", (props, text) => {
  const box = renderTitle(props);
  expect(box.children).toHaveLength(0);
  expect(box.textContent).toBe(text);
});

const linked: [TicketTitleProps, string][] = [
  [
    { variant: "flow", repo: "alpha", issue: 12, title: "Fix it", href: HREF },
    "alpha #12: Fix it",
  ],
  [{ variant: "link", issue: 12, title: "Fix it", href: HREF }, "#12 Fix it"],
];

test.each(linked)("$variant links only #12, with no wrapper", (props, text) => {
  const box = renderTitle(props);
  expect(box.textContent).toBe(text);
  const link = screen.getByRole("link");
  expect(link.textContent).toBe("#12");
  expect(link).toHaveAttribute("href", HREF);
  expect(link).toHaveAttribute("class", LINK_CLASS);
  expect(box.children).toHaveLength(1);
  expect(box.firstElementChild).toBe(link);
});

test.each(linked)(
  "$variant with a null href shows #12 in a span, not a link",
  (props, text) => {
    const box = renderTitle({ ...props, href: null } as TicketTitleProps);
    expect(box.textContent).toBe(text);
    expect(screen.queryByRole("link")).not.toBeInTheDocument();
    expect(box.children).toHaveLength(1);
    expect(box.firstElementChild?.tagName).toBe("SPAN");
    expect(box.firstElementChild?.textContent).toBe("#12");
  },
);

test.each<[string, number | null, string | null | undefined, RegExp]>([
  ["an issue and a title", 12, "Fix it", /^#12 Fix it$/],
  ["no issue", null, "Fix it", /^my-flow Fix it$/],
  ["an empty title", 12, "", /^#12$/],
  ["a null title", 12, null, /^#12$/],
  ["no title and no issue", null, undefined, /^my-flow$/],
])(
  "lineup puts the whole text in one link: %s",
  (_case, issue, title, text) => {
    const box = renderTitle({
      variant: "lineup",
      issue,
      name: "my-flow",
      title,
      href: HREF,
    });
    const link = screen.getByRole("link");
    expect(link).toHaveTextContent(text);
    expect(link.textContent).toBe(box.textContent);
    expect(link).toHaveAttribute("href", HREF);
    expect(link).toHaveAttribute("class", LINK_CLASS);
  },
);

const MARKUP = "<b>bold</b>";

test.each<TicketTitleProps>([
  { variant: "card", title: MARKUP },
  { variant: "row", title: MARKUP },
  { variant: "plain", issue: 12, title: MARKUP },
  { variant: "drawer", repo: "alpha", issue: 12, title: MARKUP },
  { variant: "flow", repo: "alpha", issue: 12, title: MARKUP, href: HREF },
  { variant: "link", issue: 12, title: MARKUP, href: HREF },
  { variant: "lineup", issue: 12, name: "my-flow", title: MARKUP, href: HREF },
])("$variant shows markup in a title as text", (props) => {
  const box = renderTitle(props);
  expect(box.textContent).toContain(MARKUP);
  expect(box.querySelector("b")).toBeNull();
});

test("ticketTitleText returns the plain title and the repo label", () => {
  expect(
    ticketTitleText({ repo: "alpha", issue: 12, title: "Fix it" }),
  ).toEqual({
    title: "Fix it",
    label: "alpha #12",
  });
});
