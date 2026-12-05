import { render, screen } from "@testing-library/react";
import { App } from "./App";

test("renders the heading and the four tabs", async () => {
  render(<App />);
  expect(
    await screen.findByRole("heading", { name: "Tower" }),
  ).toBeInTheDocument();
  for (const name of ["Needs you", "Board", "Precedents", "Disk"]) {
    expect(screen.getByRole("link", { name })).toBeInTheDocument();
  }
});
