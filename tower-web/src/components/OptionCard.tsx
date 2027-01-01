import { useRef, useState } from "react";
import type { CardOption, Expert, QuestionCard } from "../types";
import { Avatar } from "./Avatar";
import { partition, stanceLabel } from "./cardView";
import { IssueLink } from "./IssueLink";
import { Brief, RichText, sentences } from "./RichText";

interface Voice {
  expert: Expert;
  side: "for" | "against" | "other" | "none";
  verdict: string;
  text: string;
}

function voices(card: QuestionCard, option: CardOption): Voice[] {
  const { supporters, opposers, others } = partition(card, option);
  const picks = (e: Expert) =>
    card.options.find((o) => o.id === e.favours)?.label;
  return [
    ...supporters.map(
      (s): Voice => ({
        expert: s.expert,
        side: "for",
        verdict: "✓ Recommends this",
        text: s.why,
      }),
    ),
    ...opposers.map((o): Voice => {
      const pick = picks(o.expert);
      return {
        expert: o.expert,
        side: "against",
        verdict: pick ? `✗ Against. Recommends: ${pick}` : "✗ Against",
        text: o.problem,
      };
    }),
    ...others.map((expert): Voice => {
      const pick = picks(expert);
      return {
        expert,
        side: pick ? "other" : "none",
        verdict: pick ? `Recommends instead: ${pick}` : "No view",
        text: expert.why ?? "",
      };
    }),
  ];
}

/** The tally for one option: who is for and against, opening to what each person said. */
function Votes(props: { card: QuestionCard; option: CardOption }) {
  const [open, setOpen] = useState(false);
  const tallyRef = useRef<HTMLButtonElement>(null);
  const all = voices(props.card, props.option);
  if (all.length === 0) return null;
  const by = (side: Voice["side"]) => all.filter((v) => v.side === side);
  const pro = by("for");
  const con = by("against");
  const other = by("other");
  const none = by("none");
  const tally = [
    `${pro.length} for`,
    `${con.length} against`,
    other.length > 0 ? `${other.length} prefer another` : "",
    none.length > 0 ? `${none.length} no view` : "",
  ]
    .filter(Boolean)
    .join(", ");

  const faces = (mark: string, list: Voice[], color: string) =>
    list.length > 0 && (
      <span className="flex items-center">
        <span aria-hidden="true" className={`mr-1 text-lg font-bold ${color}`}>
          {mark}
        </span>
        {list.map((v, i) => (
          <span
            key={`${v.expert.who}-${i}`}
            className="-ml-4 rounded-full ring-2 ring-slate-300 transition-all [&:nth-child(2)]:ml-0 group-hover:ml-0.5 group-focus-visible:ml-0.5"
          >
            <Avatar who={v.expert.who} />
          </span>
        ))}
      </span>
    );

  const recap = (heading: string, v: Voice | undefined) => {
    const first = v && sentences(v.text)[0];
    if (!v || !first) return null;
    return (
      <div className="line-clamp-2">
        <span className="font-semibold">{heading}: </span>
        <RichText text={first} />
        <span className="text-slate-500"> ({v.expert.who})</span>
      </div>
    );
  };

  const why = recap("Why", pro[0]);
  const concern = recap("Concern", con[0]);
  // Focus moves to the tally, which closes the list again; the "Read why" button is gone.
  const expand = () => {
    setOpen(true);
    tallyRef.current?.focus();
  };

  return (
    <div className="space-y-2 text-sm">
      <button
        ref={tallyRef}
        type="button"
        aria-expanded={open}
        aria-label={`${tally}. ${open ? "Hide" : "Show"} reasons: ${props.option.label}`}
        onClick={() => setOpen(!open)}
        className="group flex w-full cursor-pointer flex-col items-start gap-2 rounded-lg border border-slate-300 px-3 py-2 text-left"
      >
        <span className="font-semibold">
          <span aria-hidden="true">{open ? "▾ " : "▸ "}</span>
          {tally}
        </span>
        {faces("✓", pro, "text-green-600")}
        {faces("✗", con, "text-red-600")}
      </button>
      {!open && (why || concern) && (
        // biome-ignore lint/a11y/useKeyWithClickEvents: the "Read why" button inside is the keyboard control.
        // biome-ignore lint/a11y/noStaticElementInteractions: a larger mouse target for that button.
        <div
          className="cursor-pointer space-y-1"
          onClick={(e) => {
            // A link in the text goes where it points; selecting text is not a click.
            if ((e.target as HTMLElement).closest("a, button")) return;
            if (window.getSelection()?.toString()) return;
            expand();
          }}
        >
          {why}
          {concern}
          <button
            type="button"
            aria-label={`Read why: ${props.option.label}`}
            onClick={expand}
            className="cursor-pointer font-medium text-blue-600 underline"
          >
            Read why
          </button>
        </div>
      )}
      {open && (
        <ul className="space-y-2">
          {all.map((v, i) => {
            const moved = stanceLabel(v.expert.stance) === "moved";
            return (
              <li
                key={`${v.expert.who}-${i}`}
                className="flex gap-3 rounded-lg border border-slate-300 p-3"
              >
                <Avatar who={v.expert.who} />
                <div className="min-w-0 space-y-1">
                  <div>
                    <span className="font-semibold">{v.expert.who}</span>
                    {moved && (
                      <span className="ml-2 rounded bg-slate-200 px-1.5 py-0.5 text-xs">
                        changed their mind
                      </span>
                    )}
                  </div>
                  <div className="font-bold">{v.verdict}</div>
                  <Brief text={v.text} label={v.expert.who} />
                </div>
              </li>
            );
          })}
        </ul>
      )}
    </div>
  );
}

