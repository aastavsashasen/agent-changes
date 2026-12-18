"""Local review actions for the native ChatGPT panel."""
from __future__ import annotations

from difflib import SequenceMatcher
import os
from pathlib import Path
import re
import sqlite3
import threading
import time
from urllib.parse import quote

from changes import Conflict, lines, revision, view
from review import catalog, parser, run
from tracker import transaction, sync
from desktop import source
from repository import discover
from commit_agent import CommitAgent, MODEL, EFFORT, instruction, packet


def linked_repo(key, root):
    repo = discover(root)
    if repo.output.name != key or repo.root != Path(root):
        raise Conflict("Linked checkout changed. Check its branch.")
    return repo


def groups(pair):
    a, b = (lines(pair[side]) for side in ("before", "after"))
    matcher = SequenceMatcher(None, a, b)
    return [[[tag, i + 1, a[i:j], k + 1, b[k:l]] for tag, i, j, k, l in group]
            for group in matcher.get_grouped_opcodes(4)]


def open_native_review(repo, thread, path):
    """Windows desktop drops the path unless a supported diff filter is present."""
    if not isinstance(thread, str) or not re.fullmatch(
            r"[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}", thread, re.I):
        raise Conflict("Open Agent Changes from the current ChatGPT conversation first.")
    if (not isinstance(path, str) or repo.relative(path) != path or
            any(ord(c) < 32 for c in path)):
        raise Conflict("Invalid review path.")
    # Never execute a client-supplied URI or shell command. Only this exact
    # desktop route can be dispatched, with a repository-relative Git path.
    link = f"codex://threads/{thread}?view=review&diffFilter=branch&path=" + quote(path, safe="")
    if not hasattr(os, "startfile"):
        raise Conflict("Native Changes requires the ChatGPT Windows app.")
    os.startfile(link)
    return {"requested": True}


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
            if op in ("preview", "confirm", "job"):
                result = self.agent.request(request)
                if op == "job" and result["status"] != "running":
                    self.next = 0
                return result
            if op == "list" and self.cache and self.next > time.monotonic():
                return self.cache
            repo = self.repo
            if op in ("list", "refresh", "mark"):
                if repo.git("symbolic-ref", "-q", "HEAD").decode().strip() != repo.branch:
                    raise Conflict("Your branch changed. Reopen Agent Changes on the new branch.")
                with transaction(repo) as state:
                    sync(repo, state, self.home)
                    if op == "mark":
                        run(repo, state, parser().parse_args(
                            ["--chat", request["id"], "mark", request["revision"]]))
                    data = catalog(repo, state)
                    data.update(repo=repo.root.name, root=str(repo.root), branch=repo.branch.removeprefix("refs/heads/"),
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
            if op not in ("file", "native-review") or not self.cache:
                raise Conflict("Unknown request")
            task = self.state["tasks"][request["id"]]
            if request["revision"] != revision(task):
                raise Conflict("This review changed. Refresh it.")
            scope = request["scope"]
            if scope in ("base", "last", "reviewed"):
                files = view(task, scope)
            else:
                files = task["history"][scope]["files"]
            if "path" not in request:
                if op == "native-review":
                    raise Conflict("Choose a changed file.")
                return list(files)
            if op == "native-review":
                path = request["path"]
                if path not in files:
                    raise Conflict("That file is outside the selected review.")
                return open_native_review(repo, request["thread"], path)
            return groups(files[request["path"]])
