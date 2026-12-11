import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import type { ReactElement } from "react";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { TOKEN_KEY } from "../api";
import { StopActions, StopSummary } from "./StopDetail";

const fetchMock = vi.fn();

function reply(body: unknown, status = 200) {
  return { ok: status < 400, status, statusText: "x", json: async () => body };
}

function wrap(ui: ReactElement) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>{ui}</QueryClientProvider>,
  );
}

const stop = {
  cls: "human",
  reason: "blocked on a spec file",
  stage: "implement",
  evidence: "",
  tried: [],
  resume_command: "python3 -m scripts.flow3 resume alpha 7",
};

beforeEach(() => {
  fetchMock.mockReset();
  fetchMock.mockImplementation(async (url: unknown) => {
    const u = String(url);
    if (u.startsWith("/api/flow-log"))
      return reply({
        name: "001-fast-aaaa.log",
        text: "FAILED test_x",
        truncated: false,
      });
    return reply({ id: "c1" });
  });
  vi.stubGlobal("fetch", fetchMock);
  sessionStorage.setItem(TOKEN_KEY, "tok");
});

afterEach(() => {
  vi.unstubAllGlobals();
  sessionStorage.clear();
});

test("StopSummary shows the worktree and blocked files as text, never as markup", () => {
  wrap(
    <StopSummary
      stage={stop.stage}
      cls={stop.cls}
      reason={stop.reason}
      repo="alpha"
      flow="7-alpha-aaaa"
      worktree="/w/t"
      blocked={{
        needs: "other_file",
        what: "cannot edit tests/test_a.py",
        files: ["tests/test_a.py", "<b>x</b>"],
      }}
    />,
  );
  expect(screen.getAllByText(/\/w\/t/).length).toBeGreaterThan(0);
  expect(screen.getAllByText("tests/test_a.py").length).toBeGreaterThan(0);
  expect(screen.getAllByText("<b>x</b>").length).toBeGreaterThan(0);
  expect(document.querySelector("b")).toBeNull();
});

test("StopActions offers I fixed it, resume when blocked, and plain Resume otherwise", () => {
  const { unmount } = wrap(
    <StopActions
      repo="alpha"
      issue={7}
      stage="implement"
      blocked={{ needs: "other_file", what: "x", files: ["tests/test_a.py"] }}
      disabled={false}
    />,
  );
  expect(
    screen.getByRole("button", { name: "I fixed it, resume" }),
  ).toBeTruthy();
  expect(screen.queryByRole("button", { name: "Resume" })).toBeNull();
  unmount();
  wrap(
    <StopActions
      repo="alpha"
      issue={7}
      stage="implement"
      blocked={null}
      disabled={false}
    />,
  );
  expect(screen.getByRole("button", { name: "Resume" })).toBeTruthy();
});

test("Release spec files and resume shows only for other_file with files, and posts issue only", async () => {
  const { unmount } = wrap(
    <StopActions
      repo="alpha"
      issue={7}
      stage="implement"
      blocked={{ needs: "other_file", what: "x", files: ["tests/test_a.py"] }}
      disabled={false}
    />,
  );
  fireEvent.click(
    screen.getByRole("button", { name: "Release spec files and resume" }),
  );
  await waitFor(() => {
    const post = fetchMock.mock.calls.find(
      (c) => String(c[0]) === "/api/command",
    );
    if (!post) throw new Error("no command posted");
    const body = JSON.parse(String((post[1] as RequestInit).body));
    expect(body.kind).toBe("release_resume");
    expect(body.payload).toEqual({ issue: 7 });
  });
  unmount();
  wrap(
    <StopActions
      repo="alpha"
      issue={7}
      stage="implement"
      blocked={{ needs: "human", what: "x", files: [] }}
      disabled={false}
    />,
  );
  expect(
    screen.queryByRole("button", { name: "Release spec files and resume" }),
  ).toBeNull();
});

test("Release spec files and resume is not offered once the release was applied (#915)", () => {
  wrap(
    <StopActions
      repo="alpha"
      issue={7}
      stage="implement"
      blocked={{
        needs: "other_file",
        what: "x",
        files: ["tests/test_a.py"],
        released: true,
      }}
      disabled={false}
    />,
  );
  expect(
    screen.queryByRole("button", { name: "Release spec files and resume" }),
  ).toBeNull();
});

