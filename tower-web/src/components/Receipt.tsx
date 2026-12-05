import type { Receipt as ReceiptData } from "../types";

export function Receipt(props: { receipt: ReceiptData }) {
  return (
    <ul className="space-y-1 rounded bg-green-50 p-2 text-sm">
      {props.receipt.cards.map((c) => (
        <li key={c.card}>
          <span className="font-medium">{c.question}</span>{" "}
          {c.after === "open" ? "open" : (c.answer ?? c.after)}
        </li>
      ))}
    </ul>
  );
}
