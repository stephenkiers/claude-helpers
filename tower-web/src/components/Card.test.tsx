// Assumed interface (the implementer writes components/Card.tsx and types.ts to match):
//
//   export function Card(props: {
//     card: QuestionCard;
//     disabled?: boolean;                       // true disables every option button
//     draft?: Draft;                            // the unsent pick; a picked card folds to one line
//     onDraft: (draft: Draft | null) => void;   // { option }, { option, text } or { text }; null clears
//   }): JSX.Element
//
//   // types.ts. QuestionCard is a flow3 question card (scripts/flow3/questions.py) as served in
//   // /api/snapshot needs.top[].cards[], plus `similar` added by server.py from precedents.similar().
//   interface QuestionCard {
//     id: string; status: string; kind: string; stage: string;
//     ticket: { issue: number; title: string; purpose: string; stage: string };
//     decision: string;                          // the question
//     why: string;                               // the context
//     options: { id: string; label: string; consequence: string; needs_text?: boolean }[];
//     experts: { who: string; favours: string; why: string }[];
//     recommended: string;                       // an option id
//     themes: string[];
//     similar: { key: string; ts: string; issue?: number; kind?: string; themes?: string[];
//                question?: string; answer_text?: string; reason?: string }[];
//   }
//
// Display order (top to bottom): the question (decision), Context (why), Impact (with "Hard to undo" when not
// reversible), then one option mini-card per option, then the precedent (similar decisions, each with
// its date as YYYY-MM-DD). The ticket title lives in the row header (TicketHeader), not on the card.
// Each option mini-card is a role="group" named by the option label. It holds the consequence, the experts
// tally with the first reason, opening to each person, a "Recommended" text badge on the recommended option, and a button named
// "Select this option". All card text is rendered as text, never as HTML.
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { expect, test, vi } from "vitest";
import type { QuestionCard } from "../types";
import { Card } from "./Card";

const base: QuestionCard = {
  id: "q1",
  status: "open",
  kind: "approach",
  stage: "plan",
  ticket: {
    issue: 12,
    title: "Ticket title Zed",
    purpose: "Purpose Zed",
    stage: "plan",
  },
  decision: "Question text Zed?",
  why: "Context text Zed",
  options: [
    { id: "a", label: "Option Alpha", consequence: "Consequence Alpha" },
    { id: "b", label: "Option Beta", consequence: "Consequence Beta" },
  ],
  experts: [{ who: "Expert Zed", favours: "b", why: "Because Zed" }],
  recommended: "b",
  themes: ["cache"],
  similar: [
    {
      key: "9:q0:2026-11-02T10:00:00+00:00",
      ts: "2026-11-02T10:00:00+00:00",
      issue: 9,
      kind: "approach",
      themes: ["cache"],
      question: "Earlier question Zed",
      answer_text: "Earlier answer Zed",
    },
  ],
};

function before(a: HTMLElement, b: HTMLElement): boolean {
  return Boolean(
    a.compareDocumentPosition(b) & Node.DOCUMENT_POSITION_FOLLOWING,
  );
}

test("a card whose text contains <script> shows it as text", () => {
  const evil = "<script>window.__pwned = 1</script>";
  const { container } = render(
    <Card
      card={{
        ...base,
        decision: evil,
        why: `ctx ${evil}`,
        options: [{ id: "a", label: evil, consequence: evil }],
        experts: [{ who: evil, favours: "a", why: evil }],
      }}
      onDraft={() => {}}
    />,
  );
  expect(container.querySelector("script")).toBeNull();
  expect(screen.getAllByText(evil, { exact: false }).length).toBeGreaterThan(0);
  expect((window as unknown as { __pwned?: number }).__pwned).toBeUndefined();
});

