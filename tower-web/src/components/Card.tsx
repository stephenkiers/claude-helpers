import { type ReactNode, useEffect, useRef, useState } from "react";
import type { Draft } from "../drafts";
import { formatDay } from "../time";
import type { CardOption, EarlierAnswer, QuestionCard } from "../types";
import { pickImpact } from "./cardView";
import { OptionCard } from "./OptionCard";
import { RichText, sentences } from "./RichText";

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

/** The impact text with its first sentence brightened. */
function ImpactText({ text }: { text: string }) {
  const whole = text.trim();
  const first = sentences(whole)[0] ?? "";
  const lead = whole.startsWith(first) ? first : "";
  return (
    <>
      {lead && (
        <span className="call-out">
          <RichText text={lead} />
        </span>
      )}
      <RichText text={whole.slice(lead.length)} />
    </>
  );
}

/** An earlier answer in the same epic, shown as context. It never answers this card. */
function Earlier({ note }: { note: EarlierAnswer }) {
  const from =
    note.source === "stated"
      ? "Your stated rule"
      : `${note.free_text ? "Your own words" : "Your answer"} on #${note.issue}`;
  return (
    <div className="text-sm text-slate-700">
      <p>
        <span className="font-medium">{from}</span>
        {note.question && note.source !== "stated" && ` (${note.question})`}: “
        {note.answer_text}”
      </p>
      <p className="text-slate-500">
        From earlier in this epic. Nothing is applied until you answer.
      </p>
    </div>
  );
}

/** Optional words that go with a picked option, sent in the same reply. */
function Comment(props: {
  id: string;
  label: string;
  value: string;
  disabled?: boolean;
  onChange: (value: string) => void;
}) {
  return (
    <div className="space-y-1">
      <label htmlFor={props.id} className="block text-xs font-medium">
        {props.label}: comment (optional)
      </label>
      <textarea
        id={props.id}
        className="w-full rounded border border-slate-300 p-2"
        rows={2}
        placeholder="Add anything that clarifies your pick"
        value={props.value}
        disabled={props.disabled}
        onChange={(ev) => props.onChange(ev.target.value)}
      />
    </div>
  );
}

/** A pick, with its words when there are any. Blank words are dropped; typed spaces are kept. */
function withComment(option: string, words: string | undefined): Draft {
  return words?.trim() ? { option, text: words } : { option };
}

/** The folded view of a picked card: the question, the pick, a comment box and "Hard to undo". */
function PickedSummary(props: {
  card: QuestionCard;
  draft: Draft;
  disabled?: boolean;
  onDraft: (draft: Draft) => void;
  onOpen: () => void;
}) {
  const { card, draft } = props;
  const chosen = card.options.find((o) => o.id === draft.option);
  // A needs_text option's words are its answer, so they change only through its own box.
  const commentOn = chosen && !chosen.needs_text ? chosen : null;
  return (
    <section className="space-y-2">
      <button
        type="button"
        aria-expanded={false}
        title={card.decision}
        onClick={props.onOpen}
        className="flex w-full cursor-pointer items-center gap-3 rounded-xl border-2 border-green-600 px-4 py-2 text-left"
      >
        <span aria-hidden="true" className="text-xl font-bold text-green-600">
          ✓
        </span>
        <span className="min-w-0 flex-1">
          <span className="line-clamp-2 block text-sm text-slate-600">
            <RichText text={card.decision} />
          </span>
          <span className="block">
            <span className="font-semibold">
              {chosen ? chosen.label : "Your answer"}
            </span>
            {draft.text && !commentOn && <span>: {draft.text}</span>}
          </span>
          {card.reversible === false && (
            <span className="block font-medium text-amber-800">
              Hard to undo
            </span>
          )}
        </span>
        <span className="text-sm underline">Change</span>
      </button>
      {commentOn && (
        <Comment
          id={`comment-${card.id}`}
          label={commentOn.label}
          value={draft.text ?? ""}
          disabled={props.disabled}
          onChange={(value) => props.onDraft(withComment(commentOn.id, value))}
        />
      )}
    </section>
  );
}

/** A label, a textarea and a "Use" button. The caller sets the ids, classes and labels. */
function TextAnswer(props: {
  textId: string;
  label: ReactNode;
  labelClassName: string;
  value: string;
  rows: number;
  textClassName: string;
  disabled?: boolean;
  onChange: (value: string) => void;
  useLabel: string;
  useEmpty: boolean;
  buttonClassName: string;
  onUse: () => void;
}) {
  return (
    <>
      <label htmlFor={props.textId} className={props.labelClassName}>
        {props.label}
      </label>
      <textarea
        id={props.textId}
        className={props.textClassName}
        rows={props.rows}
        value={props.value}
        disabled={props.disabled}
        onChange={(ev) => props.onChange(ev.target.value)}
      />
      <button
        type="button"
        className={props.buttonClassName}
        disabled={props.disabled || props.useEmpty}
        onClick={props.onUse}
      >
        {props.useLabel}
      </button>
    </>
  );
}

