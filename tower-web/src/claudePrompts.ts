import type { NeedsEntry } from "./types";

function shellQuote(text: string): string {
  return `'${text.replace(/'/g, "'\\''")}'`;
}

/** Open Claude in the flow's worktree, already told what to look at. */
export function claudeCommand(worktree: string, prompt: string): string {
  return `cd ${shellQuote(worktree)} && claude ${shellQuote(prompt)}`;
}

/** The opening message for a card: which ticket, where it is, and what Claude must not do on its own. */
export function cardPrompt(entry: NeedsEntry): string {
  const ticket = `issue #${entry.issue} (repo ${entry.repo})`;
  if (entry.kind === "merge") {
    return `I am at the flow3 merge gate for ${ticket}. Load it with /flow3 gate ${entry.issue}, compare the branch with its base, and tell me where it stands and what could go wrong. Do not merge, send back or stop it unless I say so.`;
  }
  if (entry.kind === "problem") {
    return `flow3 stopped on ${ticket} at the ${entry.stage ?? "launch"} stage. Load it with the /flow3 skill, explain why it stopped and help me fix it. Do not resume it unless I say so.`;
  }
  return `flow3 is waiting on my answers for ${ticket}. Load its open questions with the /flow3 skill and talk them through with me. Do not answer any unless I say so.`;
}