test("a card shows question, context, then each option mini-card with its impact and supporters, then precedent", () => {
  render(<Card card={base} onDraft={() => {}} />);
  const context = screen.getByText(/Context text Zed/);
  const question = screen.getByText(/Question text Zed\?/);
  const alpha = screen.getByRole("group", { name: "Option Alpha" });
  const alphaImpact = within(alpha).getByText(/Consequence Alpha/);
  const beta = screen.getByRole("group", { name: "Option Beta" });
  const betaImpact = within(beta).getByText(/Consequence Beta/);
  const expert = within(beta).getByText(/Because Zed/);
  const precedent = screen.getByText(/Earlier answer Zed/);
  const chain = [
    question,
    context,
    alpha,
    alphaImpact,
    beta,
    betaImpact,
    expert,
    precedent,
  ];
  for (let i = 0; i < chain.length - 1; i++) {
    const a = chain[i] as HTMLElement;
    const b = chain[i + 1] as HTMLElement;
    expect(before(a, b)).toBe(true);
  }
});

test("every option's consequence is shown", () => {
  render(<Card card={base} onDraft={() => {}} />);
  expect(screen.getByText(/Consequence Alpha/)).toBeInTheDocument();
  expect(screen.getByText(/Consequence Beta/)).toBeInTheDocument();
});

test("the precedent shows the earlier decision with its date", () => {
  render(<Card card={base} onDraft={() => {}} />);
  expect(screen.getByText(/2026-11-02/)).toBeInTheDocument();
  expect(screen.getByText(/Earlier answer Zed/)).toBeInTheDocument();
});

test("a card with no similar decisions renders without a precedent entry", () => {
  render(<Card card={{ ...base, similar: [] }} onDraft={() => {}} />);
  expect(screen.queryByText(/Earlier answer Zed/)).toBeNull();
  expect(screen.getByText(/Question text Zed\?/)).toBeInTheDocument();
});

test("clicking an option drafts that option's id", async () => {
  const onAnswer = vi.fn();
  render(<Card card={base} onDraft={onAnswer} />);
  await userEvent.click(
    within(screen.getByRole("group", { name: "Option Alpha" })).getByRole(
      "button",
      { name: /^Select this option: / },
    ),
  );
  expect(onAnswer).toHaveBeenCalledTimes(1);
  expect(onAnswer).toHaveBeenCalledWith({ option: "a" });
});

test("disabled disables every option button", async () => {
  const onAnswer = vi.fn();
  render(<Card card={base} disabled onDraft={onAnswer} />);
  const a = within(
    screen.getByRole("group", { name: "Option Alpha" }),
  ).getByRole("button", { name: /^Select this option: / });
  const b = within(
    screen.getByRole("group", { name: "Option Beta" }),
  ).getByRole("button", { name: /^Select this option: / });
  expect(a).toBeDisabled();
  expect(b).toBeDisabled();
  await userEvent.click(a);
  expect(onAnswer).not.toHaveBeenCalled();
});

test("the recommended option says so in text, not only by colour", () => {
  render(<Card card={base} onDraft={() => {}} />);
  expect(
    within(screen.getByRole("group", { name: "Option Beta" })).getByText(
      "Recommended",
    ),
  ).toBeInTheDocument();
  expect(
    within(screen.getByRole("group", { name: "Option Alpha" })).queryByText(
      "Recommended",
    ),
  ).toBeNull();
});

test("no option is marked recommended when the card has no recommendation", () => {
  render(<Card card={{ ...base, recommended: null }} onDraft={() => {}} />);
  expect(screen.queryByText(/recommended/i)).toBeNull();
});

test("card shows the question first, then Context, Impact and the options", () => {
  render(<Card card={{ ...base, impact: "Saves time" }} onDraft={() => {}} />);
  const chain = [
    screen.getByRole("heading", { name: "Question text Zed?" }),
    screen.getByRole("heading", { name: "Context" }),
    screen.getByText(/Context text Zed/),
    screen.getByRole("heading", { name: "Impact" }),
    screen.getByText(/Saves time/),
    screen.getByRole("group", { name: "Option Alpha" }),
  ];
  for (let i = 0; i < chain.length - 1; i++) {
    expect(before(chain[i] as HTMLElement, chain[i + 1] as HTMLElement)).toBe(
      true,
    );
  }
});

