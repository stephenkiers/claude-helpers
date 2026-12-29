import { createContext, useContext } from "react";
import type { KnownPaths } from "./types";

/** The folders of the latest snapshot; undefined before one arrives, and with no provider. */
export const KnownPathsContext = createContext<KnownPaths | undefined>(
  undefined,
);

export function useKnownPaths(): KnownPaths | undefined {
  return useContext(KnownPathsContext);
}
