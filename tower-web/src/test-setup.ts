import "@testing-library/jest-dom/vitest";
import { afterEach } from "vitest";
import { resetDismissed } from "./dismissStore";

// Dismissed errors live in module memory, so one test's dismissal would hide another's error.
afterEach(resetDismissed);

// jsdom has no scrollTo; the router's scroll restoration calls it on every navigation.
if (typeof window !== "undefined") window.scrollTo = () => {};
