"""One-time import of verified, already staged paths. Never modify Git here."""
from __future__ import annotations

import time

from changes import Conflict, new_task, revision, view


def recover(repo, state, chat, title, turn, blobs, bullets):
    """The caller must verify provenance first. A filename alone is not evidence."""
    if not chat or not blobs or not turn:
        raise Conflict("Missing verified ownership or staging record")
    if any(repo.relative(p) != p for p in blobs) or repo.ignored(blobs):
        raise Conflict("Protected path")
    for owner, peer in state["tasks"].items():
        if owner != chat and set(blobs).intersection(view(peer).keys() | peer["errors"].keys()):
            raise Conflict("Another chat already owns this path")
    task = state["tasks"].setdefault(chat, new_task(title))
    if task["errors"] or set(view(task)) - blobs.keys():
        raise Conflict("Only recover an entire isolated proposal")
    state["streams"].setdefault(chat, dict(offset=0, turn=turn, title=title))
    head = state["head"]
    repo.check_branch(head)
    base, after = repo.contents(head, blobs), repo.contents("", blobs)
    for name, oid in blobs.items():
        if (repo.git("rev-parse", ":" + name).decode().strip() != oid
                or after[name] != repo.disk(name) or after[name] == base[name]):
            raise Conflict("Different file or staging state for " + name)
        prev = task["files"].get(name, {})
        task["files"][name] = dict(base=base[name], after=after[name],
                                    reviewed=prev.get("reviewed", base[name]),
                                    last=prev.get("after", base[name]))
    patch = repo.git("diff", "--cached", "--no-ext-diff", "--no-textconv", "--binary", head, "--", *blobs)
    digest = revision(task)
    (repo.output / (digest + ".patch")).write_bytes(patch)
    task.update(staged=after, turn=turn, offers={digest: turn}, updated=time.time(),
                summary=dict(revision=digest, items=bullets), recovered=list(blobs))
    return digest
