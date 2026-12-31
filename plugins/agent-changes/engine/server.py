"""Local review actions for the native ChatGPT panel."""
from __future__ import annotations

from difflib import SequenceMatcher
from pathlib import Path
import sqlite3
import threading
import time

from changes import Conflict, lines, revision
from inspection import comparison, display_files, review_paths, syntax
from review import catalog, parser, run, summary
from tracker import transaction, sync
from desktop import source
from repository import discover
from commit_agent import CommitAgent, MODEL, EFFORT, instruction, packet


def linked_repo(key, root):
    repo = discover(root)
    if repo.output.name != key or repo.root != Path(root):
        raise Conflict("Linked checkout changed. Check its branch.")
    return repo


def groups(pair, context=None, path=None):
    """Older open tabs expect a bare list. New tabs need the trailing gap too."""
    if context is not None and (type(context) is not int or not 0 <= context <= 100):
        raise Conflict("Choose 0 to 100 lines of context.")
    a, b = (lines(pair[side]) for side in ("before", "after"))
    matcher = SequenceMatcher(None, a, b)
    hunks = [[[tag, i + 1, a[i:j], k + 1, b[k:l]] for tag, i, j, k, l in group]
             for group in matcher.get_grouped_opcodes(4 if context is None else context)]
    if context is None:
        return hunks
    result = dict(groups=hunks, total=len(b))
    if path and hunks:
        def visible(side):
            return {op[side]+i for group in hunks for op in group for i in range(len(op[side+1]))}
        result["colors"] = dict(old=syntax(pair.get("source", path), pair["before"], visible(1)),
                                new=syntax(path, pair["after"], visible(3)))
    return result


class Workspace:
    def __init__(self, repo, home):
        self.repo, self.home = repo, home
        self.lock = threading.Lock()
        self.cache = None
        self.next = 0
        self.children = {}
        self.agent = CommitAgent(repo, home)

    def action(self, request):
        with self.lock:
            op = request["op"]
            if request.get("project"):
                if request["project"] not in self.children and not getattr(self, "child", False):
                    with transaction(self.repo) as state:
                        root = state.get("linked", {})[request["project"]]
                    linked = linked_repo(request["project"], root)
                    child = Workspace(linked, source(linked))
                    child.child = True
                    self.children[request["project"]] = child
                return self.children[request["project"]].action(dict(request, project=""))
            if op == "prompt" and self.cache:
                task = self.state["tasks"][request["id"]]
                digest = revision(task)
                if request["revision"] != digest:
                    raise Conflict("Refresh the review to inspect the latest prompt.")
                current = next(c for c in self.cache["chats"] if c["id"] == request["id"])
                suffix = "[The exact Git patch is appended after staging.]"
                if current["staged"]:
                    suffix, _ = packet((self.repo.output / (digest + ".patch")).read_bytes())
                return dict(model=MODEL, effort=EFFORT, prompt=instruction(current["shared"]) + suffix)
            if op in ("preview", "cancel-preview", "confirm", "job"):
                result = self.agent.request(request)
                if op == "job" and result["status"] != "running":
                    self.next = 0
                return result
            if op == "list" and self.cache and self.next > time.monotonic():
                return self.cache
            repo = self.repo
            if op in ("list", "refresh", "mark", "mark-file", "unmark-file"):
                if repo.git("symbolic-ref", "-q", "HEAD").decode().strip() != repo.branch:
                    raise Conflict("Your branch changed. Reopen Agent Changes on the new branch.")
                if op in ("mark-file", "unmark-file"):
                    return self.mark_file(request)
                if op == "mark":
                    return self.mark(request)
                with transaction(repo) as state:
                    sync(repo, state, self.home)
                    data = catalog(repo, state)
                    data.update(fileReviews=True, repo=repo.root.name, root=str(repo.root), branch=repo.branch.removeprefix("refs/heads/"),
                                mode="Local receipts" if self.home else "Hooks")
                data["projects"] = {}
                if not getattr(self, "child", False):
                    for key, root in state.get("linked", {}).items():
                        try:
                            if key not in self.children:
                                linked = linked_repo(key, root)
                                self.children[key] = Workspace(linked, source(linked))
                                self.children[key].child = True
                            data["projects"][key] = self.children[key].action({"op": "list" if op == "list" else "refresh"})
                        except (OSError, ValueError, sqlite3.Error) as error:
                            data["projects"][key] = {"error": str(error)}
                self.state = state
                self.cache = data
                self.next = time.monotonic() + 4
                return data
            if op not in ("file", "context", "compare") or not self.cache:
                raise Conflict("Unknown request")
            task = self.state["tasks"][request["id"]]
            if request["revision"] != revision(task):
                raise Conflict("This review changed. Refresh it.")
            if op == "compare":
                return comparison(self.state, request["id"], request["path"])
            files = display_files(task, request["scope"])
            if op == "context":
                # Keep context in the same revision and scope as the diff, even
                # when another chat has since changed this file on disk.
                text = lines(files[request["path"]]["after"])
                start, count = request["start"], request["count"]
                if (type(start) is not int or type(count) is not int or
                        start < 1 or count < 1 or start - 1 + count > len(text)):
                    raise Conflict("Invalid line range. Refresh the review.")
                chunk = text[start - 1:start - 1 + count]
                if request.get("panelVersion"):
                    path = request["path"]
                    return dict(lines=chunk, colors=syntax(path, files[path]["after"], range(start, start+count)))
                return chunk
            if "path" not in request:
                return list(files)
            return groups(files[request["path"]], request.get("context"), request["path"])

    def mark_file(self, request):
        """Save a per-path comparison point without creating an approval or Git change."""
        chat, digest, path = request["id"], request["revision"], request["path"]
        snapshot = self.state["tasks"][chat] if self.cache else None
        if not snapshot or digest != revision(snapshot):
            raise Conflict("Refresh before marking this file.")
        paths = review_paths(snapshot, path)
        source_key = "after" if request["op"] == "mark-file" else "base"
        with transaction(self.repo) as state:
            sync(self.repo, state, self.home)
            live = state["tasks"].get(chat)
            if (not live or revision(live) != digest or paths != review_paths(live, path)
                    or any(p in live["errors"] for p in paths)):
                raise Conflict("The file changed or needs reconciliation. Refresh before reviewing it.")
            for p in paths:
                rec = live["files"][p]
                rec["reviewed"] = rec[source_key]
        for p in paths:
            rec = snapshot["files"][p]
            rec["reviewed"] = rec[source_key]
        remaining = summary(snapshot, "reviewed")
        current = next(c for c in self.cache["chats"] if c["id"] == chat)
        current["scopes"]["reviewed"] = remaining
        self.next = 0
        return dict(reviewed=remaining)

    def mark(self, request):
        """Validate the live revision, but update only this checkpoint in the open snapshot."""
        chat, digest = request["id"], request["revision"]
        current = next((c for c in self.cache["chats"] if c["id"] == chat), None) if self.cache else None
        if not current or current["revision"] != digest:
            raise Conflict("The review changed. Refresh before marking it.")
        with transaction(self.repo) as state:
            sync(self.repo, state, self.home)
            run(self.repo, state, parser().parse_args(["--chat", chat, "mark", digest]))
            checkpoint = state["tasks"][chat]["history"][digest]
        task = self.state["tasks"][chat]
        task.setdefault("history", {})[digest] = checkpoint
        for rec in task["files"].values():
            rec["reviewed"] = rec["after"]
        current["scopes"]["reviewed"] = []
        current["history"] = [{"id": key, "time": entry["time"]} for key, entry in task["history"].items()]
        self.next = 0
        return self.cache
