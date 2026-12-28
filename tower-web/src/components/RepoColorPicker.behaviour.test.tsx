import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { afterEach, expect, test, vi } from "vitest";
import { RepoColorPicker } from "./RepoColorPicker";

afterEach(() => vi.unstubAllGlobals());

const reply = (status: number, body: unknown) => ({
  ok: status < 400,
  status,
  statusText: "",
  json: async () => body,
});

/** Stub fetch. Records every POST body; with `hold`, each POST stays open until its release is called. */
function server(
  opts: { hold?: boolean; status?: number; body?: unknown } = {},
) {
  const posts: unknown[] = [];
  const release: (() => void)[] = [];
  vi.stubGlobal(
    "fetch",
    vi.fn(async (_url: string, init?: RequestInit) => {
      const res = reply(opts.status ?? 200, opts.body ?? {});
      if (init?.method !== "POST") return res;
      posts.push(JSON.parse(String(init.body)));
      if (!opts.hold) return res;
      return new Promise((resolve) => release.push(() => resolve(res)));
    }),
  );
  return { posts, release };
}

function show(ui: ReactNode) {
  const client = new QueryClient({
    defaultOptions: { mutations: { retry: false } },
  });
  return render(ui, {
    wrapper: ({ children }) => (
      <QueryClientProvider client={client}>{children}</QueryClientProvider>
    ),
  });
}

/** Give a request that should not happen time to start. */
const settle = () => new Promise((r) => setTimeout(r, 20));
const radio = (name: string, root?: HTMLElement) =>
  (root ? within(root) : screen).getByRole("radio", { name });
const button = (name: string) => screen.getByRole("button", { name });

async function openCustom() {
  await userEvent.click(button("Custom…"));
  return screen.getByRole("textbox", { name: "Hex colour for alpha" });
}

async function typeDraft(text: string) {
  const input = await openCustom();
  await userEvent.clear(input);
  await userEvent.type(input, text);
  return input;
}

test.each(["Enter", "Apply"])(
  "T9: Custom… focuses an input holding the current hex, and %s sends it lowercased",
  async (how) => {
    const { posts } = server();
    show(<RepoColorPicker repo="alpha" current="#123456" />);
    expect(button("Custom…")).toHaveAttribute("aria-expanded", "false");
    const input = await openCustom();
    expect(button("Custom…")).toHaveAttribute("aria-expanded", "true");
    await waitFor(() => expect(input).toHaveFocus());
    expect(input).toHaveValue("#123456");
    await userEvent.clear(input);
    await userEvent.type(input, "#AABBCC");
    await settle();
    expect(posts).toEqual([]);
    if (how === "Enter") await userEvent.type(input, "{Enter}");
    else await userEvent.click(button("Apply"));
    await settle();
    expect(posts).toStrictEqual([{ repo: "alpha", color: "#aabbcc" }]);
  },
);

test("T10: an incomplete hex shows a hint and sends nothing", async () => {
  const { posts } = server();
  show(<RepoColorPicker repo="alpha" current={null} />);
  await typeDraft("#12{Enter}");
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Enter a hex colour like #1a7f5c",
  );
  await settle();
  expect(posts).toEqual([]);
});

test("T10: a server 400 shows its message and keeps the typed text", async () => {
  const error = "color must be a palette name, #rrggbb or null";
  server({ status: 400, body: { error } });
  show(<RepoColorPicker repo="alpha" current={null} />);
  const input = await typeDraft("#AABBCC{Enter}");
  expect(await screen.findByRole("alert")).toHaveTextContent(error);
  expect(input).toHaveValue("#AABBCC");
});

test("T11: while a save is in flight nothing else is sent and the draft is kept", async () => {
  const { posts, release } = server({ hold: true });
  show(<RepoColorPicker repo="alpha" current={null} />);
  const input = await typeDraft("#abcdef{Enter}");
  const saving = await screen.findByRole("button", { name: "Saving…" });
  expect(saving).toBeDisabled();
  await userEvent.type(input, "{Enter}");
  await userEvent.click(radio("blue"));
  await settle();
  expect(posts).toEqual([{ repo: "alpha", color: "#abcdef" }]);
  expect(input).toHaveValue("#abcdef");
  release[0]?.();
});

