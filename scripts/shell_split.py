"""
Shell command splitter used by flow-bash-guard.py (and other hooks that need to read command
segments). Quote-aware splitting into simple-command segments, transparent-prefix stripping,
and shlex tokenizing. Pure functions; no I/O.

Splitting is quote-aware: separators inside '...' and "..." are literal, while $(...),
`...`, (...) and {...} are recursed into, so a publishing verb inside a group is still seen.
A heredoc (<<) or a word-start # comment switches to a quote-blind split, which is the
conservative pre-change behaviour, because those constructs can desynchronise the quote
tracking.
"""

import re
import shlex
from typing import Optional, List, Sequence, Tuple

# Maximum group nesting ($( ), ` `, ( ), { }) before the guard blocks as unparseable.
MAX_NESTING = 64

# Characters that end a word, so a following # starts a comment (quote-aware fallback trigger).
_WORD_BREAK = " \t\n;&|()`{}<>"

# Prefixes the guard looks through before checking the command word (closed set).
# Each entry is (kind, name). Applied by strip_command_prefix().
TRANSPARENT_PREFIXES = (
    ("assignment", None),     # VAR=value, repeated
    ("bare", "command"),
    ("bare", "exec"),
    ("bare", "nohup"),
    ("bare", "time"),
    ("one-positional", "timeout"),  # timeout <duration> <command>
    ("nice", "nice"),         # nice <command> or nice -n N <command>
    ("zsh-equals", None),     # =name is zsh's expansion of `which name`; applied once
)

_ASSIGN_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*=")


class UnparseableCommand(Exception):
    """The splitter cannot follow the command. check_command() blocks it."""


class _NeedFallback(Exception):
    """Internal: the quote-aware pass met a construct it does not model. Use the quote-blind pass."""


def _flush(current, out):
    """Append the pending segment, stripped, to `out` and clear `current`."""
    if current:
        out.append("".join(current).strip())
        del current[:]


def _scan_single_quoted(ch, state, current):
    """Single-quoted mode: one character. Everything is literal until the closing quote.

    Returns the new state, which is None once the closing quote is consumed.
    """
    current.append(ch)
    return None if ch == "'" else state


def _scan_dollar_group(command, i, depth, out):
    """Scan the $( ) group whose `$` is at `i`. The caller has already flushed.

    Returns the index just past the group. Raises UnparseableCommand if it never closes.
    """
    end, closed = _scan(command, i + 2, depth + 1, "dollar", out)
    if not closed:
        raise UnparseableCommand("unclosed $(")
    return end


def _scan_backtick_group(command, i, depth, out):
    """Scan the ` ` group opened by the backtick at `i`. The caller has already flushed.

    Returns the index just past the group. Raises UnparseableCommand if it never closes.
    """
    end, closed = _scan(command, i + 1, depth + 1, "backtick", out)
    if not closed:
        raise UnparseableCommand("unclosed backtick")
    return end


def _scan_double_quoted(command, i, state, current):
    """Double-quoted mode: one character. Only a backslash before a newline, a double quote,
    a backslash, a dollar or a backtick changes how the next character reads.

    Returns (next index, new state).
    """
    ch = command[i]
    nxt = command[i + 1:i + 2]
    if ch == "\\" and nxt:
        if nxt == "\n":
            return i + 2, state
        if nxt in ('"', "\\", "$", "`"):
            current.append(ch)
            current.append(nxt)
            return i + 2, state
        current.append(ch)
        return i + 1, state
    if ch == '"':
        state = None
    current.append(ch)
    return i + 1, state


def _scan_unquoted_backslash(command, i, current):
    """Unquoted backslash: a line continuation is removed, otherwise the escape is kept.

    Returns the next index.
    """
    nxt = command[i + 1:i + 2]
    if nxt == "\n":
        # Line continuation: removed, so the words on either side join.
        return i + 2
    current.append("\\")
    if nxt:
        current.append(nxt)
        return i + 2
    return i + 1


def _is_fd_dup_amp(current, nxt):
    """True when an unquoted `&` is the middle of an fd duplication (`2>&1`, `<&0`, `>&-`), not a separator.

    Requires an unescaped `>` or `<` just before and a digit or `-` just after (#602). Anything
    else, including `>&file` and an escaped `\\>&`, still splits, which fails closed.
    """
    if not current or current[-1] not in "<>" or not nxt or nxt not in "0123456789-":
        return False
    return not (len(current) >= 2 and current[-2] == "\\")