test("long context and impact are shown in full", () => {
  render(
    <Card
      card={{
        ...base,
        why: "First point. Second point.",
        impact: "First effect. Second effect.",
      }}
      onDraft={() => {}}
    />,
  );
  expect(screen.getByText(/Second point/)).toBeInTheDocument();
  expect(screen.getByText(/Second effect/)).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "more: Context" })).toBeNull();
  expect(screen.queryByRole("button", { name: "more: Impact" })).toBeNull();
});

test("impact line with only risk shows from the risk label", () => {
  render(
    <Card
      card={{
        ...base,
        impact: undefined,
        risk: "Could break",
        outcome: undefined,
      }}
      onDraft={() => {}}
    />,
  );
  expect(screen.getByText(/from the risk/)).toBeInTheDocument();
  expect(screen.getByText(/Could break/)).toBeInTheDocument();
});

test("impact line with only outcome shows from what you get label", () => {
  render(
    <Card
      card={{
        ...base,
        impact: undefined,
        risk: undefined,
        outcome: "Better UX",
      }}
      onDraft={() => {}}
    />,
  );
  expect(
    screen.getByText(/from what you get under the recommendation/),
  ).toBeInTheDocument();
  expect(screen.getByText(/Better UX/)).toBeInTheDocument();
});

test("Hard to undo shows only when reversible is false", () => {
  render(<Card card={{ ...base, reversible: false }} onDraft={() => {}} />);
  expect(screen.getByText(/Hard to undo/)).toBeInTheDocument();
});

test("reversible true or absent shows no Hard to undo", () => {
  const { rerender } = render(
    <Card card={{ ...base, reversible: true }} onDraft={() => {}} />,
  );
  expect(screen.queryByText(/Hard to undo/)).toBeNull();
  rerender(<Card card={base} onDraft={() => {}} />);
  expect(screen.queryByText(/Hard to undo/)).toBeNull();
});

test("unenriched card shows muted line Similar past decisions load for the first 3 tickets of each repo", () => {
  render(
    <Card
      card={{ ...base, similar: [] }}
      enriched={false}
      onDraft={() => {}}
    />,
  );
  expect(
    screen.getByText(
      "Similar past decisions load for the first 3 tickets of each repo in Needs you order.",
    ),
  ).toBeInTheDocument();
});

test("an enriched card with no similar decisions shows no muted line", () => {
  render(
    <Card card={{ ...base, similar: [] }} enriched={true} onDraft={() => {}} />,
  );
  expect(screen.queryByText(/Similar past decisions load/)).toBeNull();
});

test("Hard to undo uses the amber warning colour, which has a dark-mode remap", () => {
  render(<Card card={{ ...base, reversible: false }} onDraft={() => {}} />);
  expect(screen.getByText("Hard to undo")).toHaveClass("text-amber-800");
});

test("a needs_text option asks for text and sends it with the option", async () => {
  const onAnswer = vi.fn();
  render(
    <Card
      card={{
        ...base,
        options: [
          ...base.options,
          {
            id: "c",
            label: "Provide it",
            consequence: "Uses your text",
            needs_text: true,
          },
        ],
      }}
      onDraft={onAnswer}
    />,
  );
  await userEvent.click(
    within(screen.getByRole("group", { name: "Provide it" })).getByRole(
      "button",
      { name: /^Select this option: / },
    ),
  );
  expect(onAnswer).not.toHaveBeenCalled();
  const send = screen.getByRole("button", { name: "Use Provide it" });
  expect(send).toBeDisabled();
  await userEvent.type(
    screen.getByRole("textbox", { name: /Provide it: details/ }),
    "use port 8080",
  );
  await userEvent.click(send);
  expect(onAnswer).toHaveBeenCalledWith({
    option: "c",
    text: "use port 8080",
  });
});