test("T12: a custom current colour checks no swatch, and arrows only move focus", async () => {
  const { posts } = server();
  show(<RepoColorPicker repo="alpha" current="#123456" />);
  const radios = screen.getAllByRole("radio");
  expect(radios).toHaveLength(8);
  expect(screen.queryAllByRole("radio", { checked: true })).toEqual([]);
  expect(screen.getByTestId("repo-colour-custom-alpha")).toHaveTextContent(
    "#123456",
  );
  expect(radios.map((r) => r.tabIndex)).toEqual([
    0, -1, -1, -1, -1, -1, -1, -1,
  ]);

  radios[0]?.focus();
  await userEvent.keyboard("{ArrowRight}");
  await waitFor(() => expect(radios[1]).toHaveFocus());
  await userEvent.keyboard("{ArrowLeft}");
  await waitFor(() => expect(radios[0]).toHaveFocus());
  await settle();
  expect(posts).toEqual([]);

  await userEvent.click(radio("green"));
  await settle();
  expect(posts).toEqual([{ repo: "alpha", color: "green" }]);
});

test("T13: pickers for one repo share the save in flight; another repo is unaffected", async () => {
  const { posts, release } = server({ hold: true });
  const pickers = (current: "red" | "purple") => (
    <>
      <RepoColorPicker repo="alpha" current={current} />
      <RepoColorPicker repo="alpha" current={current} />
      <RepoColorPicker repo="beta" current={null} />
    </>
  );
  const { rerender } = show(pickers("red"));
  const [first, second] = screen.getAllByTestId("repo-colour-picker-alpha") as [
    HTMLElement,
    HTMLElement,
  ];
  const beta = screen.getByTestId("repo-colour-picker-beta");

  await userEvent.click(radio("green", first));
  await waitFor(() => expect(radio("green", second)).toBeChecked());
  expect(radio("green", first)).toBeChecked();
  await userEvent.click(radio("blue", second));
  await userEvent.click(radio("yellow", beta));
  await settle();
  expect(posts).toEqual([
    { repo: "alpha", color: "green" },
    { repo: "beta", color: "yellow" },
  ]);

  // The server ends up with a colour other than the pick.
  rerender(pickers("purple"));
  release[0]?.();
  await waitFor(() => {
    expect(radio("purple", first)).toBeChecked();
    expect(radio("purple", second)).toBeChecked();
  });
  expect(radio("green", first)).not.toBeChecked();
  expect(radio("green", second)).not.toBeChecked();
});

test("T20: while the card is busy, a swatch click and an arrow key send nothing", async () => {
  const { posts } = server();
  show(<RepoColorPicker repo="alpha" current={null} disabled />);
  expect(radio("blue")).toHaveAttribute("aria-disabled", "true");
  await userEvent.click(radio("blue"));
  radio("red").focus();
  await userEvent.keyboard("{ArrowRight}");
  await waitFor(() => expect(radio("red")).not.toHaveFocus());
  await settle();
  expect(posts).toEqual([]);
});

test("T21: an invalid-hex alert goes once a swatch is picked", async () => {
  const { posts } = server();
  show(<RepoColorPicker repo="alpha" current={null} />);
  await typeDraft("#12{Enter}");
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "Enter a hex colour like #1a7f5c",
  );
  await userEvent.click(radio("blue"));
  await waitFor(() => expect(posts).toHaveLength(1));
  expect(screen.queryByRole("alert")).toBeNull();
});

test("T22: typing after a failed save removes the old server error", async () => {
  const error = "color must be a palette name, #rrggbb or null";
  server({ status: 400, body: { error } });
  show(<RepoColorPicker repo="alpha" current={null} />);
  const input = await typeDraft("#AABBCC{Enter}");
  expect(await screen.findByRole("alert")).toHaveTextContent(error);
  await userEvent.type(input, "1");
  expect(screen.queryByRole("alert")).toBeNull();
});

test("T23: typing while a save is pending does not hide that save's later error", async () => {
  const error = "color must be a palette name, #rrggbb or null";
  const { release } = server({ hold: true, status: 400, body: { error } });
  show(<RepoColorPicker repo="alpha" current={null} />);
  const input = await openCustom();
  await userEvent.click(radio("blue"));
  await waitFor(() => expect(release).toHaveLength(1));
  await userEvent.type(input, "1");
  release[0]?.();
  expect(await screen.findByRole("alert")).toHaveTextContent(error);
});
