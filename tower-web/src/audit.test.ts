// @vitest-environment node
// Source audit: shared query keys, snapshot fetching, status maps and time helpers each live in one place.
import { expect, test } from "vitest";

// The specifier is a variable because tsconfig carries no node types (as in repoColors.test.ts).
const fsModule = "node:fs";
const { readdirSync, readFileSync } = (await import(
  /* @vite-ignore */ fsModule
)) as {
  readdirSync: (
    path: URL,
    options: { recursive: true; encoding: "utf8" },
  ) => string[];
  readFileSync: (path: URL, encoding: "utf8") => string;
};

const SRC = new URL("./", import.meta.url);
const SOURCES = readdirSync(SRC, { recursive: true, encoding: "utf8" })
  .filter((path) => /\.tsx?$/.test(path) && !/\.test\.tsx?$/.test(path))
  .map((path) => ({ path, code: readFileSync(new URL(path, SRC), "utf8") }));

const HELPER = "(?:waited|dur|day|when|ago)";

const RULES: { name: string; pattern: RegExp; allowed: string[] }[] = [
  {
    name: "inline queryKey array",
    pattern: /\bqueryKey:\s*\[/,
    allowed: ["queries.ts"],
  },
  {
    name: "queryFn: getSnapshot",
    pattern: /\bqueryFn:\s*getSnapshot\b/,
    allowed: ["queries.ts", "ticketRef.ts"],
  },
  {
    name: "private status set or map",
    pattern: /\b(?:NEEDS_ME|KIND_OF_STATUS|STATUS_OF)\b/,
    allowed: [],
  },
  {
    name: "local time-formatting function declaration",
    pattern: new RegExp(`\\bfunction\\s+${HELPER}\\s*[(<]`),
    allowed: [],
  },
  {
    name: "local time-formatting function expression",
    pattern: new RegExp(
      `\\b(?:const|let|var)\\s+${HELPER}\\s*(?::[^\\n]+?)?=\\s*(?:async\\s+)?` +
        `(?:function\\b|(?:\\([^)]*\\)|\\w+)\\s*(?::[^=\\n]+)?=>)`,
    ),
    allowed: [],
  },
];

test("the audit reads the source tree", () => {
  expect(SOURCES.map((s) => s.path)).toContain("App.tsx");
});

test.each(RULES)("no $name in source files", ({ pattern, allowed }) => {
  const offenders = SOURCES.filter(
    (s) => !allowed.includes(s.path) && pattern.test(s.code),
  ).map((s) => s.path);
  expect(offenders).toEqual([]);
});

// #1564: every error is shown by ErrorNotice, which gives it a Copy Claude prompt button and a dismiss.
const ERROR_MARKUP: { what: string; pattern: RegExp }[] = [
  { what: 'role="alert"', pattern: /role="alert"/g },
  { what: "Last error", pattern: /Last error/g },
  // As a prop (`={`) or inside a template (`${`) it may be on its way to ErrorNotice. Braces with a `;` hold
  // statements and `return {` starts an object, so neither is markup.
  {
    what: "error.message as text",
    pattern:
      /(?<![=$]|\breturn )\{[^{};]*\b(?:error|err)\??\.message[^{};]*\}/g,
  },
  // `=>` inside an attribute does not end the tag.
  {
    what: "red text",
    pattern: /<(?:p|span|div|li)\b(?:=>|[^>])*\btext-red-\d/g,
  },
];

/** Red or alert markup that is not an error, as the exact number of hits in each file. */
const NOT_ERRORS: Record<string, { count: number; why: string }> = {
  "components/FlowSections.tsx": {
    count: 1,
    why: "colour of a review or check result row",
  },
  "components/HumanSteps.tsx": {
    count: 1,
    why: "warning that a typed value looks like a secret",
  },
  "components/MergeGate.tsx": { count: 1, why: "merge conflict warning" },
  "components/MergeRecapPanel.tsx": { count: 1, why: "main-frozen warning" },
  "components/OptionCard.tsx": { count: 1, why: "the Risk label of an option" },
  "components/RepoColorPicker.tsx": { count: 2, why: "form validation hint" },
  "components/TicketCard.tsx": { count: 1, why: "stale marker" },
  "routes/Orchestrators.tsx": { count: 2, why: "form validation hint" },
  "routes/Running.tsx": { count: 1, why: "the no live process status" },
};

function errorMarkup(code: string): string[] {
  return ERROR_MARKUP.flatMap(({ what, pattern }) =>
    [...code.matchAll(pattern)].map(() => what),
  );
}

/** Files whose number of hits is not the allowed one, in either direction. */
function guardErrors(
  sources: { path: string; code: string }[],
  allowed: Record<string, { count: number; why: string }>,
): string[] {
  const out: string[] = [];
  for (const { path, code } of sources) {
    if (path === "components/ErrorNotice.tsx") continue;
    const hits = errorMarkup(code);
    const want = allowed[path]?.count ?? 0;
    if (hits.length !== want)
      out.push(
        `${path}: ${hits.length} hits, ${want} allowed (${hits.join(", ")})`,
      );
  }
  for (const path of Object.keys(allowed))
    if (!sources.some((s) => s.path === path))
      out.push(`${path}: no such file`);
  return out;
}

test("errors are shown only through ErrorNotice", () => {
  expect(guardErrors(SOURCES, NOT_ERRORS)).toEqual([]);
});

test.each([
  '<p role="alert">{message}</p>',
  "<dd>Last error: {state.last_error}</dd>",
  "<b>{q.error.message}</b>",
  "<b>{error.message}</b>",
  "<b>{error?.message}</b>",
  "<b>{err.message}</b>",
  '<p onClick={() => go()} className="text-red-700">{text}</p>',
  "<b>{add.isError ? add.error?.message : null}</b>",
  '<span className="ml-1 text-xs text-red-700">{cmd.error}</span>',
])("the error guard reports %s", (code) => {
  expect(guardErrors([{ path: "New.tsx", code }], {})).toHaveLength(1);
});

test("the error guard lets a message prop and a red button through", () => {
  const code =
    '<ErrorNotice message={q.error.message} /><button className="border-red-500 text-red-700" />';
  expect(guardErrors([{ path: "New.tsx", code }], {})).toEqual([]);
});

test("the error guard reports a stale allowlist entry", () => {
  const allowed = { "New.tsx": { count: 1, why: "gone" } };
  expect(
    guardErrors([{ path: "New.tsx", code: "<p>ok</p>" }], allowed),
  ).toHaveLength(1);
  expect(guardErrors([], allowed)).toEqual(["New.tsx: no such file"]);
});