test("a picked card folds to one line that opens again to change or clear it", async () => {
  const onDraft = vi.fn();
  render(<Card card={base} draft={{ option: "a" }} onDraft={onDraft} />);
  expect(screen.queryByRole("group")).toBeNull();
  await userEvent.click(screen.getByRole("button", { name: /Change/ }));
  expect(
    screen.getByRole("button", { name: /^Selected: / }),
  ).toBeInTheDocument();
  await userEvent.click(screen.getByRole("button", { name: "Clear my pick" }));
  expect(onDraft).toHaveBeenCalledWith(null);
});

test("any card takes an answer in the human's own words", async () => {
  const onDraft = vi.fn();
  render(<Card card={base} onDraft={onDraft} />);
  await userEvent.type(
    screen.getByRole("textbox", { name: "Write my own answer" }),
    "neither, drop it",
  );
  expect(onDraft).toHaveBeenLastCalledWith({ text: "neither, drop it" });
});

test("a rejected option is hidden, listed at the end, and can be restored", async () => {
  const onRejected = vi.fn();
  const onDraft = vi.fn();
  const { rerender } = render(
    <Card card={base} onDraft={onDraft} onRejected={onRejected} />,
  );
  await userEvent.click(
    screen.getByRole("button", { name: "Reject: Option Alpha" }),
  );
  expect(onRejected).toHaveBeenLastCalledWith(["a"]);
  expect(onDraft).not.toHaveBeenCalled();

  rerender(
    <Card
      card={base}
      rejected={["a"]}
      onDraft={onDraft}
      onRejected={onRejected}
    />,
  );
  expect(screen.queryByRole("group", { name: "Option Alpha" })).toBeNull();
  expect(screen.getByText("Rejected (1)")).toBeTruthy();
  await userEvent.click(
    screen.getByRole("button", { name: "Restore: Option Alpha" }),
  );
  expect(onRejected).toHaveBeenLastCalledWith([]);
});

const STILL_OPEN = "Sent, but this question is still open.";

test("a sent-back card shows what was heard instead of the generic line", () => {
  const heard = "This is what I heard: keep both";
  const { rerender } = render(
    <Card card={base} sentOpen={{ text: "x" }} onDraft={() => {}} />,
  );
  expect(screen.getByText(STILL_OPEN)).toBeInTheDocument();
  for (const sentOpen of [{ text: "x" }, undefined]) {
    rerender(
      <Card
        card={{ ...base, open_reason: heard }}
        sentOpen={sentOpen}
        onDraft={() => {}}
      />,
    );
    expect(screen.getByText(heard)).toBeInTheDocument();
    expect(screen.queryByText(STILL_OPEN)).toBeNull();
  }
});

test("an earlier answer in the epic is shown as context, own words named as such", () => {
  const note = {
    issue: 9,
    question: "Which store?",
    answer_text: "neither, ask me later",
  };
  const { rerender } = render(
    <Card
      card={{ ...base, earlier: { ...note, free_text: true } }}
      onDraft={() => {}}
    />,
  );
  expect(screen.getByText("Your own words on #9")).toBeInTheDocument();
  expect(screen.getByText(/neither, ask me later/)).toBeInTheDocument();
  expect(
    screen.getByText(/Nothing is applied until you answer/),
  ).toBeInTheDocument();
  expect(
    screen.getAllByRole("button", { name: /^Select this option/ }),
  ).toHaveLength(3); // two options and the own answer
  rerender(<Card card={{ ...base, earlier: note }} onDraft={() => {}} />);
  expect(screen.getByText("Your answer on #9")).toBeInTheDocument();
});

test("collapsing a question hides its body and keeps what was typed", async () => {
  const user = userEvent.setup();
  render(<Card card={base} onDraft={vi.fn()} />);
  const box = screen.getByRole("textbox", { name: "Write my own answer" });
  await user.type(box, "half a thought");

  await user.click(screen.getByRole("button", { name: "Collapse question" }));
  expect(
    screen.getByRole("heading", { name: "Question text Zed?" }),
  ).toBeVisible();
  expect(box).not.toBeVisible();

  await user.click(screen.getByRole("button", { name: "Expand question" }));
  expect(box).toBeVisible();
  expect(box).toHaveValue("half a thought");
});
