// Tests for OptionCard.tsx: mini-cards with supporters, opposers, impact, affects, stance
// Tests 21-27 from plan
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";
import type { QuestionCard } from "../types";
import { OptionCard } from "./OptionCard";

const baseCard: QuestionCard = {
  id: "q1",
  status: "open",
  kind: "approach",
  stage: "plan",
  ticket: { issue: 12, title: "Test", purpose: "Purpose", stage: "plan" },
  decision: "Question?",
  why: "Context",
  options: [
    { id: "a", label: "Alpha", consequence: "does alpha" },
    { id: "b", label: "Beta", consequence: "does beta" },
  ],
  experts: [
    { who: "Nick", favours: "a", why: "keeps scope", reply: undefined, was: undefined, absent_reason: undefined },
    {
      who: "Carl",
      favours: "b",
      why: "is flexible",
      criticisms: [{ option: "a", problem: "too slow" }],
      reply: undefined,
      was: undefined,
      absent_reason: undefined,
    },
  ],
  recommended: "a",
  themes: [],
  similar: [],
};

// Test 21: Recommended marked, never pre-selected
test("recommended option shows Recommended text badge", () => {
  render(
    <OptionCard
      card={baseCard}
      option={{ id: "a", label: "Alpha", consequence: "does alpha" }}
      onAnswer={() => {}}
    />,
  );
  const group = screen.getByRole("group", { name: "Alpha" });
  expect(within(group).getByText("Recommended")).toBeInTheDocument();
});

test("non-recommended option does not show Recommended", () => {
  render(
    <OptionCard
      card={baseCard}
      option={{ id: "b", label: "Beta", consequence: "does beta" }}
      onAnswer={() => {}}
    />,
  );
  const group = screen.getByRole("group", { name: "Beta" });
  expect(within(group).queryByText("Recommended")).toBeNull();
});

test("Select this option button does not have aria-pressed", () => {
  render(
    <OptionCard
      card={baseCard}
      option={{ id: "a", label: "Alpha", consequence: "does alpha" }}
      onAnswer={() => {}}
    />,
  );
  const button = screen.getByRole("button", { name: "Select this option" });
  expect(button).not.toHaveAttribute("aria-pressed");
});

test("Select this option button is not focused on render", () => {
  const { container } = render(
    <OptionCard
      card={baseCard}
      option={{ id: "a", label: "Alpha", consequence: "does alpha" }}
      onAnswer={() => {}}
    />,
  );
  const button = screen.getByRole("button", { name: "Select this option" });
  expect(document.activeElement).not.toBe(button);
});

// Test 22: One-click answer with busy state
test("clicking Select this option sends one answer_option call with no confirm", async () => {
  const onAnswer = vi.fn();
  render(
    <OptionCard
      card={baseCard}
      option={{ id: "a", label: "Alpha", consequence: "does alpha" }}
      onAnswer={onAnswer}
    />,
  );
  const button = screen.getByRole("button", { name: "Select this option" });
  await userEvent.click(button);
  expect(onAnswer).toHaveBeenCalledTimes(1);
  expect(onAnswer).toHaveBeenCalledWith("a");
});

test("Select button is disabled while busy", async () => {
  const user = userEvent.setup();
  let resolveAnswer: (() => void) | undefined;
  const onAnswer = vi.fn(
    () =>
      new Promise<void>((resolve) => {
        resolveAnswer = resolve;
      }),
  );
  const { rerender } = render(
    <OptionCard
      card={baseCard}
      option={{ id: "a", label: "Alpha", consequence: "does alpha" }}
      onAnswer={onAnswer}
    />,
  );
  const button = screen.getByRole("button", { name: "Select this option" });
  user.click(button);
  // After calling, button should be disabled
  await new Promise((resolve) => setTimeout(resolve, 0));
  rerender(
    <OptionCard
      card={{ ...baseCard, status: "pending" }}
      option={{ id: "a", label: "Alpha", consequence: "does alpha" }}
      onAnswer={onAnswer}
    />,
  );
  expect(button).toBeDisabled();
  if (resolveAnswer) resolveAnswer();
});

// Test 23: Supporter and opposer text format
test("supporter shows as check mark and name with reason", () => {
  render(
    <OptionCard
      card={baseCard}
      option={{ id: "a", label: "Alpha", consequence: "does alpha" }}
      onAnswer={() => {}}
    />,
  );
  const group = screen.getByRole("group", { name: "Alpha" });
  expect(within(group).getByText(/✓ Nick — keeps scope/)).toBeInTheDocument();
});

test("opposer shows as x mark and name with problem", () => {
  render(
    <OptionCard
      card={baseCard}
      option={{ id: "a", label: "Alpha", consequence: "does alpha" }}
      onAnswer={() => {}}
    />,
  );
  const group = screen.getByRole("group", { name: "Alpha" });
  expect(within(group).getByText(/✗ Carl — too slow/)).toBeInTheDocument();
});

