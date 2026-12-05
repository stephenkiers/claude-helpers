import type { CardOption, Expert, QuestionCard } from "../types";

/**
 * Pick the first non-empty impact/risk/outcome text from a card.
 * Returns an object with the source, text, and label, or null if none exist.
 * `source` has no renderer yet (Card shows `label`); it names the field for a later reader and for tests.
 */
export function pickImpact(card: QuestionCard): {
  source: "impact" | "risk" | "outcome";
  text: string;
  label: string;
} | null {
  // Check card.impact first
  if (typeof card.impact === "string" && card.impact.trim() !== "") {
    return { source: "impact", text: card.impact, label: "" };
  }
  // Then card.risk
  if (typeof card.risk === "string" && card.risk.trim() !== "") {
    return { source: "risk", text: card.risk, label: "from the risk" };
  }
  // Then card.outcome
  if (typeof card.outcome === "string" && card.outcome.trim() !== "") {
    return {
      source: "outcome",
      text: card.outcome,
      label: "from what you get under the recommendation",
    };
  }
  return null;
}

/**
 * Partition experts into supporters, opposers, and others for a given option.
 */
export function partition(
  card: QuestionCard,
  option: CardOption,
): {
  supporters: { expert: Expert; why: string }[];
  opposers: { expert: Expert; problem: string }[];
  others: Expert[];
} {
  const supporters: { expert: Expert; why: string }[] = [];
  const opposers: { expert: Expert; problem: string }[] = [];
  const others: Expert[] = [];

  const experts = Array.isArray(card.experts) ? card.experts : [];
  for (const expert of experts) {
    // Skip non-object entries
    if (!expert || typeof expert !== "object") {
      continue;
    }

    // Check if they favor this option
    if (expert.favours === option.id) {
      supporters.push({ expert, why: expert.why });
    } else if (
      Array.isArray(expert.criticisms) &&
      expert.criticisms.length > 0
    ) {
      // Look for the first criticism for this option
      const criticism = expert.criticisms.find(
        (c) => c && typeof c === "object" && c.option === option.id,
      );
      const problem =
        criticism &&
        typeof criticism === "object" &&
        typeof criticism.problem === "string"
          ? criticism.problem.trim()
          : "";
      if (problem !== "") {
        opposers.push({ expert, problem });
      } else {
        others.push(expert);
      }
    } else {
      others.push(expert);
    }
  }

  return { supporters, opposers, others };
}

/**
 * Convert a stance value to a display label.
 */
export function stanceLabel(stance: Expert["stance"]): string | null {
  if (typeof stance !== "string") {
    return null;
  }
  const trimmed = stance.trim();
  if (trimmed === "") {
    return null;
  }
  if (trimmed === "hold") {
    return "held";
  }
  if (trimmed === "moved") {
    return "moved";
  }
  if (trimmed === "absent") {
    return "absent";
  }
  return trimmed;
}
