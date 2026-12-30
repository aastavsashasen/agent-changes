"""Read-only review projections. Git proposals always keep both paths of a move."""
from __future__ import annotations

from collections import defaultdict
from difflib import SequenceMatcher
from pathlib import PurePosixPath

from changes import Conflict, lines, merge, operations, overlaps, view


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