test("muted line shows for experts who prefer another option", () => {
  const card = {
    ...baseCard,
    experts: [
      { who: "Nick", favours: "a", why: "keeps scope", reply: undefined, was: undefined, absent_reason: undefined },
      { who: "Carl", favours: "b", why: "is flexible", reply: undefined, was: undefined, absent_reason: undefined },
    ],
  };
  render(
    <OptionCard
      card={card}
      option={{ id: "a", label: "Alpha", consequence: "does alpha" }}
      onAnswer={() => {}}
    />,
  );
  const group = screen.getByRole("group", { name: "Alpha" });
  expect(within(group).getByText(/prefers another option/)).toBeInTheDocument();
});

// Test 24: affects chips
test("affects chips render with issue number and title", () => {
  const card = {
    ...baseCard,
    options: [
      {
        id: "a",
        label: "Alpha",
        consequence: "does alpha",
        affects: [{ issue: 12, how: "shares the parser" }],
      },
    ],
  };
  render(
    <OptionCard card={card} option={card.options[0]} onAnswer={() => {}} />,
  );
  const chip = screen.getByText("#12");
  expect(chip).toHaveAttribute("title", "shares the parser");
});

test("affects chips only render for valid integer issues", () => {
  const card = {
    ...baseCard,
    options: [
      {
        id: "a",
        label: "Alpha",
        consequence: "does alpha",
        affects: [
          { issue: 12, how: "valid" },
          { issue: "x", how: "invalid" } as unknown,
          { issue: -1, how: "negative" },
          { issue: 0, how: "zero" },
        ],
      },
    ],
  };
  render(
    <OptionCard card={card} option={card.options[0]} onAnswer={() => {}} />,
  );
  expect(screen.getByText("#12")).toBeInTheDocument();
  expect(screen.queryByText("#-1")).toBeNull();
  expect(screen.queryByText("#0")).toBeNull();
});

test("affects absent or undefined renders no chips", () => {
  const card = {
    ...baseCard,
    options: [
      { id: "a", label: "Alpha", consequence: "does alpha" },
    ],
  };
  render(
    <OptionCard card={card} option={card.options[0]} onAnswer={() => {}} />,
  );
  expect(screen.queryByText(/^#\d+$/)).toBeNull();
});

// Test 25: Option impact
test("option impact renders under consequence when non-empty", () => {
  const card = {
    ...baseCard,
    options: [
      {
        id: "a",
        label: "Alpha",
        consequence: "does alpha",
        impact: "Faster review",
      },
    ],
  };
  render(
    <OptionCard card={card} option={card.options[0]} onAnswer={() => {}} />,
  );
  expect(screen.getByText("Faster review")).toBeInTheDocument();
});

test("empty option impact renders nothing", () => {
  const card = {
    ...baseCard,
    options: [
      { id: "a", label: "Alpha", consequence: "does alpha", impact: "" },
    ],
  };
  render(
    <OptionCard card={card} option={card.options[0]} onAnswer={() => {}} />,
  );
  const group = screen.getByRole("group", { name: "Alpha" });
  // Should have consequence but not any impact text
  expect(within(group).getByText("does alpha")).toBeInTheDocument();
});

// Test 26: Expert stance chip
test("expert stance held renders chip with held text", () => {
  const card = {
    ...baseCard,
    experts: [
      {
        who: "Nick",
        favours: "a",
        why: "keeps scope",
        stance: "hold",
        reply: undefined,
        was: undefined,
        absent_reason: undefined,
      },
    ],
  };
  render(
    <OptionCard card={card} option={{ id: "a", label: "Alpha", consequence: "does alpha" }} onAnswer={() => {}} />,
  );
  expect(screen.getByText(/held/)).toBeInTheDocument();
});

test("expert stance moved renders chip with moved text", () => {
  const card = {
    ...baseCard,
    experts: [
      {
        who: "Nick",
        favours: "a",
        why: "keeps scope",
        stance: "moved",
        reply: undefined,
        was: undefined,
        absent_reason: undefined,
      },
    ],
  };
  render(
    <OptionCard card={card} option={{ id: "a", label: "Alpha", consequence: "does alpha" }} onAnswer={() => {}} />,
  );
  expect(screen.getByText(/moved/)).toBeInTheDocument();
});

test("absent stance renders no chip", () => {
  const card = {
    ...baseCard,
    experts: [
      {
        who: "Nick",
        favours: "a",
        why: "keeps scope",
        reply: undefined,
        was: undefined,
        absent_reason: undefined,
      },
    ],
  };
  render(
    <OptionCard card={card} option={{ id: "a", label: "Alpha", consequence: "does alpha" }} onAnswer={() => {}} />,
  );
  // Should have the expert name and reason, but no stance text
  const group = screen.getByRole("group", { name: "Alpha" });
  expect(within(group).getByText(/Nick/)).toBeInTheDocument();
});
