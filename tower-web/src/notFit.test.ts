import { describe, expect, it } from "vitest";
import { isNotFit, type Suitability } from "./types";

describe("isNotFit", () => {
  it("is false when there is no suitability, including an empty object", () => {
    expect(isNotFit({ suitability: null })).toBe(false);
    expect(isNotFit({ suitability: {} as Suitability })).toBe(false);
  });

  it("is true for a declined ticket", () => {
    const suitability: Suitability = {
      state: "declined",
      reason: "no",
      copy_prompt: "p",
      text_sha: "s",
    } as Suitability;
    expect(isNotFit({ suitability })).toBe(true);
  });
});