test("the check log is fetched only when Check log (tail) is opened; log_tail shows with no request", async () => {
  wrap(
    <StopSummary
      stage={stop.stage}
      cls={stop.cls}
      reason={stop.reason}
      repo="alpha"
      flow="7-alpha-aaaa"
      blocked={{
        needs: "other_file",
        what: "x",
        files: [],
        log: "001-fast-aaaa.log",
      }}
    />,
  );
  const logCalls = () =>
    fetchMock.mock.calls.filter((c) => String(c[0]).startsWith("/api/flow-log"))
      .length;
  expect(logCalls()).toBe(0);
  fireEvent.click(screen.getByText("Check log (tail)"));
  expect(await screen.findByText(/FAILED test_x/)).toBeTruthy();
  expect(logCalls()).toBeGreaterThan(0);
});

test("a log_tail in the stop is shown directly with no request", () => {
  wrap(
    <StopSummary
      stage={stop.stage}
      cls={stop.cls}
      reason={stop.reason}
      repo="alpha"
      flow="7-alpha-aaaa"
      blocked={{
        needs: "other_file",
        what: "x",
        files: [],
        log_tail: "tail text here",
      }}
    />,
  );
  expect(screen.getByText("tail text here")).toBeTruthy();
  expect(
    fetchMock.mock.calls.filter((c) => String(c[0]).startsWith("/api/flow-log"))
      .length,
  ).toBe(0);
});

test("StopActions offers release only for a stop at the implement stage", () => {
  wrap(
    <StopActions
      repo="alpha"
      issue={7}
      stage="fix"
      blocked={{ needs: "other_file", what: "x", files: ["tests/test_a.py"] }}
    />,
  );
  expect(
    screen.getByRole("button", { name: "I fixed it, resume" }),
  ).toBeTruthy();
  expect(
    screen.queryByRole("button", { name: "Release spec files and resume" }),
  ).toBeNull();
});

test("StopActions asks to commit and lists the files when the worktree is dirty", () => {
  wrap(
    <StopActions
      repo="alpha"
      issue={7}
      stage="implement"
      blocked={{ needs: "other_file", what: "x", files: ["tests/test_a.py"] }}
      dirty={["src/hand_fix.py"]}
    />,
  );
  expect(screen.getByTestId("stop-dirty-files").textContent).toContain(
    "src/hand_fix.py",
  );
  expect(
    screen.getByRole("button", { name: "Commit and resume" }),
  ).toBeTruthy();
  expect(screen.queryByRole("button", { name: /Release|Resume$/ })).toBeNull();
});

function postedBodies(): { kind: string; payload: unknown }[] {
  return fetchMock.mock.calls
    .filter((c) => String(c[0]) === "/api/command")
    .map((c) => JSON.parse(String((c[1] as RequestInit).body)));
}

test("a dirty implement stop with spec files offers Commit, release and resume and sends commit_release_resume", async () => {
  wrap(
    <StopActions
      repo="alpha"
      issue={7}
      stage="implement"
      blocked={{ needs: "other_file", what: "x", files: ["tests/test_a.py"] }}
      dirty={["src/hand_fix.py"]}
    />,
  );
  expect(screen.getByTestId("stop-release-files").textContent).toContain(
    "tests/test_a.py",
  );
  fireEvent.click(
    screen.getByRole("button", { name: "Commit, release and resume" }),
  );
  await waitFor(() => {
    expect(postedBodies().map((b) => b.kind)).toEqual([
      "commit_release_resume",
    ]);
  });
  expect(postedBodies()[0].payload).toEqual({ issue: 7 });
});

test("a dirty stop at the fix stage does not offer Commit, release and resume", () => {
  wrap(
    <StopActions
      repo="alpha"
      issue={7}
      stage="fix"
      blocked={{ needs: "other_file", what: "x", files: ["tests/test_a.py"] }}
      dirty={["src/hand_fix.py"]}
    />,
  );
  expect(
    screen.getByRole("button", { name: "Commit and resume" }),
  ).toBeTruthy();
  expect(
    screen.queryByRole("button", { name: "Commit, release and resume" }),
  ).toBeNull();
});

test("a dirty file in dirtyProtected renders with ' (protected)' and the others do not", () => {
  wrap(
    <StopActions
      repo="alpha"
      issue={7}
      stage="implement"
      blocked={null}
      dirty={["tests/test_a.py", "src/hand_fix.py"]}
      dirtyProtected={["tests/test_a.py"]}
    />,
  );
  expect(screen.getByText("tests/test_a.py (protected)")).toBeTruthy();
  expect(screen.getByText("src/hand_fix.py")).toBeTruthy();
  expect(screen.queryByText("src/hand_fix.py (protected)")).toBeNull();
});

test("a merge-stage dirty stop shows the re-ship note", () => {
  wrap(
    <StopActions
      repo="alpha"
      issue={7}
      stage="merge"
      blocked={null}
      dirty={["src/hand_fix.py"]}
    />,
  );
  expect(screen.getByTestId("stop-merge-note").textContent).toContain(
    "the merge gate will ask again",
  );
});
