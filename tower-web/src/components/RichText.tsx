import { useState } from "react";
import { LinkedText } from "./RefLink";

/**
 * Text with `backticked` spans shown as code, and URLs and issue or PR numbers shown as links.
 * Everything is rendered as text, never as HTML.
 */
export function RichText(props: { text: string }) {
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
