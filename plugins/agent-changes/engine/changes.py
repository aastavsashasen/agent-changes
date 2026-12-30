"""Project a chat's recorded edits onto its own copy of the committed text."""
from __future__ import annotations

from difflib import SequenceMatcher, unified_diff
from hashlib import sha256
import json
import re


class Conflict(ValueError):
    """The proposed edit cannot be attributed or applied unambiguously."""


def fingerprint(data):
    return sha256(json.dumps(data, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def lines(text):
    return (text or "").splitlines(keepends=True)


def operations(original, updated):
    matcher = SequenceMatcher(None, original, updated, autojunk=False)
    result = []
    for tag, a, b, c, d in matcher.get_opcodes():
        if tag == "equal":
            continue
        # Repeated blank lines can anchor a shared insertion on either side.
        # Rotate pure insertions to the earliest equivalent boundary.
        if tag == "insert":
            floor = result[-1][1] if result else 0
            while a > floor and c and original[a - 1] == updated[d - 1]:
                a, b, c, d = a - 1, b - 1, c - 1, d - 1
        result.append((a, b, updated[c:d]))
    return result


def overlaps(first, second):
    """Two edits use the same original lines or insertion boundary."""
    start, end, _ = first
    a, b, _ = second
    return max(a, start) < min(b, end) or a == start or start < a < end or a < start < b


def merge(base, left, right, *, independent=False):
    """Three-way line merge. Preserve disjoint edits, refuse competing replacements."""
    if left == right and independent and left != base:
        raise Conflict("Both chats claim the same change")
    if left == right or right == base:
        return left
    if left == base:
        return right
    if None in (base, left, right):
        raise Conflict("Addition or deletion conflicts with another edit")
    old = lines(base)
    changes = operations(old, lines(left))
    for a, b, replacement in operations(old, lines(right)):
        if (a, b, replacement) in changes:
            if independent:
                raise Conflict(f"Both chats claim an edit at line {a + 1}")
            continue
        for prior in changes:
            if overlaps(prior, (a, b, replacement)):
                raise Conflict(f"Overlapping edits near original line {max(a, prior[0]) + 1}")
        changes.append((a, b, replacement))
    for start, end, replacement in sorted(changes, reverse=True):
        old[start:end] = replacement
    return "".join(old)


HEADER = re.compile(r"^@@ -(\d+)(?:,(\d+))? \+(\d+)(?:,(\d+))? @@")


def apply_diff(text, diff):
    """Codex FileChange records use headerless unified diffs, sometimes with CRLF."""
    if text is None:
        raise Conflict("Missing base file, possibly added by another chat")
    if not diff:
        return text
    content = lines(text)
    patch = lines(diff.replace("\r\n", "\n"))
    offset = 0
    cursor = 0
    previous = 0
    while cursor < len(patch):
        header = HEADER.match(patch[cursor])
        if not header:
            raise Conflict("Unrecognized unified diff")
        first, removed, _, added = (int(value or 1) for value in header.groups())
        cursor += 1
        old, new = [], []
        while cursor < len(patch) and not patch[cursor].startswith("@@"):
            row = patch[cursor]
            cursor += 1
            if not row or row[0] not in " +-":
                raise Conflict("Unsupported patch line")
            value = row[1:]
            if cursor < len(patch) and patch[cursor].startswith("\\ No newline"):
                value = value.removesuffix("\n")
                cursor += 1
            if row[0] != "+":
                old.append(value)
            if row[0] != "-":
                new.append(value)
        if len(old) != removed or len(new) != added:
            raise Conflict("Incomplete patch")
        start = first - int(removed > 0) + offset
        if not (previous <= start <= len(content)) or content[start:start + removed] != old:
            candidates = [i for i in range(previous, len(content) - removed + 1)
                          if old and content[i] == old[0] and content[i:i + removed] == old]
            if len(candidates) != 1:
                raise Conflict(f"Changed or ambiguous context at line {first}")
            start = candidates[0]
        content[start:start + removed] = new
        offset += added - removed
        previous = start + added
    return "".join(content)


def edits_for(before, after):
    if before is None:
        return {"type": "add", "content": after}
    if after is None:
        return {"type": "delete", "content": before}
    patch = list(unified_diff(lines(before), lines(after), n=1))[2:]
    return {"type": "update", "unified_diff": "".join(
        line if line.endswith("\n") else line + "\n\\ No newline at end of file\n" for line in patch)}


def change_text(text, change):
    kind = change["type"]
    if kind == "update":
        return apply_diff(text, change.get("unified_diff", ""))
    recorded = change["content"].replace("\r\n", "\n")
    if kind == "add" and text is None:
        return recorded
    if kind == "delete" and recorded == text:
        return None
    raise Conflict(f"Cannot {kind} a file with a different base")


def new_task(title):
    return dict(title=title, files={}, errors={}, moves={}, turn=None, staged={}, offers={})


def revision(task):
    return fingerprint({path: (rec["base"], rec["after"]) for path, rec in task["files"].items()
                        if rec["base"] != rec["after"]})


def record(task, turn, path, change, base, destination=None):
    if turn != task["turn"]:
        task["turn"] = turn
        for rec in task["files"].values():
            rec["last"] = rec["after"]
    if path in task["errors"]:
        raise Conflict("An earlier edit to this file needs reconciliation")
    files = task["files"]
    rec = files.setdefault(path, dict(base=base, after=base, last=base, reviewed=base))
    after = change_text(rec["after"], change)
    if destination:
        if destination in files or after is None:
            raise Conflict("Move destination already edited or source deleted")
        files[destination] = dict(base=None, after=after, last=None, reviewed=None)
        task["moves"][path] = destination
        after = None
    rec["after"] = after


def view(task, scope="base"):
    return {path: {"before": rec[scope], "after": rec["after"]}
            for path, rec in task["files"].items()
            if rec["base"] != rec["after"] and rec[scope] != rec["after"]}
