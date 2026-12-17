import { type FormEvent, useState } from "react";
import { postAddPlan, postCommand } from "../api";
import { PRESETS, toPriority } from "../priority";
import type { AddPlan, CommandPayloads, Priority } from "../types";
import { errorText, useCommand } from "../useCommand";
import { CommandState } from "./CommandState";

/** True when there is something to confirm: an offer, or a link found on GitHub. */
function needsConfirm(plan: AddPlan): boolean {
  return plan.offers.length > 0 || plan.links.some((l) => l.source !== "given");
}

function describe(plan: AddPlan, link: AddPlan["links"][number]): string {
  const offer = plan.offers.find((o) => o.issue === link.issue);
  const what = offer
    ? offer.title
    : link.queued
      ? "already queued"
      : `${link.state}, not queued`;
  const flow = link.flow ? `, flow running at ${link.flow}` : "";
  return `#${link.issue} ${what} (required by #${link.from}, ${link.source}${flow})`;
}

/** Add a ticket by issue number; its open requirements are listed once before anything is queued. */
export function AddTicket({ repos }: { repos: string[] }) {
  const [chosen, setChosen] = useState("");
  const repo = repos.includes(chosen) ? chosen : (repos[0] ?? "");
  const [issue, setIssue] = useState("");
  const [priority, setPriority] = useState<Priority | null>(null);
  const [pending, setPending] = useState<{
    repo: string;
    plan: AddPlan;
  } | null>(null);
  const [working, setWorking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const command = useCommand(repo);

  /** Queue the payloads in order; the last one (the asked-for ticket) is followed to its outcome. */
  async function queue(to: string, payloads: CommandPayloads["add"][]) {
    const last = payloads[payloads.length - 1];
    if (!last) return;
    const queued: number[] = [];
    for (const payload of payloads.slice(0, -1)) {
      try {
        await postCommand(to, "add", payload);
      } catch (err) {
        if (queued.length === 0) throw err;
        const names = queued.map((n) => `#${n}`).join(", ");
        throw new Error(`${errorText(err)} (already queued: ${names})`);
      }
      queued.push(payload.issue);
    }
    command.send({ kind: "add", payload: last }, to);
    setPending(null);
    setIssue("");
  }

  async function run(work: () => Promise<void>) {
    setWorking(true);
    setError(null);
    try {
      await work();
    } catch (err) {
      setError(errorText(err));
    } finally {
      setWorking(false);
    }
  }

  function submit(e: FormEvent) {
    e.preventDefault();
    const number = Number(issue);
    if (!Number.isInteger(number) || number <= 0) return;
    command.reset();
    void run(async () => {
      const plan = await postAddPlan(repo, number, priority);
      if (needsConfirm(plan)) setPending({ repo, plan });
      else await queue(repo, plan.accept);
    });
  }

  if (repos.length === 0) return null;
  const locked = working || command.busy || pending !== null;
  return (
    <div data-testid="add-ticket" className="space-y-2 text-sm">
      <form onSubmit={submit} className="flex flex-wrap items-center gap-2">
        <span className="font-semibold">Add ticket</span>
        <select
          aria-label="Repository for new ticket"
          value={repo}
          disabled={locked}
          onChange={(e) => setChosen(e.target.value)}
          className="rounded border px-1"
        >
          {repos.map((r) => (
            <option key={r} value={r}>
              {r}
            </option>
          ))}
        </select>
        <input
          aria-label="Issue number"
          type="number"
          min={1}
          step={1}
          value={issue}
          disabled={locked}
          onChange={(e) => setIssue(e.target.value)}
          className="w-24 rounded border px-1"
        />
        <select
          aria-label="Priority for new ticket"
          value={priority ?? ""}
          disabled={locked}
          onChange={(e) =>
            setPriority(
              e.target.value === "" ? null : toPriority(e.target.value),
            )
          }
          className="rounded border px-1"
        >
          {/* No priority is sent until one is picked, so an add never overwrites a stored one. */}
          <option value="">default</option>
          {PRESETS.map((p) => (
            <option key={p.label} value={p.value}>
              {`${p.label} (${p.value})`}
            </option>
          ))}
        </select>
        <button
          type="submit"
          disabled={locked || issue === ""}
          className="rounded border px-2 disabled:opacity-50"
        >
          Add
        </button>
      </form>
      {pending ? (
        <div data-testid="add-plan" className="space-y-1 rounded border p-2">
          {pending.plan.incomplete ? (
            <p className="text-amber-800 font-semibold">
              Plan is incomplete: requirements lookup may have failed. Confirm
              before queueing.
            </p>
          ) : (
            <p>
              Requirements found for #{pending.plan.issue} {pending.plan.title}:
            </p>
          )}
          <ul className="list-disc pl-5">
            {pending.plan.links
              .filter(
                (l) =>
                  l.source !== "given" ||
                  pending.plan.offers.some((o) => o.issue === l.issue),
              )
              .map((l) => (
                <li key={`${l.from}-${l.issue}`}>
                  {describe(pending.plan, l)}
                </li>
              ))}
          </ul>
          {pending.plan.warnings?.map((w) => (
            <p key={w} className="text-amber-800">
              {w}
            </p>
          ))}
          <div className="flex gap-2">
            <button
              type="button"
              disabled={working}
              onClick={() =>
                void run(() => queue(pending.repo, pending.plan.accept))
              }
              className="rounded border px-2"
            >
              Confirm
            </button>
            <button
              type="button"
              disabled={working}
              onClick={() =>
                void run(() => queue(pending.repo, pending.plan.decline))
              }
              className="rounded border px-2"
            >
              Add without them
            </button>
            <button
              type="button"
              disabled={working}
              onClick={() => setPending(null)}
              className="rounded border px-2"
            >
              Cancel
            </button>
          </div>
        </div>
      ) : null}
      {error ? (
        <p role="alert" className="text-red-700">
          {error}
        </p>
      ) : null}
      <CommandState phase={command.phase} error={command.error} />
    </div>
  );
}
