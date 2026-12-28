import { render } from "@testing-library/react";
import { expect, test } from "vitest";
import { RichText } from "./RichText";

test("bold renders, code inside it included, and globs stay as written", () => {
  const { container } = render(
    <RichText text="**Why `x` fails:** see src/**/*.ts and lib/**/y, `a ** b`." />,
  );
  expect(container.querySelector("strong")).toHaveTextContent("Why x fails:");
  expect(container.querySelectorAll("strong")).toHaveLength(1);
  expect(container).toHaveTextContent("src/**/*.ts and lib/**/y, a ** b.");
});