/**
 * One question card. Each option is rendered as an OptionCard mini-card.
 * Picking records a draft; the row sends every draft in one reply. Typing in an own-answer or
 * needs_text box counts as the card's answer as you type. A picked card folds to one green summary
 * that opens again to change it. "Use ..." commits an option's text and calls `onDone`.
 * A picked option takes an optional comment, and words already in the own-answer box become it.
 * The last box is always the reader's own words; its "Select this option" only folds the card, and
 * flow3 decides on Send reply whether they are an answer. A rejected option moves to a list at the end.
 */
export function Card(props: {
  card: QuestionCard;
  disabled?: boolean;
  draft?: Draft;
  onDraft: (draft: Draft | null) => void;
  /**
   * Called after the reader explicitly commits an answer. Not called while typing, on clear or on reject.
   * `canComment` is true when the folded card now shows a comment box.
   */
  onDone?: (canComment: boolean) => void;
  /** A reply for this card was sent but the question is still open. The row passes no draft then. */
  sentOpen?: { text?: string };
  rejected?: string[];
  onRejected?: (ids: string[]) => void;
  enriched?: boolean;
  issueUrlBase?: string | null;
}) {
  const { card, disabled, draft, onDraft, enriched, issueUrlBase, sentOpen } =
    props;
  const rejected = props.rejected ?? [];
  const shown = card.options.filter((o) => !rejected.includes(o.id));
  const hidden = card.options.filter((o) => rejected.includes(o.id));
  const [editing, setEditing] = useState(false);
  const [own, setOwn] = useState<string | null>(null);
  const [textFor, setTextFor] = useState<string | null>(null);
  const [text, setText] = useState("");
  const [collapsed, setCollapsed] = useState(false);
  const headingRef = useRef<HTMLHeadingElement>(null);
  const focusOnOpen = useRef(false);

  useEffect(() => {
    if (editing && focusOnOpen.current) {
      focusOnOpen.current = false;
      headingRef.current?.focus({ preventScroll: true });
    }
  }, [editing]);

  /** Closes the text boxes. `done` marks an explicit commit (not a clear), which calls onDone. */
  function settle(next: Draft | null, done: boolean, canComment = false) {
    onDraft(next);
    setEditing(false);
    setTextFor(null);
    setText("");
    setOwn(null);
    if (done) props.onDone?.(canComment);
  }

  function reopen() {
    focusOnOpen.current = true;
    setEditing(true);
  }

  function reject(o: CardOption) {
    if (draft?.option === o.id) onDraft(null);
    if (textFor === o.id) setTextFor(null);
    props.onRejected?.([...rejected, o.id]);
  }

  function pick(o: CardOption) {
    if (o.needs_text) {
      setTextFor(textFor === o.id ? null : o.id);
      setText(draft?.option === o.id ? (draft.text ?? "") : "");
      return;
    }
    // Words already on this pick, or typed as an own answer, stay as its comment.
    const words =
      !draft?.option || draft.option === o.id ? draft?.text : undefined;
    settle(withComment(o.id, words), true, true);
  }

  /** Typing in a needs_text box counts as that option's answer while it has words. */
  function typeNeeds(o: CardOption, value: string) {
    setText(value);
    setEditing(true);
    const words = value.trim();
    if (words) onDraft({ option: o.id, text: words });
    else if (draft?.option === o.id) onDraft(null);
  }

  /** Typing in the own-answer box counts as the card's answer while it has words. */
  function typeOwn(value: string) {
    setOwn(value);
    setEditing(true);
    const words = value.trim();
    if (words) onDraft({ text: words });
    else if ((draft && !draft.option) || sentOpen) onDraft(null);
  }

  if (draft && !editing) {
    return (
      <PickedSummary
        card={card}
        draft={draft}
        disabled={disabled}
        onDraft={onDraft}
        onOpen={reopen}
      />
    );
  }

  const impact = pickImpact(card);
  const ownPicked = Boolean(draft && !draft.option);
  const ownText =
    own ?? (ownPicked ? (draft?.text ?? "") : (sentOpen?.text ?? ""));
  const ownId = `own-answer-${card.id}`;

  return (
    <section className="space-y-4 rounded-xl border border-slate-300 p-4">
      <div className="flex items-start gap-2">
        <button
          type="button"
          aria-label={collapsed ? "Expand question" : "Collapse question"}
          onClick={() => setCollapsed(!collapsed)}
          className="w-6 shrink-0 cursor-pointer text-2xl leading-snug text-slate-500"
        >
          <span aria-hidden="true">{collapsed ? "▸" : "▾"}</span>
        </button>
        <h4
          ref={headingRef}
          tabIndex={-1}
          className="call-out text-2xl font-semibold leading-snug"
        >
          {sentences(card.decision).map((q, i) => (
            <span key={i} className="block">
              <RichText text={q} />
            </span>
          ))}
        </h4>
      </div>

      {/* Hidden, not unmounted, so typed text and picks survive a collapse. */}
      <div className="space-y-4" hidden={collapsed}>
        {card.what_changed && (
          <p className="text-sm font-medium text-blue-800">
            Asked again with your feedback. What changed: {card.what_changed}
          </p>
        )}

        {(card.open_reason || sentOpen) && (
          <p className="whitespace-pre-line text-sm font-medium text-blue-800">
            {card.open_reason || "Sent, but this question is still open."}
          </p>
        )}

        {card.earlier && <Earlier note={card.earlier} />}

        <div className="grid gap-3 md:grid-cols-2">
          {card.why && (
            <Panel title="Context" color="blue">
              <div className="call-out whitespace-pre-line">
                <RichText text={card.why} />
              </div>
            </Panel>
          )}
          {(impact || card.reversible === false) && (
            <Panel title="Impact" color="yellow">
              {impact && (
                <>
                  {impact.label && (
                    <span className="text-slate-500">({impact.label}) </span>
                  )}
                  <span className="whitespace-pre-line">
                    <ImpactText text={impact.text} />
                  </span>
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
          {shown.map((o) => {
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
                  onReject={props.onRejected ? () => reject(o) : undefined}
                  textOpen={o.needs_text ? textFor === o.id : undefined}
                />
                {draft?.option === o.id && !o.needs_text && (
                  <div className="p-2">
                    <Comment
                      id={`comment-${card.id}`}
                      label={o.label}
                      value={draft.text ?? ""}
                      disabled={disabled}
                      onChange={(value) => {
                        setEditing(true);
                        onDraft(withComment(o.id, value));
                      }}
                    />
                  </div>
                )}
                {textFor === o.id && (
                  <div className="space-y-1 p-2">
                    <TextAnswer
                      textId={fieldId}
                      label={`${o.label}: details`}
                      labelClassName="block text-xs font-medium"
                      value={text}
                      rows={2}
                      textClassName="w-full rounded border border-slate-300 p-2"
                      disabled={disabled}
                      onChange={(value) => typeNeeds(o, value)}
                      useLabel={`Use ${o.label}`}
                      useEmpty={text.trim() === ""}
                      buttonClassName="rounded bg-blue-600 px-3 py-1 text-white disabled:opacity-50"
                      onUse={() =>
                        settle({ option: o.id, text: text.trim() }, true)
                      }
                    />
                  </div>
                )}
              </div>
            );
          })}
          <fieldset
            aria-labelledby={ownId}
            className={`flex min-w-0 flex-col gap-3 rounded-xl border border-t-4 p-4 ${ownPicked ? "border-green-600" : "border-slate-300"}`}
          >
            <label
              htmlFor={`${ownId}-text`}
              id={ownId}
              className="text-lg font-semibold"
            >
              Write my own answer
            </label>
            <textarea
              id={`${ownId}-text`}
              className="w-full rounded-lg border border-slate-300 p-2"
              rows={3}
              placeholder="Answer, or tell me what to reconsider"
              value={ownText}
              disabled={disabled}
              onChange={(ev) => typeOwn(ev.target.value)}
            />
            <button
              type="button"
              aria-label="Select this option: my own answer"
              disabled={disabled || ownText.trim() === ""}
              onClick={() => settle({ text: ownText.trim() }, true)}
              className="cursor-pointer rounded-lg bg-blue-600 px-3 py-2 text-sm font-medium text-white disabled:opacity-50"
            >
              Select this option
            </button>
            <p className="text-sm text-slate-500">
              Goes with Send reply. A clear answer goes ahead; a question or a
              doubt comes back to you.
            </p>
          </fieldset>
        </div>

        {draft && (
          <button
            type="button"
            className="cursor-pointer text-sm underline disabled:opacity-50"
            disabled={disabled}
            onClick={() => settle(null, false)}
          >
            Clear my pick
          </button>
        )}

        {hidden.length > 0 && (
          <div className="space-y-1 text-sm text-slate-500">
            <h5 className="font-semibold">Rejected ({hidden.length})</h5>
            <ul className="space-y-1">
              {hidden.map((o) => (
                <li key={o.id} className="flex items-center gap-3">
                  <span className="line-through">{o.label}</span>
                  <button
                    type="button"
                    aria-label={`Restore: ${o.label}`}
                    className="cursor-pointer underline"
                    onClick={() =>
                      props.onRejected?.(rejected.filter((id) => id !== o.id))
                    }
                  >
                    Restore
                  </button>
                </li>
              ))}
            </ul>
          </div>
        )}

        {/* Similar decisions */}
        {card.similar.length > 0 && (
          <ul className="text-sm italic text-slate-600">
            {card.similar.map((s) => (
              <li key={s.key}>
                {formatDay(s.ts)}: {s.question ?? ""}{" "}
                {s.answer_text ?? s.reason ?? ""}
              </li>
            ))}
          </ul>
        )}
        {enriched === false && card.similar.length === 0 && (
          <p className="text-sm text-slate-500">
            {
              "Similar past decisions load for the first 3 tickets of each repo in Needs you order."
            }
          </p>
        )}
      </div>
    </section>
  );
}
