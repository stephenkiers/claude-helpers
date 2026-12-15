/** A piece of card text: plain, a URL, or something that may name an issue or PR. */
export type Segment =
  | { type: "text"; text: string }
  | { type: "url"; text: string }
  | {
      type: "ref";
      text: string;
      /** "" for the card's own repo, else "name" or "owner/name". */
      target: string;
      number: number;
      /** A number with no `#` or "PR": linked only while it is open. */
      bare: boolean;
    };

const PATTERN = new RegExp(
  [
    // 1: URL
    String.raw`(https?:\/\/[^\s<>"'\x60]+)`,
    // 2, 3: "PR 12", "issue #12", "pull request 12"
    String.raw`(?<![\w/#-])((?:PR|pr|[Ii]ssue|[Pp]ull request|[Nn]umber)\s+#?([1-9]\d{0,6}))(?![\w-])`,
    // 4, 5, 6: "#12", "name#12", "owner/name#12"
    String.raw`(?<![\w./#&-])(((?:[\w-]+\/)?[\w.-]*[A-Za-z_][\w.-]*)?#([1-9]\d{0,6}))(?![\w-])`,
    // 7: a bare number of 2 to 6 digits that is not part of a date, version, amount or range
    String.raw`(?<![\w.,:/#$+-])([1-9]\d{1,5})(?![\w%/-]|[.,:]\d)`,
  ].join("|"),
  "g",
);

/** Drop sentence punctuation and unmatched closing brackets from the end of a URL. */
function trimUrl(url: string): string {
  let out = url;
  for (;;) {
    const last = out.slice(-1);
    const open = last === ")" ? "(" : last === "]" ? "[" : null;
    const unmatched =
      open !== null && out.split(open).length < out.split(last).length;
    if (!".,;:!?".includes(last) && !unmatched) return out;
    out = out.slice(0, -1);
  }
}

export function segments(text: string): Segment[] {
  const out: Segment[] = [];
  let done = 0;
  for (const m of text.matchAll(PATTERN)) {
    const [, url, worded, wordedN, short, target, shortN, bare] = m;
    const found: Segment = url
      ? { type: "url", text: trimUrl(url) }
      : {
          type: "ref",
          text: worded ?? short ?? bare ?? "",
          target: target ?? "",
          number: Number(wordedN ?? shortN ?? bare),
          bare: Boolean(bare),
        };
    if (m.index > done)
      out.push({ type: "text", text: text.slice(done, m.index) });
    out.push(found);
    done = m.index + found.text.length;
  }
  if (done < text.length) out.push({ type: "text", text: text.slice(done) });
  return out;
}
