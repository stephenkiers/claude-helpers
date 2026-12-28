import { type ReactNode, useState } from "react";
import { LinkedText } from "./RefLink";

/** Text with `backticked` spans shown as code, and URLs and issue or PR numbers shown as links. */
function CodeText(props: { text: string }) {
  const parts = props.text.split(/`([^`\n]+)`/);
  return (
    <>
      {parts.map((part, i) =>
        i % 2 === 1 ? (
          <code
            key={i}
            className="rounded bg-slate-500/15 px-1 font-mono text-[0.9em]"
          >
            <LinkedText text={part} code />
          </code>
        ) : (
          <LinkedText key={i} text={part} />
        ),
      )}
    </>
  );
}

/**
 * A code span (skipped over), or a `**bold**` span that may hold code. Bold must start after a space or "("
 * and end before a space or punctuation, so a glob such as src/**\/*.ts stays as written.
 */
const SPANS =
  /(`[^`\n]+`)|(?<=^|[\s(])\*\*(?=\S)((?:`[^`\n]+`|[^`\n])+?)(?<=\S)\*\*(?=$|[\s.,:;!?)])/g;

/** CodeText, plus `**bold**`. Everything is rendered as text, never as HTML. */
export function RichText(props: { text: string }) {
  const out: ReactNode[] = [];
  let done = 0;
  for (const m of props.text.matchAll(SPANS)) {
    if (m[2] === undefined) continue;
    out.push(
      <CodeText key={done} text={props.text.slice(done, m.index)} />,
      <strong key={`b${m.index}`}>
        <CodeText text={m[2]} />
      </strong>,
    );
    done = m.index + m[0].length;
  }
  out.push(<CodeText key={done} text={props.text.slice(done)} />);
  return <>{out}</>;
}

/** Split into sentences, never inside a backticked span. */
export function sentences(text: string): string[] {
  const out: string[] = [];
  for (const part of text.trim().split(/(?<=[.!?])\s+(?=["'`(]?[A-Z#])/)) {
    const last = out[out.length - 1];
    if (last !== undefined && (last.split("`").length - 1) % 2 === 1) {
      out[out.length - 1] = `${last} ${part}`;
    } else if (part) {
      out.push(part);
    }
  }
  return out;
}

/** The first sentence, with the rest behind "more". */
export function Brief(props: { text: string; label?: string }) {
  const [open, setOpen] = useState(false);
  const [first, ...rest] = sentences(props.text);
  if (!first) return null;
  return (
    <p>
      <RichText text={open ? props.text : first} />
      {rest.length > 0 && (
        <button
          type="button"
          aria-expanded={open}
          aria-label={
            props.label === undefined
              ? undefined
              : `${open ? "less" : "more"}: ${props.label}`
          }
          onClick={() => setOpen(!open)}
          className="ml-2 cursor-pointer text-sm text-blue-700 underline"
        >
          {open ? "less" : "more"}
        </button>
      )}
    </p>
  );
}
