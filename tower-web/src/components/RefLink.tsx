import { useQuery } from "@tanstack/react-query";
import { createContext, type ReactNode, useContext } from "react";
import { getRef } from "../api";
import { type Segment, segments } from "./refs";

/** The Tower repo whose card is being shown. Without it, numbers stay plain text. */
export const RefRepo = createContext<string | null>(null);

const STALE_MS = 5 * 60 * 1000;

function Anchor(props: { href: string; title?: string; children: ReactNode }) {
  return (
    <a
      href={props.href}
      title={props.title}
      target="_blank"
      rel="noreferrer"
      className="break-words text-blue-700 underline"
    >
      {props.children}
    </a>
  );
}

/** Plain text until the server says the number is a real issue or PR. */
function RefLink(props: {
  repo: string;
  segment: Extract<Segment, { type: "ref" }>;
}) {
  const { repo, segment } = props;
  const { target, number, bare, text } = segment;
  const { data } = useQuery({
    queryKey: ["ref", repo, target, number],
    queryFn: () => getRef(repo, target, number),
    staleTime: STALE_MS,
    retry: false,
  });
  const ref = data?.ref;
  if (!ref || (bare && !ref.open)) return text;
  return (
    <Anchor href={ref.url} title={ref.title}>
      {text}
    </Anchor>
  );
}

/** `code`: the text is a backticked span, linked only when the whole span is one URL or `#` reference. */
export function LinkedText(props: { text: string; code?: boolean }) {
  const repo = useContext(RefRepo);
  const parts = segments(props.text);
  if (props.code) {
    const only = parts.length === 1 ? parts[0] : undefined;
    if (!only || (only.type === "ref" && only.bare)) return props.text;
  }
  return parts.map((part, i) => {
    const key = `${i}-${part.text}`;
    if (part.type === "url")
      return (
        <Anchor key={key} href={part.text}>
          {part.text}
        </Anchor>
      );
    if (part.type === "ref" && repo)
      return <RefLink key={key} repo={repo} segment={part} />;
    return part.text;
  });
}
