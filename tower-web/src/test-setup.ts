import "@testing-library/jest-dom/vitest";
import { afterEach } from "vitest";

// Dismissed errors live in module memory, so one test's dismissal would hide another's error.
// Imported late: a static import here would load ./api before a test file can mock it.
afterEach(async () => (await import("./dismissStore")).resetDismissed());

// jsdom has no scrollTo; the router's scroll restoration calls it on every navigation.
if (typeof window !== "undefined") window.scrollTo = () => {};
