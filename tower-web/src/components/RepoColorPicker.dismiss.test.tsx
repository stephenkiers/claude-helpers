import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { expect, test, vi } from "vitest";
import { RepoColorPicker } from "./RepoColorPicker";

vi.mock("../api", async (orig) => ({
  ...(await orig<typeof import("../api")>()),
  setView: vi.fn().mockRejectedValue(new Error("save refused")),
}));

test("a dismissed save error does not come back when the picker remounts", async () => {
  const client = new QueryClient();
  const wrap = (ui: ReactNode) => (
    <QueryClientProvider client={client}>{ui}</QueryClientProvider>
  );

  const first = render(
    wrap(<RepoColorPicker repo="alpha" current={null} />),
  );
  await userEvent.click(screen.getAllByRole("radio")[0] as HTMLElement);
  expect(await screen.findByRole("alert")).toHaveTextContent("save refused");

  // Dismiss by typing in the Custom… input.
  await userEvent.click(screen.getByRole("button", { name: "Custom…" }));
  await userEvent.type(
    screen.getByRole("textbox", { name: "Hex colour for alpha" }),
    "a",
  );
  await waitFor(() => expect(screen.queryByRole("alert")).toBeNull());

  // Remount the picker under the same QueryClient, as when the chip menu is reopened.
  first.unmount();
  render(wrap(<RepoColorPicker repo="alpha" current={null} />));
  expect(screen.queryByRole("alert")).toBeNull();
});
