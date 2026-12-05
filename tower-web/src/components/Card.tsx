import { useState } from "react";
import type { CardOption, QuestionCard } from "../types";
import { pickImpact } from "./cardView";
import { OptionCard } from "./OptionCard";

function day(ts: string): string {
  return ts.slice(0, 10);
}

/**
 * One question card. Each option is rendered as an OptionCard mini-card.
 * An option with `needs_text` opens a text field first and sends the option with that text through `onAnswerText`.
 */
export function Card(props: {
  card: QuestionCard;
  disabled?: boolean;
  onAnswer: (optionId: string) => void;
  onAnswerText?: (optionId: string, text: string) => void;
  enriched?: boolean;
  issueUrlBase?: string | null;
}) {
  const { card, disabled, onAnswer, onAnswerText, enriched, issueUrlBase } =
    props;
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

  const impact = pickImpact(card);

  return (
    <section className="space-y-3 rounded border border-slate-300 p-3">
      {/* Context */}
      <p className="text-sm text-slate-700">{card.why}</p>

      {/* Impact line */}
      {impact && (
        <div className="text-sm">
          <span className="font-medium">Why it matters</span>
          {impact.label && <span> ({impact.label})</span>}
          <p className="mt-1">{impact.text}</p>
        </div>
      )}

      {/* Hard to undo */}
      {card.reversible === false && (
        <p className="text-sm font-medium text-orange-600">Hard to undo</p>
      )}

      {/* Decision */}
      <p className="font-semibold">{card.decision}</p>

      {/* Options grid */}
      <div className="grid gap-2 sm:grid-cols-2">
        {card.options.map((o) => {
          const recommended =
            Boolean(card.recommended) && o.id === card.recommended;
          const fieldId = `answer-text-${card.id}-${o.id}`;
          return (
            <div key={o.id}>
              <OptionCard
                card={card}
                option={o}
                recommended={recommended}
                disabled={disabled}
                issueUrlBase={issueUrlBase}
                onSelect={() => pick(o)}
                textOpen={
                  o.needs_text && onAnswerText ? textFor === o.id : undefined
                }
              />
              {textFor === o.id && onAnswerText && (
                <div className="space-y-1 p-2">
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
            </div>
          );
        })}
      </div>

      {/* Similar decisions */}
      {card.similar.length > 0 && (
        <ul className="text-sm italic text-slate-600">
          {card.similar.map((s) => (
            <li key={s.key}>
              {day(s.ts)}: {s.question ?? ""} {s.answer_text ?? s.reason ?? ""}
            </li>
          ))}
        </ul>
      )}
      {enriched === false && card.similar.length === 0 && (
        <p className="text-sm text-slate-500">
          Similar past decisions load for the 3 highest-priority tickets.
        </p>
      )}
    </section>
  );
}
