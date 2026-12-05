import type { QuestionCard } from "../types";

function day(ts: string): string {
  return ts.slice(0, 10);
}

export function Card(props: {
  card: QuestionCard;
  disabled?: boolean;
  onAnswer: (optionId: string) => void;
}) {
  const { card, disabled, onAnswer } = props;
  return (
    <section className="space-y-2 rounded border border-slate-300 p-3">
      <p className="text-xs text-slate-500">
        #{card.ticket.issue} {card.ticket.title}
      </p>
      <p className="text-sm text-slate-700">{card.why}</p>
      <p className="font-semibold">{card.decision}</p>
      <ul className="space-y-1 text-sm">
        {card.options.map((o) => (
          <li key={o.id}>
            <span className="font-medium">{o.label}:</span> {o.consequence}
          </li>
        ))}
      </ul>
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
      <div className="flex flex-wrap gap-2">
        {card.options.map((o) => (
          <button
            key={o.id}
            type="button"
            disabled={disabled}
            onClick={() => onAnswer(o.id)}
            className={`rounded border px-3 py-1 text-sm disabled:opacity-50 ${
              o.id === card.recommended
                ? "border-blue-600 bg-blue-50"
                : "border-slate-400"
            }`}
          >
            {o.label}
          </button>
        ))}
      </div>
    </section>
  );
}
