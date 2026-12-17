import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen } from "@testing-library/react";
import { expect, test, vi } from "vitest";
import { getRef } from "../api";
import { RefRepo } from "./RefLink";
import { RichText } from "./RichText";
import { segments } from "./refs";

vi.mock("../api", () => ({ getRef: vi.fn() }));

const found = (text: string) =>
  segments(text).flatMap((s) =>
    s.type === "ref" ? [[s.text, s.target, s.number, s.bare]] : [],
  );

test("finds short, worded, cross-repo and bare references", () => {
  expect(found("See #7, PR 12 and widgets#34, acme/gears#5, or 1135.")).toEqual(
    [
      ["#7", "", 7, false],
      ["PR 12", "", 12, false],
      ["widgets#34", "widgets", 34, false],
      ["acme/gears#5", "acme/gears", 5, false],
      ["1135", "", 1135, true],
    ],
  );
});

test("leaves dates, versions, amounts and short numbers alone", () => {
  expect(found("3 files, v1.25, 2026-12-14, 90%, $400, 12:30, 300s")).toEqual(
    [],
  );
});

test("a URL drops its sentence punctuation", () => {
  expect(segments("(see https://x.test/pull/9).")[1]).toEqual({
    type: "url",
    text: "https://x.test/pull/9",
  });
});

test("links only real numbers, and a bare one only while open", async () => {
  vi.mocked(getRef).mockImplementation(async (_repo, _target, number) => ({
    ref:
      number === 404
        ? null
        : { url: `https://x.test/${number}`, open: number !== 20, title: "" },
  }));
  render(
    <QueryClientProvider client={new QueryClient()}>
      <RefRepo.Provider value="widgets">
        <RichText text="#20 then 20, 30 and #404" />
      </RefRepo.Provider>
    </QueryClientProvider>,
  );
  await screen.findByRole("link", { name: "30" });
  expect(screen.getAllByRole("link").map((a) => a.textContent)).toEqual([
    "#20",
    "30",
  ]);
});
