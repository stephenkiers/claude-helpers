import { screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { renderInRouter } from "../test-router";
import { RepoChips } from "./RepoChips";

beforeEach(() => {
  vi.stubGlobal(
    "fetch",
    vi.fn(async () => ({
      ok: true,
      status: 200,
      statusText: "",
      json: async () => ({}),
    })),
  );
});
afterEach(() => vi.unstubAllGlobals());

type RepoMeta = NonNullable<Parameters<typeof RepoChips>[0]["repoMeta"]>;

const meta = (color: RepoMeta[string]["color"]) => ({
  color,
  issue_url_base: null,
});

async function setup(repoMeta: RepoMeta) {
  await renderInRouter(
    <RepoChips
      repos={["alpha", "beta"]}
      view={{ repos: {} }}
      paused={{}}
      repoMeta={repoMeta}
      onToggleShown={vi.fn()}
      onTogglePause={vi.fn()}
    />,
  );
}

const chipName = (repo: string) =>
  screen.getByTestId(`repo-chip-name-${repo}`);
const summary = (repo: string) => chipName(repo).closest("summary")!;
const menu = (repo: string) => chipName(repo).closest("details")!;
const picker = (repo: string) =>
  screen.queryByTestId(`repo-colour-picker-${repo}`);

async function openMenu(repo: string) {
  await userEvent.click(summary(repo));
  await screen.findByTestId(`repo-colour-picker-${repo}`);
}

async function openCustom() {
  await userEvent.click(screen.getByRole("button", { name: "Custom…" }));
  return screen.getByRole("textbox", { name: "Hex colour for alpha" });
}

test("T14: only an open menu has a picker, and using it leaves the menu open", async () => {
  await setup({ alpha: meta("purple"), beta: meta("green") });
  expect(picker("alpha")).toBeNull();
  expect(picker("beta")).toBeNull();

  await openMenu("alpha");
  expect(picker("beta")).toBeNull();
  expect(screen.getByRole("radio", { name: "purple" })).toBeChecked();

  await userEvent.click(screen.getByRole("radio", { name: "blue" }));
  expect(menu("alpha")).toHaveAttribute("open");
  const input = await openCustom();
  expect(menu("alpha")).toHaveAttribute("open");
  await userEvent.click(input);
  expect(menu("alpha")).toHaveAttribute("open");
  expect(picker("alpha")).not.toBeNull();
});

test("T15: Escape closes the menu, focuses its summary and discards the typed hex", async () => {
  await setup({ alpha: meta("#123456") });
  await openMenu("alpha");
  const input = await openCustom();
  await userEvent.clear(input);
  await userEvent.type(input, "#abcdef");

  await userEvent.keyboard("{Escape}");
  expect(menu("alpha")).not.toHaveAttribute("open");
  await waitFor(() => expect(summary("alpha")).toHaveFocus());
  await waitFor(() => expect(picker("alpha")).toBeNull());

  await openMenu("alpha");
  expect(await openCustom()).toHaveValue("#123456");
});

test.each([
  ["#123456", "rgb(18, 52, 86)", "rgb(255, 255, 255)"],
  ["#fafad2", "rgb(250, 250, 210)", "rgb(0, 0, 0)"],
] as const)(
  "T16: the chip name is filled with %s and readable text",
  async (hex, background, text) => {
    await setup({ alpha: meta(hex), beta: meta(null) });
    expect(chipName("alpha").style.backgroundColor).toBe(background);
    expect(chipName("alpha").style.color).toBe(text);
    expect(chipName("beta").style.backgroundColor).toBe("");
  },
);
