import type { UseQueryResult } from "@tanstack/react-query";
import { queryErrorId } from "../dismissStore";
import { fileError, viewsFileError } from "../embeddedErrors";
import { qk } from "../queries";
import type { Snapshot } from "../types";
import { ErrorNotice } from "./ErrorNotice";
import { NEWER_TEXT, type SavedFilters, ViewsFileNotice } from "./FilterMenu";

/** What every page says above its content: data, a file or saved filters that could not be read. */
export function PageNotices({
  snap,
  saved,
  isUnknown,
}: {
  snap: UseQueryResult<Snapshot>;
  saved: SavedFilters | null;
  /** The address names a filter that does not exist. */
  isUnknown: boolean;
}) {
  const unusable = saved && viewsFileError(saved);
  return (
    <>
      {snap.isError && (
        <ErrorNotice
          message={snap.error.message}
          doing="Loading Tower's data"
          place={{ kind: "tower" }}
          dismiss={{ kind: "hide", id: queryErrorId(qk.snapshot) }}
          fallback={
            snap.data ? null : (
              <p className="text-slate-500">
                Tower's data could not be loaded.
              </p>
            )
          }
        />
      )}
      {(snap.data?.file_errors ?? []).map((file) => {
        const { id, message } = fileError(file.path, file.message);
        return (
          <ErrorNotice
            key={id}
            message={message}
            doing="Looking at Tower"
            place={{ kind: "home", file: file.path }}
            dismiss={{ kind: "hide", id }}
          />
        );
      })}
      {saved?.state === "failed" && (
        <ErrorNotice
          blocked="Saving filters is off until they load."
          message={`Saved filters could not be loaded: ${saved.error}`}
          doing="Loading the saved filters"
          place={{ kind: "home", file: "views.json" }}
          dismiss={{ kind: "hide", id: queryErrorId(qk.views) }}
          fallback={
            <p className="text-sm text-slate-500">
              Saved filters could not be loaded.
            </p>
          }
        />
      )}
      {unusable && <ViewsFileNotice error={unusable} />}
      {saved?.state === "newer" && (
        <p role="status" className="text-sm text-slate-600">
          {NEWER_TEXT}
        </p>
      )}
      {isUnknown && (saved?.state === "ok" || saved?.state === "missing") && (
        <p role="status" className="text-sm text-slate-600">
          That filter no longer exists. Showing Default.
        </p>
      )}
    </>
  );
}