def _scan_unquoted(command, i, kind, depth, current, out):
    """Unquoted mode: one character outside any quotes.

    Returns (next index, new state, closed). `closed` is True when this character closes the group.
    The new state is a quote character when a quote opens here, otherwise None.
    Raises _NeedFallback on a heredoc or a word-start #.
    """
    ch = command[i]
    nxt = command[i + 1:i + 2]

    if ch == "\\":
        return _scan_unquoted_backslash(command, i, current), None, False

    if ch in ("'", '"'):
        current.append(ch)
        return i + 1, ch, False

    if ch == "<" and nxt == "<":
        raise _NeedFallback()

    if ch == "#" and (i == 0 or command[i - 1] in _WORD_BREAK):
        raise _NeedFallback()

    if (kind in ("dollar", "paren") and ch == ")") or (kind == "brace" and ch == "}"):
        _flush(current, out)
        return i + 1, None, True

    if ch in ("(", "{"):
        _flush(current, out)
        child_kind = "paren" if ch == "(" else "brace"
        end, _closed = _scan(command, i + 1, depth + 1, child_kind, out)
        return end, None, False

    if ch == "&" and _is_fd_dup_amp(current, nxt):
        current.append(ch)
        return i + 1, None, False

    if ch in (";", "&", "|", "\n"):
        _flush(current, out)
        return i + 1, None, False

    current.append(ch)
    return i + 1, None, False


def _scan(command, pos, depth, kind, out):
    """Quote-aware scan of one group, starting at `pos`. Appends finished segments to `out`.

    `kind` is "top", "dollar" ($( ), "paren" ( ), "brace" { } or "backtick" (` `). Returns
    (index just past the group, closed). A group that never closes is inspected to the end,
    except $( and backtick, which the caller turns into an unparseable block.
    Scanning is linear: each character is visited once.

    The dispatch order is fixed: single-quoted state, then $(, then $' and $" (fallback),
    then backtick, then double-quoted state, then unquoted handling.
    """
    if depth > MAX_NESTING:
        raise UnparseableCommand("nesting too deep")

    current = []
    state = None  # None (unquoted), "'" (single-quoted) or '"' (double-quoted)
    i = pos
    n = len(command)

    while i < n:
        ch = command[i]
        nxt = command[i + 1:i + 2]

        if state == "'":
            state = _scan_single_quoted(ch, state, current)
            i += 1
            continue

        if ch == "$" and nxt == "(":
            _flush(current, out)
            i = _scan_dollar_group(command, i, depth, out)
            continue

        if ch == "$" and nxt in ("'", '"'):
            # $'...' and $"...": ANSI-C quoting can have escapes that desync quote tracking.
            # Fail closed: treat as unparseable and fall back to quote-blind split.
            raise _NeedFallback()

        if ch == "`":
            if kind == "backtick" and state is None:
                _flush(current, out)
                return i + 1, True
            _flush(current, out)
            i = _scan_backtick_group(command, i, depth, out)
            continue

        if state == '"':
            i, state = _scan_double_quoted(command, i, state, current)
            continue

        i, state, closed = _scan_unquoted(command, i, kind, depth, current, out)
        if closed:
            return i, True

    if state is not None:
        raise UnparseableCommand("unterminated quote")
    _flush(current, out)
    return n, False


def _drop_ansi_c_dollars(command):
    """Drop a $ that directly precedes a quote, unless the $ itself is escaped (odd backslash run)."""
    out = []
    backslashes = 0
    for i, ch in enumerate(command):
        nxt = command[i + 1:i + 2]
        if ch == "$" and nxt in ("'", '"') and backslashes % 2 == 0:
            backslashes = 0
            continue
        backslashes = backslashes + 1 if ch == "\\" else 0
        out.append(ch)
    return "".join(out)


def _split_quote_blind(command):
    """Quote-blind split, used when the quote-aware pass meets a heredoc or a comment.

    Splits on separators and recurses into $( ), ` `, ( ) and { } with a stack. It does not
    track quotes, so it blocks more and never allows a segment the quote-aware pass would block.
    """
    text = _drop_ansi_c_dollars(command)
    segments = []
    current = []
    stack = []

    def flush():
        if current:
            segments.append("".join(current).strip())
            del current[:]

    def push(kind):
        stack.append(kind)
        if len(stack) > MAX_NESTING:
            raise UnparseableCommand("nesting too deep")

    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        pair = text[i:i + 2]
        if pair == "\\\n":
            i += 2
            continue
        if pair == "$(":
            flush()
            push("dollar")
            i += 2
            continue
        if ch == "`":
            flush()
            if stack and stack[-1] == "backtick":
                stack.pop()
            else:
                push("backtick")
            i += 1
            continue
        if ch in ("(", "{"):
            flush()
            push("paren" if ch == "(" else "brace")
            i += 1
            continue
        if ch == ")" and stack and stack[-1] in ("dollar", "paren"):
            flush()
            stack.pop()
            i += 1
            continue
        if ch == "}" and stack and stack[-1] == "brace":
            flush()
            stack.pop()
            i += 1
            continue
        if ch == "&" and _is_fd_dup_amp(current, text[i + 1:i + 2]):
            current.append(ch)
            i += 1
            continue
        if ch in (";", "&", "|", "\n"):
            flush()
            i += 1
            continue
        current.append(ch)
        i += 1

    flush()
    if "dollar" in stack or "backtick" in stack:
        raise UnparseableCommand("unclosed $( or backtick")
    return [s for s in segments if s]