export function OptionCard(props: {
  card: QuestionCard;
  option: CardOption;
  recommended: boolean;
  disabled?: boolean;
  issueUrlBase?: string | null;
  selected?: boolean;
  onSelect: () => void;
  onReject?: () => void;
  textOpen?: boolean;
}) {
  const {
    card,
    option,
    recommended,
    disabled,
    issueUrlBase,
    selected,
    onSelect,
    onReject,
    textOpen,
  } = props;

  const labelId = `opt-label-${card.id}-${option.id}`;
  return (
    <fieldset
      aria-label={option.label}
      className={`flex min-w-0 flex-col gap-3 rounded-xl border border-t-4 p-4 ${selected ? "border-green-600" : recommended ? "border-blue-500" : "border-slate-300"}`}
    >
      {/* Content column */}
      <div className="space-y-2">
        {/* Label with recommended badge */}
        <div className="flex flex-wrap items-baseline gap-2">
          <span id={labelId} className="call-out text-lg font-semibold">
            {option.label}
          </span>
          {recommended && (
            <span className="rounded bg-blue-100 px-2 py-0.5 text-xs font-medium text-blue-700">
              Recommended
            </span>
          )}
        </div>

        {/* Consequence */}
        <div className="leading-relaxed">
          <Brief
            text={option.consequence}
            label={`${option.label}, consequence`}
          />
        </div>

        {/* Risk: never collapsed, so it is read before picking. */}
        {typeof option.risk === "string" && option.risk.trim() !== "" && (
          <div className="rounded-lg border border-red-600 bg-red-50 px-3 py-2 text-sm">
            <span className="font-semibold text-red-700">Risk: </span>
            <RichText text={option.risk} />
          </div>
        )}

        {/* Option impact */}
        {typeof option.impact === "string" && option.impact.trim() !== "" && (
          <div className="text-sm">
            <Brief text={option.impact} label={`${option.label}, impact`} />
          </div>
        )}

        {/* Affects chips */}
        {Array.isArray(option.affects) && option.affects.length > 0 && (
          <div className="flex flex-wrap gap-1">
            {option.affects
              .filter(
                (a) =>
                  typeof a === "object" &&
                  a !== null &&
                  Number.isInteger(a.issue) &&
                  a.issue > 0,
              )
              .map((a, i) => {
                const how = typeof a.how === "string" ? a.how : undefined;
                return (
                  <span key={`${a.issue}-${i}`} className="text-xs">
                    <IssueLink
                      issue={a.issue}
                      base={issueUrlBase}
                      title={how}
                    />
                  </span>
                );
              })}
          </div>
        )}

        <Votes card={card} option={option} />
      </div>

      <div className="flex gap-2">
        <button
          type="button"
          // Distinct accessible name per option (L11); starts with the visible text (WCAG 2.5.3).
          aria-label={`${selected ? "Selected" : "Select this option"}: ${option.label}`}
          aria-describedby={labelId}
          disabled={disabled}
          aria-expanded={
            option.needs_text && textOpen !== undefined ? textOpen : undefined
          }
          onClick={onSelect}
          className={`flex-1 cursor-pointer rounded-lg px-3 py-2 text-sm font-medium text-white disabled:opacity-50 ${selected ? "bg-green-700" : "bg-blue-600"}`}
        >
          {selected ? "✓ Selected" : "Select this option"}
        </button>
        {onReject && (
          <button
            type="button"
            aria-label={`Reject: ${option.label}`}
            disabled={disabled}
            onClick={onReject}
            className="cursor-pointer rounded-lg border border-slate-300 px-3 py-2 text-sm font-medium text-red-600 disabled:opacity-50"
          >
            ✗ Reject
          </button>
        )}
      </div>
    </fieldset>
  );
}
