// Tests for OptionCard.tsx: mini-cards with supporters, opposers, impact, affects, stance
// Tests 21-27 from plan
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";
import type { CardOption, QuestionCard } from "../types";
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
    {
      who: "Nick",
      favours: "a",
      why: "keeps scope",
      reply: undefined,
      was: undefined,
      absent_reason: undefined,
    },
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

const ALPHA: CardOption = {
  id: "a",
  label: "Alpha",
  consequence: "does alpha",
};
const BETA: CardOption = { id: "b", label: "Beta", consequence: "does beta" };

function show(
  card: QuestionCard,
  option: CardOption,
  extra: {
    recommended?: boolean;
    disabled?: boolean;
    onSelect?: () => void;
  } = {},
) {
  return render(
    <OptionCard
      card={card}
      option={option}
      recommended={extra.recommended ?? card.recommended === option.id}
      disabled={extra.disabled}
      onSelect={extra.onSelect ?? (() => {})}
    />,
  );
}

// Test 21: Recommended marked, never pre-selected
test("recommended option shows Recommended text badge", () => {
  show(baseCard, ALPHA);
  const group = screen.getByRole("group", { name: "Alpha" });
  expect(within(group).getByText("Recommended")).toBeInTheDocument();
});

test("non-recommended option does not show Recommended", () => {
  show(baseCard, BETA);
  const group = screen.getByRole("group", { name: "Beta" });
  expect(within(group).queryByText("Recommended")).toBeNull();
});

test("Select this option button does not have aria-pressed", () => {
  show(baseCard, ALPHA);
  const button = screen.getByRole("button", { name: /^Select this option: / });
  expect(button).not.toHaveAttribute("aria-pressed");
});

test("Select this option button is not focused on render", () => {
  show(baseCard, ALPHA);
  const button = screen.getByRole("button", { name: /^Select this option: / });
  expect(document.activeElement).not.toBe(button);
  // Nothing in the card takes focus on render (an autoFocus anywhere would move it off the body).
  expect(document.activeElement).toBe(document.body);
});

// Test 22: one click selects, no confirm step; disabled while busy (Card owns the answer_option send)
test("clicking Select this option in the Beta group calls onSelect once with no confirm", async () => {
  const onSelect = vi.fn();
  show(baseCard, BETA, { onSelect });
  const group = screen.getByRole("group", { name: "Beta" });
  await userEvent.click(
    within(group).getByRole("button", { name: /^Select this option: / }),
  );
  expect(onSelect).toHaveBeenCalledTimes(1);
  expect(screen.queryByRole("dialog")).toBeNull();
});

test("Select button is disabled while busy", async () => {
  const onSelect = vi.fn();
  show(baseCard, ALPHA, { disabled: true, onSelect });
  const button = screen.getByRole("button", { name: /^Select this option: / });
  expect(button).toBeDisabled();
  await userEvent.click(button);
  expect(onSelect).not.toHaveBeenCalled();
});

// Test 23: Supporter and opposer text format
test("supporter shows as check mark and name with reason", () => {
  show(baseCard, ALPHA);
  const group = screen.getByRole("group", { name: "Alpha" });
  expect(within(group).getByText(/✓ Nick — keeps scope/)).toBeInTheDocument();
});

test("opposer shows as x mark and name with problem", () => {
  show(baseCard, ALPHA);
  const group = screen.getByRole("group", { name: "Alpha" });
  expect(within(group).getByText(/✗ Carl — too slow/)).toBeInTheDocument();
});

test("muted line shows for experts who prefer another option", () => {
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
      {
        who: "Carl",
        favours: "b",
        why: "is flexible",
        reply: undefined,
        was: undefined,
        absent_reason: undefined,
      },
    ],
  };
  show(card, ALPHA);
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
  show(card, card.options[0] ?? ALPHA);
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
          { issue: "x", how: "invalid" } as unknown as {
            issue: number;
            how: string;
          },
          { issue: -1, how: "negative" },
          { issue: 0, how: "zero" },
        ],
      },
    ],
  };
  show(card, card.options[0] ?? ALPHA);
  expect(screen.getByText("#12")).toBeInTheDocument();
  expect(screen.queryByText("#x")).toBeNull();
  expect(screen.queryByText("#-1")).toBeNull();
  expect(screen.queryByText("#0")).toBeNull();
  expect(screen.getAllByText(/^#/)).toHaveLength(1);
});

test("affects absent or undefined renders no chips", () => {
  const card = {
    ...baseCard,
    options: [{ id: "a", label: "Alpha", consequence: "does alpha" }],
  };
  show(card, card.options[0] ?? ALPHA);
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
  show(card, card.options[0] ?? ALPHA);
  expect(screen.getByText("Faster review")).toBeInTheDocument();
});

test("empty option impact renders nothing", () => {
  const card = {
    ...baseCard,
    options: [
      { id: "a", label: "Alpha", consequence: "does alpha", impact: "" },
    ],
  };
  show(card, card.options[0] ?? ALPHA);
  const group = screen.getByRole("group", { name: "Alpha" });
  // Should have consequence but not any impact text
  expect(within(group).getByText("does alpha")).toBeInTheDocument();
  // The consequence is the card's only paragraph: no empty impact paragraph is rendered.
  expect(group.querySelectorAll("p")).toHaveLength(1);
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
  show(card, ALPHA);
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
  show(card, ALPHA);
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
  show(card, ALPHA);
  // Should have the expert name and reason, but no stance text
  const group = screen.getByRole("group", { name: "Alpha" });
  expect(within(group).getByText(/Nick/)).toBeInTheDocument();
  expect(within(group).queryByText(/^(held|moved|absent)$/)).toBeNull();
  expect(within(group).getByText(/✓ Nick — keeps scope/).textContent).toBe(
    "✓ Nick — keeps scope",
  );
});

test("an affects entry without how renders the chip with no title", () => {
  const card = {
    ...baseCard,
    options: [
      {
        id: "a",
        label: "Alpha",
        consequence: "does alpha",
        affects: [{ issue: 12 }],
      },
    ],
  };
  show(card, card.options[0] ?? ALPHA);
  expect(screen.getByText("#12")).not.toHaveAttribute("title");
});

test("a whitespace-only criticism problem does not make the expert an opposer", () => {
  const card = {
    ...baseCard,
    experts: [
      {
        who: "Carl",
        favours: "b",
        why: "is flexible",
        criticisms: [{ option: "a", problem: "   " }],
      },
    ],
  };
  show(card, ALPHA);
  const group = screen.getByRole("group", { name: "Alpha" });
  expect(within(group).queryByText(/✗/)).toBeNull();
  expect(
    within(group).getByText("Carl prefers another option"),
  ).toBeInTheDocument();
});

// L11: each option's select button has its own accessible name, keeping the visible text
test("Select this option button is named after its option and keeps the visible text", () => {
  show(baseCard, BETA);
  const button = screen.getByRole("button", {
    name: "Select this option: Beta",
  });
  expect(button).toHaveTextContent("Select this option");
});
