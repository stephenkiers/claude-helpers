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