def split_segments(command):
    """Split command into simple-command segments.

    Quote-aware: separators inside '...' and "..." are literal. The contents of (...),
    {...}, $(...) and `...` are recursed into, so a publishing verb or wrapper inside a group
    is still seen. Falls back to the quote-blind split on a heredoc or a word-start #.

    Raises UnparseableCommand for an unterminated quote, an unclosed $( or backtick, or
    nesting deeper than MAX_NESTING.
    """
    out = []
    try:
        _scan(command, 0, 0, "top", out)
    except _NeedFallback:
        return _split_quote_blind(command)
    return [s for s in out if s]


def tokenize_segment(segment: str) -> Optional[List[str]]:
    """Tokenize a single shell command segment using shlex.

    Fails closed on ValueError (unparseable). Returns None on parse failure.
    """
    try:
        return shlex.split(segment)
    except ValueError:
        # Unparseable (e.g., unbalanced quotes) -> block
        return None


def _strip_one(kind, name, tokens):
    """Return tokens with one occurrence of the prefix removed, or None if it does not apply."""
    head = tokens[0]
    if kind == "assignment":
        return tokens[1:] if _ASSIGN_RE.match(head) else None
    if kind == "bare":
        if head == name:
            # Special handling for 'time' with -p option
            if name == "time" and len(tokens) >= 2 and tokens[1] == "-p":
                return tokens[2:]
            return tokens[1:]
        return None
    if kind == "one-positional":
        if head == name:
            # Special handling for 'timeout' with options
            if name == "timeout":
                # timeout -k DURATION DURATION COMMAND, timeout -s SIGNAL DURATION COMMAND
                i = 1
                while i < len(tokens) and tokens[i].startswith("-"):
                    if tokens[i] in ("-k", "-s"):
                        # These options take an argument, skip both
                        i += 2
                    else:
                        # Unknown option, fail closed
                        i += 1
                    if i >= len(tokens):
                        return None
                # Now we should have the duration and command
                if i < len(tokens) - 1 and not tokens[i].startswith("-"):
                    return tokens[i + 1:]
                return None
            # Standard one-positional: NAME DURATION COMMAND
            if len(tokens) >= 3 and not tokens[1].startswith("-"):
                return tokens[2:]
        return None
    if kind == "nice":
        if head != name:
            return None
        if len(tokens) >= 3 and tokens[1] == "-n":
            return tokens[3:]
        if len(tokens) >= 2 and not tokens[1].startswith("-"):
            return tokens[1:]
        return None
    raise ValueError(f"Unknown prefix kind: {kind}")


def strip_command_prefix(tokens: List[str], prefixes: Optional[Sequence[Tuple[str, Optional[str]]]] = None) -> List[str]:
    """Remove transparent prefixes from the front of a segment's tokens.

    Loops over TRANSPARENT_PREFIXES until none applies. Then applies the zsh =name rule once,
    but only when ("zsh-equals", None) is present in TRANSPARENT_PREFIXES (read at call time).
    Returns a new list. Only the closed set in TRANSPARENT_PREFIXES is stripped; any other
    prefix (for example `exec -a name` or `command -p`) is left in place.
    """
    table = TRANSPARENT_PREFIXES if prefixes is None else prefixes
    tokens = list(tokens)
    changed = True
    while changed and tokens:
        changed = False
        for kind, name in table:
            if kind == "zsh-equals":
                continue
            stripped = _strip_one(kind, name, tokens)
            if stripped is not None:
                tokens = stripped
                changed = True
                break
    if ("zsh-equals", None) in table and tokens and tokens[0].startswith("=") and len(tokens[0]) > 1:
        tokens = [tokens[0][1:]] + tokens[1:]
    return tokens
