import type { CardOption, QuestionCard } from "../types";
import { partition, stanceLabel } from "./cardView";
import { IssueLink } from "./IssueLink";

export function OptionCard(props: {
  card: QuestionCard;
  option: CardOption;
  recommended: boolean;
  disabled?: boolean;
  issueUrlBase?: string | null;
  onSelect: () => void;
  textOpen?: boolean;
}) {
  const {
    card,
    option,
    recommended,
    disabled,
    issueUrlBase,
    onSelect,
    textOpen,
  } = props;

  const labelId = `opt-label-${card.id}-${option.id}`;
  const { supporters, opposers, others } = partition(card, option);

  return (
    <fieldset
      aria-label={option.label}
      className="grid grid-cols-[1fr_auto] gap-3 rounded border border-slate-300 p-3"
    >
      {/* Content column */}
      <div className="space-y-2">
        {/* Label with recommended badge */}
        <div className="flex items-baseline gap-2">
          <span id={labelId} className="font-medium">
            {option.label}
          </span>
          {recommended && (
            <span className="rounded bg-blue-100 px-2 py-0.5 text-xs font-medium text-blue-700">
              Recommended
            </span>
          )}
        </div>

        {/* Consequence */}
        <p className="text-sm text-slate-700">{option.consequence}</p>

        {/* Option impact */}
        {typeof option.impact === "string" && option.impact.trim() !== "" && (
          <p className="text-sm">{option.impact}</p>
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
                const how =
                  typeof (a as { how?: unknown }).how === "string"
                    ? (a as { how: string }).how
                    : undefined;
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

        {/* Supporters */}
        {supporters.length > 0 && (
          <div className="text-sm text-slate-700">
            {supporters.map((s, i) => (
              <div
                key={`${s.expert.who}-supporter-${i}`}
                className="flex gap-1"
              >
                <span>✓</span>
                <span>
                  {s.expert.who}
                  {stanceLabel(s.expert.stance) && (
                    <span className="ml-1 inline-block rounded bg-slate-200 px-1.5 py-0.5 text-xs">
                      {stanceLabel(s.expert.stance)}
                    </span>
                  )}
                  {" — "}
                  {s.why}
                </span>
              </div>
            ))}
          </div>
        )}

        {/* Opposers */}
        {opposers.length > 0 && (
          <div className="text-sm text-slate-700">
            {opposers.map((o, i) => (
              <div key={`${o.expert.who}-opposer-${i}`} className="flex gap-1">
                <span>✗</span>
                <span>
                  {o.expert.who}
                  {stanceLabel(o.expert.stance) && (
                    <span className="ml-1 inline-block rounded bg-slate-200 px-1.5 py-0.5 text-xs">
                      {stanceLabel(o.expert.stance)}
                    </span>
                  )}
                  {" — "}
                  {o.problem}
                </span>
              </div>
            ))}
          </div>
        )}

        {/* Others */}
        {others.length > 0 && (
          <p className="text-sm text-slate-500">
            {others.length === 1 && others[0]
              ? `${others[0].who} prefers another option`
              : `${others.length} experts prefer another option`}
          </p>
        )}
      </div>

      {/* Side button column */}
      <div className="flex items-start">
        <button
          type="button"
          aria-describedby={labelId}
          disabled={disabled}
          aria-expanded={
            option.needs_text && textOpen !== undefined ? textOpen : undefined
          }
          onClick={onSelect}
          className="whitespace-nowrap rounded border border-slate-400 px-3 py-1 text-sm disabled:opacity-50"
        >
          Select this option
        </button>
      </div>
    </fieldset>
  );
}
