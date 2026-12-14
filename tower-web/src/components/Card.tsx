import { type ReactNode, useState } from "react";
import type { Draft } from "../drafts";
import type { CardOption, QuestionCard } from "../types";
import { pickImpact } from "./cardView";
import { OptionCard } from "./OptionCard";
import { Brief, RichText, sentences } from "./RichText";

function day(ts: string): string {
  return ts.slice(0, 10);
}

/** A tinted block with a coloured heading, so context and impact are told apart at a glance. */
function Panel(props: {
  title: string;
  color: "blue" | "yellow";
  children: ReactNode;
}) {
  return (
    <div className="overflow-hidden rounded-lg border border-slate-300 text-base leading-relaxed">
      <h5
        className="px-3 py-1 text-xs font-bold uppercase tracking-wide"
        style={{
          background: `var(--repo-${props.color}-bg)`,
          color: `var(--repo-${props.color}-fg)`,
        }}
      >
        {props.title}
      </h5>
      <div className="space-y-1 p-3">{props.children}</div>
    </div>
  );
}

/**
 * One question card. Each option is rendered as an OptionCard mini-card.
 * Picking only records a draft; the row sends every draft in one reply. A picked card folds to one
 * green line that opens again to change it. An option with `needs_text` asks for the text first.
 */
export function Card(props: {
  card: QuestionCard;
  disabled?: boolean;
  draft?: Draft;
  onDraft: (draft: Draft | null) => void;
  enriched?: boolean;
  issueUrlBase?: string | null;
}) {
  const { card, disabled, draft, onDraft, enriched, issueUrlBase } = props;
  const [editing, setEditing] = useState(false);
  const [own, setOwn] = useState<string | null>(null);
  const [textFor, setTextFor] = useState<string | null>(null);
  const [text, setText] = useState("");

  function choose(next: Draft | null) {
    onDraft(next);
    setEditing(false);
    setTextFor(null);
    setText("");
    setOwn(null);
  }

  function pick(o: CardOption) {
    if (o.needs_text) {
      setTextFor(textFor === o.id ? null : o.id);
      setText(draft?.option === o.id ? (draft.text ?? "") : "");
      return;
    }
    choose({ option: o.id });
  }

  if (draft && !editing) {
    const chosen = card.options.find((o) => o.id === draft.option);
    return (
      <section>
        <button
          type="button"
          aria-expanded={false}
          title={card.decision}
          onClick={() => setEditing(true)}
          className="flex w-full cursor-pointer items-center gap-3 rounded-xl border-2 border-green-600 px-4 py-2 text-left"
        >
          <span aria-hidden="true" className="text-xl font-bold text-green-600">
            ✓
          </span>
          <span className="min-w-0 flex-1">
            <span className="font-semibold">
              {chosen ? chosen.label : "Your answer"}
            </span>
            {draft.text && <span>: {draft.text}</span>}
          </span>
          <span className="text-sm underline">Change</span>
        </button>
      </section>
    );
  }

  const impact = pickImpact(card);

  return (
    <section className="space-y-4 rounded-xl border border-slate-300 p-4">
      <h4 className="text-2xl font-semibold leading-snug">
        {sentences(card.decision).map((q, i) => (
          <span key={i} className="block">
            <RichText text={q} />
          </span>
        ))}
      </h4>

      <div className="grid gap-3 md:grid-cols-2">
        {card.why && (
          <Panel title="Context" color="blue">
            <Brief text={card.why} />
          </Panel>
        )}
        {(impact || card.reversible === false) && (
          <Panel title="Impact" color="yellow">
            {impact && (
              <>
                {impact.label && (
                  <span className="text-slate-500">({impact.label}) </span>
                )}
                <Brief text={impact.text} />
              </>
            )}
            {card.reversible === false && (
              <p className="font-medium text-amber-800">Hard to undo</p>
            )}
          </Panel>
        )}
      </div>

      {/* Options grid */}
      <div className="grid items-start gap-3 [grid-template-columns:repeat(auto-fit,minmax(min(100%,19rem),1fr))]">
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
                selected={draft?.option === o.id}
                onSelect={() => pick(o)}
                textOpen={o.needs_text ? textFor === o.id : undefined}
              />
              {textFor === o.id && (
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
                    onClick={() => choose({ option: o.id, text: text.trim() })}
                  >
                    Use {o.label}
                  </button>
                </div>
              )}
            </div>
          );
        })}
      </div>

      <div className="space-y-2">
        <div className="flex flex-wrap gap-4 text-sm">
          <button
            type="button"
            className="cursor-pointer underline disabled:opacity-50"
            aria-expanded={own !== null}
            disabled={disabled}
            onClick={() =>
              setOwn(
                own !== null
                  ? null
                  : draft && !draft.option
                    ? (draft.text ?? "")
                    : "",
              )
            }
          >
            Write my own answer
          </button>
          {draft && (
            <button
              type="button"
              className="cursor-pointer underline disabled:opacity-50"
              disabled={disabled}
              onClick={() => choose(null)}
            >
              Clear my pick
            </button>
          )}
        </div>
        {own !== null && (
          <div className="space-y-1">
            <textarea
              aria-label="My own answer"
              className="w-full rounded border border-slate-300 p-2"
              rows={2}
              value={own}
              disabled={disabled}
              onChange={(ev) => setOwn(ev.target.value)}
            />
            <button
              type="button"
              className="rounded bg-blue-600 px-3 py-1 text-white disabled:opacity-50"
              disabled={disabled || own.trim() === ""}
              onClick={() => choose({ text: own.trim() })}
            >
              Use my answer
            </button>
          </div>
        )}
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
