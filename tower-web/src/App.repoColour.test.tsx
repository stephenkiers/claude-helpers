import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, expect, test, vi } from "vitest";
import { App } from "./App";
import type { Snapshot } from "./types";

afterEach(() => vi.unstubAllGlobals());

const snapshot: Snapshot = {
  repos: ["alpha"],
  view: { repos: { alpha: { color: "#123456" } } },
  flows: {},
  needs: { top: [], rest: {} },
  counts: {},
  repo_meta: { alpha: { color: "#123456", issue_url_base: null } },
};

test("T17: a repo's custom colour from the snapshot reaches its chip and picker", async () => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async (url: string) =>
      url === "/api/snapshot"
        ? new Response(JSON.stringify(snapshot), { status: 200 })
        : new Response("{}", { status: 500 }),
    ),
  );
  render(<App />);

  const name = await screen.findByTestId("repo-chip-name-alpha");
  expect(name.style.backgroundColor).toBe("rgb(18, 52, 86)");

  await userEvent.click(name.closest("summary") as HTMLElement);
  expect(
    await screen.findByTestId("repo-colour-custom-alpha"),
  ).toHaveTextContent("#123456");
});
