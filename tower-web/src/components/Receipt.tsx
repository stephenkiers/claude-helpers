import type { Receipt as ReceiptData } from "../types";

/** The answer as display text. The contract says it is a string; anything else is shown, never crashed on. */
function answerText(answer: unknown, after: string): string {
  if (answer === null || answer === undefined || answer === "") return after;
  if (typeof answer === "string") return answer;
  try {
    return JSON.stringify(answer);
  } catch {
    return String(answer);
  }
}

export function Receipt(props: { receipt: ReceiptData }) {
  return (
    <ul className="space-y-1 rounded bg-green-50 p-2 text-sm">
      {props.receipt.cards.map((c) => (
        <li key={c.card}>
          <span className="font-medium">{c.question}</span>{" "}
          {c.after === "open" ? "open" : answerText(c.answer, c.after)}
        </li>
      ))}
    </ul>
  );
}
