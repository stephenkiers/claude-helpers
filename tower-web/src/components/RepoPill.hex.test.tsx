import { render, screen } from "@testing-library/react";
import { expect, test } from "vitest";
import { RepoPill } from "./RepoPill";

test("a hex colour fills the pill with that colour and readable text", () => {
  render(<RepoPill repo="widgets" color="#123456" />);
  const pill = screen.getByTestId("repo-pill-widgets");
  expect(pill.style.backgroundColor).toBe("rgb(18, 52, 86)");
  expect(pill.style.color).toBe("rgb(255, 255, 255)");
  expect(pill).toHaveAttribute("data-color", "#123456");
});

test.each(["#12345", "#gggggg", "123456", "chartreuse"])(
  "the invalid colour %s falls back to slate",
  (color) => {
    render(<RepoPill repo="widgets" color={color} />);
    expect(screen.getByTestId("repo-pill-widgets")).toHaveAttribute(
      "data-color",
      "slate",
    );
  },
);
