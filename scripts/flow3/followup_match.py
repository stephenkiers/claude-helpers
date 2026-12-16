"""
Follow-up issue markers and the exact match (#981, #780). Pure: no I/O, no provider.

A follow-up issue that flow3 files carries a marker at the end of its body: one visible line naming the flow
and PR that raised it, the severity and the files, then one machine line, an HTML comment holding compact JSON
(`<!-- flow3-followup {...} -->`). The JSON holds the finding key, a short hash of the finding's file and
normalised title, so the same finding raised again can be recognised however its text was reworded around it.

An exact match is a candidate issue (open, or already filed by this flow) whose marker has the finding's key;
failing that, an unmarked candidate whose normalised title equals the finding's. A finding whose title
normalises to nothing has no key and never matches.

A likely match (#1118) is looser and is tried only when no exact match exists: an open issue (any issue, not
only one flow3 filed) whose title shares most of its words with the finding's title. `likely_match` scores the
overlap of the two titles' word sets (Jaccard, stop words and words under 3 characters left out), adds
BASENAME_BONUS when the finding file's basename appears as a word of the issue title, and takes the best score at
or above LIKELY_THRESHOLD. No model is called.

The review step's filing (scripts/flow3/steps/review_route.py) calls it.
"""
import hashlib
import json
import posixpath
import re
from dataclasses import dataclass
from typing import Any, FrozenSet, Iterable, List, Optional, Protocol, Tuple

__all__ = [
    "BASENAME_BONUS",
    "BORDERLINE_FLOOR",
    "BORDERLINE_LIMIT",
    "Candidate",
    "LIKELY_THRESHOLD",
    "Marker",
    "exact_match",
    "borderline",
    "likely_match",
    "likely_score",
    "finding_key",
    "normal_file",
    "normal_title",
    "parse_marker",
    "render_marker",
    "same_file_candidates",
]

_MARKER_TAG = "flow3-followup"
# Non-greedy up to the first ` -->`: render_marker escapes `--` and `>` inside the JSON, so a marker it wrote
# cannot hold that sequence.
_MARKER_RE = re.compile(r"<!-- " + _MARKER_TAG + r" (.*?) -->")
# Unicode-aware: \w is letters, digits and underscore, so underscore is added back as a separator.
_NON_ALNUM_RE = re.compile(r"[\W_]+")


def normal_title(title: str) -> str:
    """Lower-case, every run of non-letter, non-digit characters becomes one space, stripped."""
    return _NON_ALNUM_RE.sub(" ", str(title).lower()).strip()


def normal_file(path: str) -> str:
    """The path with surrounding spaces and any leading `./` removed."""
    p = str(path).strip()
    while p.startswith("./"):
        p = p[2:].strip()
    return p


def finding_key(file: str, title: str) -> str:
    """The first 12 hex characters of SHA-1 over the normalised file and title; `""` when the title is empty."""
    t = normal_title(title)
    if not t:
        return ""
    return hashlib.sha1((normal_file(file) + "\n" + t).encode("utf-8")).hexdigest()[:12]


@dataclass(frozen=True)
class Marker:
    key: str
    flow: str
    pr: Optional[int]
    severity: str
    files: Tuple[str, ...]


def _one_line(text: str) -> str:
    return " ".join(str(text).splitlines())


def render_marker(m: Marker) -> str:
    """The two marker lines: a visible sentence, then the machine comment."""
    visible = "Raised by flow %s" % _one_line(m.flow)
    if m.pr is not None:
        visible += " for PR #%d" % m.pr
    files = ", ".join(_one_line(f) for f in m.files) if m.files else "none named"
    visible += "; severity %s; files: %s." % (_one_line(m.severity), files)
    payload = json.dumps(
        {"files": list(m.files), "flow": m.flow, "key": m.key, "pr": m.pr, "severity": m.severity},
        sort_keys=True, separators=(",", ":"))
    # `--` and `>` would let the text close the comment early; the escapes decode to the same characters.
    payload = payload.replace("--", "\\u002d\\u002d").replace(">", "\\u003e")
    return "%s\n<!-- %s %s -->" % (visible, _MARKER_TAG, payload)


def _marker_from(data: Any) -> Optional[Marker]:
    if not isinstance(data, dict) or not isinstance(data.get("key"), str):
        return None
    pr = data.get("pr")
    if not isinstance(pr, int) or isinstance(pr, bool):
        pr = None
    flow = data.get("flow")
    severity = data.get("severity")
    files = data.get("files")
    return Marker(
        key=data["key"],
        flow=flow if isinstance(flow, str) else "",
        pr=pr,
        severity=severity if isinstance(severity, str) else "",
        files=tuple(f for f in files if isinstance(f, str)) if isinstance(files, list) else (),
    )


