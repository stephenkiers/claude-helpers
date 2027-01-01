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

// Test 23: the closed tally, then each person when opened
const toggle = () => screen.getByRole("button", { name: /reasons: Alpha$/ });

test("the closed tally counts both sides and recaps the first reason and concern", () => {
  show(baseCard, ALPHA);
  expect(toggle()).toHaveAccessibleName(
    "1 for, 1 against. Show reasons: Alpha",
  );
  expect(toggle()).toHaveAttribute("aria-expanded", "false");
  const group = screen.getByRole("group", { name: "Alpha" });
  expect(group).toHaveTextContent("Why: keeps scope (Nick)");
  expect(group).toHaveTextContent("Concern: too slow (Carl)");
  expect(within(group).queryByRole("listitem")).toBeNull();
});

test.each([
  ["the preview text", () => screen.getByText("keeps scope")],
  [
    "the Read why button",
    () => screen.getByRole("button", { name: "Read why: Alpha" }),
  ],
])("clicking %s opens the reasons", async (_name, target) => {
  show(baseCard, ALPHA);
  await userEvent.click(target());
  expect(toggle()).toHaveAttribute("aria-expanded", "true");
  expect(toggle()).toHaveFocus();
});

test("opening the tally shows each person with a bold verdict", async () => {
  show(baseCard, ALPHA);
  await userEvent.click(toggle());
  const [nick, carl] = screen.getAllByRole("listitem");
  expect(nick).toHaveTextContent("Nick✓ Recommends thiskeeps scope");
  expect(carl).toHaveTextContent("Carl✗ Against. Recommends: Betatoo slow");
  expect(screen.getByText("✓ Recommends this")).toHaveClass("font-bold");
});

test("an expert who prefers another option without objecting is counted apart", async () => {
  const card = {
    ...baseCard,
    experts: [{ who: "Carl", favours: "b", why: "is flexible" }],
  };
  show(card, ALPHA);
  expect(toggle()).toHaveAccessibleName(
    "0 for, 0 against, 1 prefer another. Show reasons: Alpha",
  );
  await userEvent.click(toggle());
  expect(screen.getByRole("listitem")).toHaveTextContent(
    "Recommends instead: Beta",
  );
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

// Test 26: only a changed mind is marked
test.each([
  ["moved", true],
  ["hold", false],
  [undefined, false],
])("stance %s marks a changed mind: %s", async (stance, marked) => {
  const card = {
    ...baseCard,
    experts: [{ who: "Nick", favours: "a", why: "keeps scope", stance }],
  };
  show(card, ALPHA);
  await userEvent.click(
    screen.getByRole("button", { name: /reasons: Alpha$/ }),
  );
  expect(screen.queryByText("changed their mind") !== null).toBe(marked);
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
  expect(
    screen.getByRole("button", { name: /reasons: Alpha$/ }),
  ).toHaveAccessibleName(/0 against, 1 prefer another/);
});

// L11: each option's select button has its own accessible name, keeping the visible text
test("Select this option button is named after its option and keeps the visible text", () => {
  show(baseCard, BETA);
  const button = screen.getByRole("button", {
    name: "Select this option: Beta",
  });
  expect(button).toHaveTextContent("Select this option");
});

test("an option's risk shows in full, with no more button", () => {
  const risky: CardOption = {
    ...ALPHA,
    risk: "Anyone can read it. It stays so until fixed.",
  };
  show(baseCard, risky);
  expect(screen.getByText("Risk:").parentElement).toHaveTextContent(
    "Risk: Anyone can read it. It stays so until fixed.",
  );
  expect(screen.queryByRole("button", { name: /more/i })).toBeNull();
});

test("no risk, no risk box", () => {
  show(baseCard, ALPHA);
  expect(screen.queryByText("Risk:")).toBeNull();
});
