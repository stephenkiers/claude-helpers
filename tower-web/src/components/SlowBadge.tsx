// A small red mark for "a repo's reads are slow". No live region: polling must not re-announce it.
export function SlowBadge() {
  return (
    <>
      <span
        aria-hidden="true"
        className="inline-flex h-4 w-4 shrink-0 items-center justify-center rounded-full bg-red-600 text-[10px] font-bold leading-none text-white"
      >
        !
      </span>
      <span className="sr-only">, slow reads</span>
    </>
  );
}