def parse_marker(body: str) -> Optional[Marker]:
    """The last marker in an issue body, or None when there is none or it is broken. Never raises."""
    try:
        found = _MARKER_RE.findall(str(body or ""))
        if not found:
            return None
        return _marker_from(json.loads(found[-1]))
    except Exception:
        return None


@dataclass(frozen=True)
class Candidate:
    """An open issue, or an issue this flow already filed."""
    number: int
    title: str
    body: str


def exact_match(file: str, title: str, candidates: Iterable[Candidate]) -> Optional[int]:
    """The lowest-numbered candidate whose marker has the finding's key; else the lowest-numbered unmarked
    candidate with the same normalised title; else None."""
    key = finding_key(file, title)
    if not key:
        return None
    want_title = normal_title(title)
    by_key: List[int] = []
    by_title: List[int] = []
    for c in candidates:
        m = parse_marker(c.body)
        if m is not None:
            if m.key == key:
                by_key.append(c.number)
        elif normal_title(c.title) == want_title:
            by_title.append(c.number)
    if by_key:
        return min(by_key)
    if by_title:
        return min(by_title)
    return None


def same_file_candidates(files: Iterable[str], candidates: Iterable[Candidate]) -> List[Candidate]:
    """The candidates whose marker names at least one of `files` (compared after normal_file), by number."""
    wanted = {normal_file(f) for f in files} - {""}
    if not wanted:
        return []
    out = []
    for c in candidates:
        m = parse_marker(c.body)
        if m is not None and any(normal_file(f) in wanted for f in m.files):
            out.append(c)
    return sorted(out, key=lambda c: c.number)


# A likely match scores at least this (Jaccard of title words, plus the basename bonus).
LIKELY_THRESHOLD = 0.6
# Added when the finding file's basename (without extension, 3+ characters) is a word of the issue title.
BASENAME_BONUS = 0.15
# A title scoring from this up to LIKELY_THRESHOLD is borderline: too thin to call a match, close enough to ask a
# model (#1210). At most BORDERLINE_LIMIT of them, best first, are shown to it.
BORDERLINE_FLOOR = 0.3
BORDERLINE_LIMIT = 5
_STOP_WORDS: FrozenSet[str] = frozenset(
    "a an the of in on to for is are be it this that and or not with by from at as".split())


class Titled(Protocol):
    """Anything with an issue number and a title (provider.OpenItem, Candidate)."""
    @property
    def number(self) -> int: ...

    @property
    def title(self) -> str: ...


def _words(title: str) -> FrozenSet[str]:
    return frozenset(w for w in normal_title(title).split() if len(w) >= 3 and w not in _STOP_WORDS)


def _score(file: str, want: FrozenSet[str], item_title: str) -> float:
    have = _words(item_title)
    if not want or not have:
        return 0.0
    score = len(want & have) / len(want | have)
    stem = posixpath.splitext(posixpath.basename(normal_file(file)))[0]
    stem_words = set(normal_title(stem).split()) if len(stem) >= 3 else set()
    if stem_words and stem_words <= set(normal_title(item_title).split()):
        score += BASENAME_BONUS
    return score


def likely_match(file: str, title: str, items: Iterable[Titled]) -> Optional[int]:
    """
    The number of the open issue whose title most likely names the same finding, or None. Score: shared title
    words over all title words of the two (stop words and words under 3 characters left out), plus
    BASENAME_BONUS when the finding file's basename without extension (3+ characters) is a word of the issue
    title. The best score at or above LIKELY_THRESHOLD wins, the lowest number on a tie. A title with no words
    left never matches.
    """
    want = _words(title)
    if not want:
        return None
    best: Optional[Tuple[float, int]] = None
    for it in items:
        score = _score(file, want, it.title)
        if score + 1e-9 < LIKELY_THRESHOLD:
            continue
        if best is None or score > best[0] + 1e-9 or (abs(score - best[0]) <= 1e-9 and it.number < best[1]):
            best = (score, int(it.number))
    return None if best is None else best[1]


def likely_score(file: str, title: str, item: Titled) -> float:
    """The score likely_match gives `item` (for the record), rounded to 2 places."""
    return round(_score(file, _words(title), item.title), 2)


def borderline(file: str, title: str, items: Iterable[Titled]) -> List[Tuple[int, float]]:
    """
    (number, score) of the issues whose title scores from BORDERLINE_FLOOR up to, not including, LIKELY_THRESHOLD,
    best first (lowest number on a tie), at most BORDERLINE_LIMIT. Empty when the finding's title has no words left.
    """
    want = _words(title)
    if not want:
        return []
    scored = [(int(it.number), round(_score(file, want, it.title), 2)) for it in items]
    rows = [(n, sc) for n, sc in scored if BORDERLINE_FLOOR <= sc + 1e-9 and sc + 1e-9 < LIKELY_THRESHOLD]
    rows.sort(key=lambda r: (-r[1], r[0]))
    return rows[:BORDERLINE_LIMIT]
