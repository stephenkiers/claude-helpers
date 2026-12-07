// Tests for the search module: pure matchesQuery function.
// Base fields: { issue: 12, title: "Fix the v99 parser", stage: "merge_gate", priority: "high",
//               repo: "acme", status: "merge_gate", epic: "Tower Search", kind: null, reason: null }

import { expect, test } from "vitest";
import type { SearchFields } from "./search";
import { matchesQuery } from "./search";

function baseFields(): SearchFields {
  return {
    issue: 12,
    title: "Fix the v99 parser",
    stage: "merge_gate",
    priority: "high",
    repo: "acme",
    status: "merge_gate",
    epic: "Tower Search",
    kind: null,
    reason: null,
  };
}

test("empty query and whitespace-only query match everything", () => {
  const fields = baseFields();
  expect(matchesQuery(fields, "")).toBe(true);
  expect(matchesQuery(fields, "   ")).toBe(true);
});

test("#12 and 12 match issue 12 by prefix, and 120 and 123, but not 112", () => {
  const fields = baseFields();
  expect(matchesQuery(fields, "#12")).toBe(true);
  expect(matchesQuery(fields, "12")).toBe(true);
  expect(matchesQuery({ ...fields, issue: 120 }, "#12")).toBe(true);
  expect(matchesQuery({ ...fields, issue: 123 }, "12")).toBe(true);
  expect(matchesQuery({ ...fields, issue: 112 }, "#12")).toBe(false);
  expect(matchesQuery({ ...fields, issue: 112 }, "12")).toBe(false);
});

test("99 does not match issue 12 with title 'Fix the v99 parser'", () => {
  const fields = baseFields();
  expect(matchesQuery(fields, "99")).toBe(false);
});

test("#12abc is plain text and does not match issue 12 without that text", () => {
  const fields = baseFields();
  expect(matchesQuery(fields, "#12abc")).toBe(false);
});

test("FIX and fix both match title 'Fix the v99 parser'", () => {
  const fields = baseFields();
  expect(matchesQuery(fields, "FIX")).toBe(true);
  expect(matchesQuery(fields, "fix")).toBe(true);
});

test("'pars' substring matches title 'Fix the v99 parser'", () => {
  const fields = baseFields();
  expect(matchesQuery(fields, "pars")).toBe(true);
});

test("STATUS:Merge_Gate matches status merge_gate, the same as status:merge_gate", () => {
  const fields = baseFields();
  expect(matchesQuery(fields, "STATUS:Merge_Gate")).toBe(true);
  expect(matchesQuery(fields, "status:merge_gate")).toBe(true);
});

test("merge_gate, merge gate, and merge all match stage merge_gate", () => {
  const fields = baseFields();
  expect(matchesQuery(fields, "merge_gate")).toBe(true);
  expect(matchesQuery(fields, "merge gate")).toBe(true);
  expect(matchesQuery(fields, "merge")).toBe(true);
});

test("status:stopped does not match status merge_gate, but stage:merge_gate does", () => {
  const fields = baseFields();
  expect(matchesQuery(fields, "status:stopped")).toBe(false);
  expect(matchesQuery(fields, "stage:merge_gate")).toBe(true);
});

test("priority:high, repo:acme, and epic:tower each match", () => {
  const fields = baseFields();
  expect(matchesQuery(fields, "priority:high")).toBe(true);
  expect(matchesQuery(fields, "repo:acme")).toBe(true);
  expect(matchesQuery(fields, "epic:tower")).toBe(true);
});

test("repo:other does not match repo acme", () => {
  const fields = baseFields();
  expect(matchesQuery(fields, "repo:other")).toBe(false);
});

test("kind:stop matches a row with kind stop, and does not match a row with kind null", () => {
  const fields = baseFields();
  expect(matchesQuery({ ...fields, kind: "stop" }, "kind:stop")).toBe(true);
  expect(matchesQuery(fields, "kind:stop")).toBe(false);
});

test("status:queued does not match status null and stage queued", () => {
  const fields = { ...baseFields(), status: null, stage: "queued" };
  expect(matchesQuery(fields, "status:queued")).toBe(false);
  expect(matchesQuery(fields, "stage:queued")).toBe(true);
  expect(matchesQuery(fields, "queued")).toBe(true);
});

test("# and status: impose no constraint", () => {
  const fields = baseFields();
  expect(matchesQuery(fields, "#")).toBe(true);
  expect(matchesQuery(fields, "status:")).toBe(true);
  expect(matchesQuery(fields, "status: fix")).toBe(true);
});

test("repo:a:b matches repo a:b and does not match repo a", () => {
  const fields = baseFields();
  expect(matchesQuery({ ...fields, repo: "a:b" }, "repo:a:b")).toBe(true);
  expect(matchesQuery({ ...fields, repo: "a" }, "repo:a:b")).toBe(false);
});

test("title:fix is an unknown prefix, becomes plain text, and does not match", () => {
  const fields = baseFields();
  expect(matchesQuery(fields, "title:fix")).toBe(false);
});

test("http://x is plain text and does not match", () => {
  const fields = baseFields();
  expect(matchesQuery(fields, "http://x")).toBe(false);
});

test("fix acme matches (AND), but fix other does not", () => {
  const fields = baseFields();
  expect(matchesQuery(fields, "fix acme")).toBe(true);
  expect(matchesQuery(fields, "fix other")).toBe(false);
});

test("null and undefined do not match text tokens", () => {
  const fields = baseFields();
  expect(matchesQuery(fields, "null")).toBe(false);
  expect(matchesQuery(fields, "undefined")).toBe(false);
});

test("a token does not match across field boundaries: parseracme does not match", () => {
  const fields = baseFields();
  expect(matchesQuery(fields, "parser acme")).toBe(true);
  expect(matchesQuery(fields, "parseracme")).toBe(false);
});

test("kind and reason are searched as plain text", () => {
  const fields = { ...baseFields(), kind: "stop", reason: "check timeout" };
  expect(matchesQuery(fields, "stop")).toBe(true);
  expect(matchesQuery(fields, "timeout")).toBe(true);
});
