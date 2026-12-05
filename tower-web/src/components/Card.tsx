import { useState } from "react";
import type { CardOption, QuestionCard } from "../types";

function day(ts: string): string {
  return ts.slice(0, 10);
}

/**
 * One question card. Each option is one row: its button (labelled, with "(recommended)" in text for the
 * recommended option) followed by its consequence. An option with `needs_text` opens a text field first and
 * sends the option with that text through `onAnswerText`.
 */
export function Card(props: {
  card: QuestionCard;
  disabled?: boolean;
  onAnswer: (optionId: string) => void;
  onAnswerText?: (optionId: string, text: string) => void;
}) {
  const { card, disabled, onAnswer, onAnswerText } = props;
  const [textFor, setTextFor] = useState<string | null>(null);
  const [text, setText] = useState("");

  function pick(o: CardOption) {
    if (o.needs_text && onAnswerText) {
      setTextFor(textFor === o.id ? null : o.id);
      setText("");
      return;
    }
    onAnswer(o.id);
  }

  return (
    <section className="space-y-2 rounded border border-slate-300 p-3">
      <p className="text-xs text-slate-500">
        #{card.ticket.issue} {card.ticket.title}
      </p>
      <p className="text-sm text-slate-700">{card.why}</p>
      <p className="font-semibold">{card.decision}</p>
      {card.experts.length > 0 && (
        <ul className="text-sm text-slate-700">
          {card.experts.map((e) => (
            <li key={`${e.who}-${e.favours}`}>
              {e.who} favours {e.favours}: {e.why}
            </li>
          ))}
        </ul>
      )}
      {card.similar.length > 0 && (
        <ul className="text-sm italic text-slate-600">
          {card.similar.map((s) => (
            <li key={s.key}>
              {day(s.ts)}: {s.question ?? ""} {s.answer_text ?? s.reason ?? ""}
            </li>
          ))}
        </ul>
      )}
      <ul className="space-y-2 text-sm">
        {card.options.map((o) => {
          const recommended =
            Boolean(card.recommended) && o.id === card.recommended;
          const fieldId = `answer-text-${card.id}-${o.id}`;
          return (
            <li key={o.id} className="space-y-1">
              <div className="flex flex-wrap items-baseline gap-2">
                <button
                  type="button"
                  disabled={disabled}
                  aria-expanded={
                    o.needs_text && onAnswerText ? textFor === o.id : undefined
                  }
                  onClick={() => pick(o)}
                  className={`rounded border px-3 py-1 text-sm disabled:opacity-50 ${
                    recommended
                      ? "border-blue-600 bg-blue-50"
                      : "border-slate-400"
                  }`}
                >
                  {o.label}
                  {recommended && " (recommended)"}
                </button>
                <span>{o.consequence}</span>
              </div>
              {textFor === o.id && onAnswerText && (
                <div className="space-y-1 pl-4">
                  <label
                    htmlFor={fieldId}
                    className="block text-xs font-medium"
                  >
                    {o.label}: details
                  </label>
                  <textarea
                    id={fieldId}
                    className="w-full rounded border border-slate-300 p-2"
                    rows={2}
                    value={text}
                    disabled={disabled}
                    onChange={(ev) => setText(ev.target.value)}
                  />
                  <button
                    type="button"
                    className="rounded bg-blue-600 px-3 py-1 text-white disabled:opacity-50"
                    disabled={disabled || text.trim() === ""}
                    onClick={() => {
                      onAnswerText(o.id, text.trim());
                      setTextFor(null);
                      setText("");
                    }}
                  >
                    Send {o.label}
                  </button>
                </div>
              )}
            </li>
          );
        })}
      </ul>
    </section>
  );
}
