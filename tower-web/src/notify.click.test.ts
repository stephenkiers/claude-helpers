// What a click on a desktop notification does.
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { createNotifier } from "./notify";
import { asking, needsEntry } from "./test-tower";

class FakeNotification {
  static permission = "granted";
  static requestPermission = vi.fn();
  static made: FakeNotification[] = [];
  onclick: (() => void) | null = null;
  close = vi.fn();
  constructor(public title: string) {
    FakeNotification.made.push(this);
  }
}

const focus = vi.fn();

beforeEach(() => {
  FakeNotification.made = [];
  focus.mockReset();
  vi.stubGlobal("Notification", FakeNotification);
  vi.spyOn(window, "focus").mockImplementation(focus);
});
afterEach(() => {
  vi.unstubAllGlobals();
  vi.restoreAllMocks();
});

/** The one notification shown when #12 starts waiting. */
function notified(notifier: ReturnType<typeof createNotifier>) {
  notifier.update(asking([]));
  notifier.update(asking([needsEntry()]));
  expect(FakeNotification.made).toHaveLength(1);
  return FakeNotification.made[0] as FakeNotification;
}

test("a click focuses the window, opens the ticket and closes the notification", () => {
  const onOpen = vi.fn();
  const n = notified(createNotifier(onOpen));
  expect(onOpen).not.toHaveBeenCalled();
  n.onclick?.();
  expect(focus).toHaveBeenCalledOnce();
  expect(onOpen).toHaveBeenCalledExactlyOnceWith("alpha", 12);
  expect(n.close).toHaveBeenCalledOnce();
});

test("without an onOpen it still notifies, and leaves the click alone", () => {
  const n = notified(createNotifier());
  expect(n.title).toContain("Tower: ");
  expect(n.onclick).toBeNull();
});
