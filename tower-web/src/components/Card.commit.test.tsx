// Commit and draft behaviour of Card: a plain option click commits, typed words draft as you type,
// the words have no button of their own, a sent-but-open card keeps its words, and a folded picked
// card still shows its question and the Hard to undo marker.
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { expect, test, vi } from "vitest";
import type { Draft } from "../drafts";
import type { QuestionCard } from "../types";
import { Card } from "./Card";

const card: QuestionCard = {
  id: "q1",
  status: "open",
  kind: "approach",
  stage: "plan",
  ticket: { issue: 12, title: "Ticket", purpose: "Purpose", stage: "plan" },
  decision: "Question text Zed?",
  why: "Context zed",
  options: [
    { id: "a", label: "Alpha", consequence: "does a" },
    { id: "b", label: "Beta", consequence: "does b" },
  ],
  experts: [],
  recommended: "a",
  themes: [],
  similar: [],
  reversible: false,
};

test("a plain option click drafts that option and calls onDone once", async () => {
  const onDraft = vi.fn();
  const onDone = vi.fn();
  render(<Card card={card} onDraft={onDraft} onDone={onDone} />);
  await userEvent.click(
    within(screen.getByRole("group", { name: "Beta" })).getByRole("button", {
      name: /^Select this option: /,
    }),
  );
  expect(onDraft).toHaveBeenLastCalledWith({ option: "b" });
  expect(onDone).toHaveBeenCalledTimes(1);
});

test("typing an own answer drafts the words as you type and does not commit", async () => {
  const onDraft = vi.fn();
  const onDone = vi.fn();
  render(<Card card={card} onDraft={onDraft} onDone={onDone} />);
  await userEvent.type(
    screen.getByRole("textbox", { name: "Write my own answer" }),
    "abc",
  );
  expect(onDraft.mock.calls.length).toBeGreaterThanOrEqual(3);
  expect(onDraft).toHaveBeenLastCalledWith({ text: "abc" });
  expect(onDone).not.toHaveBeenCalled();
});

test("an own answer can be selected, which folds the card", async () => {
  const onDraft = vi.fn();
  const onDone = vi.fn();
  render(<Card card={card} onDraft={onDraft} onDone={onDone} />);
  const select = screen.getByRole("button", {
    name: "Select this option: my own answer",
  });
  expect(select).toBeDisabled();
  await userEvent.type(
    screen.getByRole("textbox", { name: "Write my own answer" }),
    "abc",
  );
  await userEvent.click(select);
  expect(onDraft).toHaveBeenLastCalledWith({ text: "abc" });
  expect(onDone).toHaveBeenCalledWith(false);
});

test("a picked card takes a comment, and stays folded while it is typed", async () => {
  function Held() {
    const [draft, setDraft] = useState<Draft | null>({ option: "b" });
    return <Card card={card} draft={draft ?? undefined} onDraft={setDraft} />;
  }
  render(<Held />);
  const box = screen.getByRole("textbox", { name: "Beta: comment (optional)" });
  await userEvent.type(box, "only on main");
  expect(box).toHaveValue("only on main");
  expect(screen.getByRole("button", { name: /Change/ })).toBeInTheDocument();
});

test("words in the own answer box become the comment of the option picked next", async () => {
  const onDraft = vi.fn();
  render(<Card card={card} draft={{ text: "and log it" }} onDraft={onDraft} />);
  await userEvent.click(screen.getByRole("button", { name: /Change/ }));
  await userEvent.click(
    screen.getByRole("button", { name: "Select this option: Beta" }),
  );
  expect(onDraft).toHaveBeenLastCalledWith({
    option: "b",
    text: "and log it",
  });
});

test("a sent card left open shows that it was sent and keeps its words in the own answer box", () => {
  render(
    <Card card={card} onDraft={() => {}} sentOpen={{ text: "kept words" }} />,
  );
  expect(
    screen.getByText("Sent, but this question is still open."),
  ).toBeInTheDocument();
  expect(
    screen.getByRole("textbox", { name: "Write my own answer" }),
  ).toHaveValue("kept words");
});

test("emptying the own answer box of a sent card left open removes the sent words", async () => {
  const onDraft = vi.fn();
  render(
    <Card card={card} onDraft={onDraft} sentOpen={{ text: "kept words" }} />,
  );
  await userEvent.clear(
    screen.getByRole("textbox", { name: "Write my own answer" }),
  );
  expect(onDraft).toHaveBeenLastCalledWith(null);
});

test("a folded picked card keeps its question and the Hard to undo marker", () => {
  render(<Card card={card} draft={{ option: "b" }} onDraft={() => {}} />);
  expect(screen.getByText("Question text Zed?")).toBeInTheDocument();
  expect(screen.getByText(/Hard to undo/)).toBeInTheDocument();
});
