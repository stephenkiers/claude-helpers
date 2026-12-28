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

async function setup(
  repoMeta: RepoMeta,
  view: { repos: Record<string, { shown?: boolean }> } = { repos: {} },
) {
  await renderInRouter(
    <RepoChips
      repos={["alpha", "beta"]}
      view={view}
      paused={{}}
      repoMeta={repoMeta}
      onToggleShown={vi.fn()}
      onTogglePause={vi.fn()}
    />,
  );
}

const chipName = (repo: string) => screen.getByTestId(`repo-chip-name-${repo}`);
const summary = (repo: string) =>
  chipName(repo).closest("summary") as HTMLElement;
const menu = (repo: string) => chipName(repo).closest("details") as HTMLElement;
const button = (name: string) => screen.getByRole("button", { name });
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

/** Stub fetch so every POST waits; `releases[n](reply)` answers the n-th POST. */
function heldPosts() {
  const releases: ((r: unknown) => void)[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (_url: string, init?: RequestInit) => {
      if (init?.method !== "POST") {
        return {
          ok: true,
          status: 200,
          statusText: "",
          json: async () => ({}),
        };
      }
      return new Promise((resolve) => releases.push(resolve));
    }),
  );
  return releases;
}
const reply = (status: number, body: unknown) => ({
  ok: status < 400,
  status,
  statusText: "",
  json: async () => body,
});

test("T17: a save that fails after the menu closed shows its error when reopened; a later save clears it", async () => {
  const error = "color must be a palette name, #rrggbb or null";
  const releases = heldPosts();
  await setup({ alpha: meta(null), beta: meta(null) });
  await openMenu("alpha");
  await userEvent.click(screen.getByRole("radio", { name: "blue" }));
  await waitFor(() => expect(releases).toHaveLength(1));
  await userEvent.keyboard("{Escape}");
  await waitFor(() => expect(picker("alpha")).toBeNull());

  releases[0]?.(reply(400, { error }));
  await openMenu("alpha");
  expect(await screen.findByRole("alert")).toHaveTextContent(error);

  await userEvent.click(screen.getByRole("radio", { name: "green" }));
  await waitFor(() => expect(releases).toHaveLength(2));
  releases[1]?.(reply(200, {}));
  await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());
});

test("T18: a hidden repo with a colour dims its name; a visible one does not", async () => {
  await setup(
    { alpha: meta("purple"), beta: meta("purple") },
    { repos: { alpha: { shown: false }, beta: { shown: true } } },
  );
  expect(chipName("alpha")).toHaveClass("opacity-50");
  expect(chipName("beta")).not.toHaveClass("opacity-50");
});

test("T19: No colour leaves focus on the first swatch, and Escape returns it to the chip", async () => {
  await setup({ alpha: meta("purple"), beta: meta(null) });
  await openMenu("alpha");
  await userEvent.click(button("No colour"));
  await waitFor(() => expect(screen.getAllByRole("radio")[0]).toHaveFocus());
  await userEvent.keyboard("{Escape}");
  await waitFor(() => expect(summary("alpha")).toHaveFocus());
});

test("T19: Apply leaves focus on the hex input, and Escape returns it to the chip", async () => {
  await setup({ alpha: meta(null), beta: meta(null) });
  await openMenu("alpha");
  await userEvent.click(screen.getByRole("button", { name: "Custom…" }));
  const input = screen.getByRole("textbox", { name: "Hex colour for alpha" });
  await userEvent.type(input, "#abcdef");
  await userEvent.click(button("Apply"));
  await waitFor(() => expect(input).toHaveFocus());
  await userEvent.keyboard("{Escape}");
  await waitFor(() => expect(summary("alpha")).toHaveFocus());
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
