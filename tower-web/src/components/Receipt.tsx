import type { Receipt as ReceiptData, ReplyHow } from "../types";

const HOW: Record<ReplyHow, string> = {
  option: "option chosen",
  read_as: "your words, read as an option",
  own_words: "your own words, passed on as written",
  sent_back: "not clear enough, so it asks if this is what you meant",
  followup: "nothing done yet, a follow-up question asks you to confirm",
  reposed: "asked again with your feedback",
};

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

/** What was recorded for each card and, when the receipt says so, how the answer was taken. */
export function Receipt(props: { receipt: ReceiptData }) {
  const entries = new Map(
    (props.receipt.entries ?? []).map((e) => [e.question_id, e]),
  );
  return (
    <ul className="space-y-1 rounded bg-green-50 p-2 text-sm">
      {props.receipt.cards.map((c) => {
        const entry = entries.get(c.card);
        const recorded =
          c.after === "open" ? "open" : answerText(c.answer, c.after);
        return (
          <li key={c.card}>
            <span className="font-medium">{c.question}</span>{" "}
            <span className="whitespace-pre-line">
              {entry?.text || recorded}
            </span>
            {entry && (
              <span className="text-slate-600"> ({HOW[entry.how]})</span>
            )}
          </li>
        );
      })}
    </ul>
  );
}
