"""Read-only review projections. Git proposals always keep both paths of a move."""
from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
from difflib import SequenceMatcher
from itertools import accumulate
from pathlib import PurePosixPath
import re

from changes import Conflict, lines, merge, operations, overlaps, view


LANGUAGES = {
    "py": "python", "pyi": "python", "pyw": "python", "yaml": "yaml", "yml": "yaml",
    "json": "json", "jsonl": "json", "toml": "toml", "ini": "ini", "cfg": "ini",
    "js": "javascript", "jsx": "javascript", "cjs": "javascript", "mjs": "javascript",
    "ts": "typescript", "tsx": "typescript", "html": "html", "htm": "html",
    "css": "css", "scss": "scss", "xml": "xml", "svg": "xml", "md": "markdown",
    "sh": "bash", "bash": "bash", "ps1": "powershell", "psm1": "powershell",
    "sql": "sql", "rs": "rust", "java": "java", "go": "go", "rb": "ruby",
    "c": "c", "h": "c", "cpp": "cpp", "hpp": "cpp", "cs": "csharp", "php": "php",
}


def syntax(path, text, visible=None):
    """Return code-point ranges only. Never replace the reviewed text with lexer output."""
    name = PurePosixPath(path)
    language = "docker" if name.name.lower() == "dockerfile" else LANGUAGES.get(name.suffix[1:].lower())
    if not language or not text or len(text) > 300_000:
        return {}
    parts = lines(text)
    if any(len(line) > 8192 for line in parts):
        return {}
    try:
        # Lazy imports keep the optional display dependency out of hooks and staging.
        from pygments.lexers import get_lexer_by_name
        from pygments.token import Token as T
        styles = (
            (T.Keyword.Type, "type"), (T.Keyword, "keyword"), (T.Operator.Word, "keyword"),
            (T.Name.Class, "type"), (T.Name.Function, "function"), (T.Name.Decorator, "decorator"),
            (T.Name.Builtin, "builtin"), (T.Name.Namespace, "type"), (T.Name.Tag, "key"),
            (T.Name.Attribute, "key"), (T.Name.Constant, "number"), (T.Name.Variable, "builtin"),
            (T.Literal.String, "string"), (T.Literal.Number, "number"), (T.Comment, "comment"),
            (T.Generic.Heading, "type"), (T.Generic.Subheading, "type"),
        )
        starts = list(accumulate(map(len, parts), initial=0))
        spans = defaultdict(list)
        kinds = {}
        # Lex the whole revision so a visible line inside a multiline string
        # still has the right color when its opening quote is in a folded gap.
        for offset, token, value in get_lexer_by_name(language).get_tokens_unprocessed(text):
            if not value or not value.strip():
                continue
            if token not in kinds:
                kinds[token] = next((css for group, css in styles if token in group), None)
            kind = kinds[token]
            end = offset + len(value)
            if token is T.Name and text[end:end+1] == "(":
                kind = "function"
            elif token in T.Literal.Scalar.Plain:
                if value.lower() in ("true", "false", "null", "yes", "no", "on", "off", "~"):
                    kind = "keyword"
                elif re.fullmatch(r"[-+]?\d+(?:\.\d+)?(?:[eE][-+]?\d+)?", value):
                    kind = "number"
                else:
                    kind = "string"
            if not kind:
                continue
            i = bisect_right(starts, offset) - 1
            while i < len(parts) and starts[i] < end:
                if visible is None or i+1 in visible:
                    a = max(0, offset-starts[i])
                    b = min(end-starts[i], len(parts[i].rstrip("\r\n")))
                    if a < b:
                        row = spans[i+1]
                        if row and row[-1][1:] == [a, kind]:
                            row[-1][1] = b
                        else:
                            row.append([a, b, kind])
                i += 1
        return dict(spans)
    except Exception:
        # A missing or incompatible lexer must never block review.
        return {}


def moved_paths(task):
    """Pair explicit moves first. Infer only unique matches for display."""
    base = view(task)
    deleted = {p: f["before"] for p, f in base.items() if f["after"] is None}
    added = {p: f["after"] for p, f in base.items() if f["before"] is None}
    result = {}
    for src in list(deleted):
        dest, seen = src, set()
        while dest in task["moves"] and dest not in seen:
            seen.add(dest)
            dest = task["moves"][dest]
        if dest in added:
            result[dest] = src
            del deleted[src], added[dest]

    def unique(items, key):
        buckets = defaultdict(list)
        for path, text in items.items():
            buckets[key(path, text)].append(path)
        return {k: paths[0] for k, paths in buckets.items() if k and len(paths) == 1}

    for exact in (True, False):
        key = (lambda p, text: text) if exact else (lambda p, text: PurePosixPath(p).name)
        old, new = unique(deleted, key), unique(added, key)
        for match in old.keys() & new.keys():
            src, dest = old[match], new[match]
            if not exact:
                a, b = lines(deleted[src]), lines(added[dest])
                if min(len(a), len(b)) < 5 or SequenceMatcher(None, a, b).ratio() < .8:
                    continue
            result[dest] = src
            del deleted[src], added[dest]
    return result


def display_files(task, scope, moves=None):
    if scope not in ("base", "reviewed", "last"):
        return task["history"][scope]["files"]
    files = view(task, scope)
    for dest, src in (moved_paths(task) if moves is None else moves).items():
        if src in files and dest in files and files[dest]["before"] is None:
            files[dest]["before"] = files.pop(src)["before"]
            files[dest]["source"] = src
    return files


def review_paths(task, path):
    moves = moved_paths(task)
    if path not in display_files(task, "base", moves):
        raise Conflict("This file changed. Refresh the review.")
    return [path, moves[path]] if path in moves else [path]


def pending_paths(repo, head):
    names = repo.git("diff", head, "--name-only", "--no-renames", "-z")
    names += repo.git("diff", "--cached", head, "--name-only", "--no-renames", "-z")
    names += repo.git("ls-files", "--others", "--exclude-standard", "-z")
    return set(names.decode().split("\0")) - {""}


def has_pending(task, pending):
    return bool(task and pending.intersection(set(view(task)) | set(task["staged"]) | set(task["errors"])))


def comparison(state, chat, path):
    """Use the commit guard's original-line coordinates and overlap rules."""
    task = state["tasks"][chat]
    own = view(task)[path]
    base = own["before"]
    original = lines(base)
    mine = operations(original, lines(own["after"]))

    def describe(edits, other, whole=False):
        blocks = []
        for edit in edits:
            i, j, text = edit
            blocks.append(dict(start=i+1, end=j, before=original[i:j], after=text,
                               beforeColors=syntax(path, "".join(original[i:j])),
                               afterColors=syntax(path, "".join(text)),
                               overlap=whole or any(overlaps(edit, candidate) for candidate in other)))
        return blocks

    result = []
    for owner, peer in state["tasks"].items():
        change = view(peer).get(path)
        if owner == chat or change is None:
            continue
        info = dict(title=peer["title"], id=owner)
        result.append(info)
        if base != change["before"]:
            info["problem"] = "Different original versions. Refresh before comparing."
            continue
        theirs = operations(original, lines(change["after"]))
        whole = None in (base, own["after"], change["after"])
        info.update(mine=describe(mine, theirs, whole), theirs=describe(theirs, mine, whole))
        if path in task["moves"] or path in peer["moves"]:
            info["problem"] = "A move changes this path. Review the destination before combining edits."
            continue
        try:
            merged = merge(base, own["after"], change["after"], independent=True)
        except Conflict as error:
            info["problem"] = str(error)
        else:
            info["combined"] = describe(operations(original, lines(merged)), [])
    return result
