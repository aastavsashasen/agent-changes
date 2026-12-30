"""Incrementally consume successful, workspace-local Codex file-change receipts."""
from __future__ import annotations

from contextlib import contextmanager
import ast
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import time

from changes import Conflict, edits_for, merge, new_task, record, view


@contextmanager
def transaction(repo):
    repo.output.mkdir(parents=True, exist_ok=True)
    database = sqlite3.connect(repo.output / "reviews.sqlite", timeout=25)
    try:
        with database:
            database.execute("BEGIN IMMEDIATE")
            database.execute("CREATE TABLE IF NOT EXISTS tracker (id INTEGER PRIMARY KEY, state TEXT)")
            row = database.execute("SELECT state FROM tracker WHERE id=1").fetchone()
            if row:
                state = json.loads(row[0])
            else:
                install = repo.output / "installation.json"
                since = datetime.now(timezone.utc).timestamp()
                if install.exists():
                    stamp = json.loads(install.read_text(encoding="utf8"))["started"]
                    since = datetime.fromisoformat(stamp.replace("Z", "+00:00")).timestamp()
                state = dict(since=since, head=repo.head(), streams={}, tasks={}, claims={}, closed={})
            yield state
            encoded = json.dumps(state, ensure_ascii=False, separators=(",", ":"))
            if not row or row[0] != encoded:
                database.execute("INSERT OR REPLACE INTO tracker VALUES (1, ?)", (encoded,))
    finally:
        database.close()


def titles(home):
    names = {}
    index = home / "session_index.jsonl"
    if index.is_file():
        with index.open(encoding="utf8") as handle:
            for line in handle:
                if line.endswith("\n"):
                    try:
                        entry = json.loads(line)
                        names[entry["id"]] = entry["thread_name"]
                    except (KeyError, ValueError):
                        continue
    return names


def sessions(home, root, since, names=None):
    """Use Codex's local directory of chats. No prompt or response bodies are stored."""
    db = home / "state_5.sqlite"
    if not db.exists():
        raise Conflict("Codex session directory unavailable")
    if names is None:
        names = titles(home)
    sql = "SELECT id, cwd, rollout_path, title FROM threads WHERE updated_at >= ?"
    reader = sqlite3.connect(db.as_uri() + "?mode=ro", uri=True, timeout=3)
    try:
        for chat, cwd, file, title in reader.execute(sql, (int(since) - 120,)):
            if not Path(cwd.removeprefix("\\\\?\\")).resolve().is_relative_to(root):
                continue
            path = Path(file.removeprefix("\\\\?\\")).resolve()
            if path.suffix != ".jsonl" or not path.is_relative_to(home):
                continue
            if path.is_file():
                yield chat, path, (names.get(chat) or title or chat).splitlines()[0][:100]
    finally:
        reader.close()


def receive(state, chat, path, title):
    stream = state["streams"].setdefault(chat, dict(offset=0, turn=None))
    stream["title"] = title
    size = path.stat().st_size
    offsets = stream.setdefault("offsets", {})
    key = path.name
    if not offsets and stream.get("offset"):
        # Pre-migration readers consumed the original log, before session rotation.
        if chat + "_" in key:
            raise Conflict("The original log is required for migration")
        offsets[key] = stream["offset"]
    pos = offsets.get(key, 0)
    if size < pos:
        stream["warning"] = "Session history shortened. Check recorded edits before staging."
        return
    if size == pos:
        return
    with path.open("rb") as f:
        f.seek(pos)
        while f.tell() < size:
            line = f.readline()
            if not line.endswith(b"\n"):
                break
            offsets[key] = f.tell()
            if not any(key in line[:500] for key in (b"task_started", b"item_completed", b"patch_apply_end")):
                continue
            event = json.loads(line)
            if event["type"] != "event_msg":
                continue
            payload = event["payload"]
            when = datetime.fromisoformat(event["timestamp"].replace("Z", "+00:00")).timestamp()
            if payload.get("thread_id", chat) != chat:
                continue
            if payload["type"] == "task_started":
                stream["turn"] = payload.get("turn_id")
                continue
            if when < state["since"]:
                continue
            if payload["type"] == "patch_apply_end" and payload.get("success"):
                item = payload
            elif payload["type"] == "item_completed":
                item = payload["item"]
                if item["type"] != "FileChange" or item.get("status") != "completed":
                    continue
            else:
                continue
            turn = payload.get("turn_id") or stream["turn"]
            uid = item.get("id") or item.get("call_id")
            if turn and uid and uid not in stream.get("recent", []):
                stream["recent"] = (stream.get("recent", []) + [uid])[-100:]
                yield when, chat, turn, item["changes"]


MOVE_ERROR = "A pending move changed upstream. Reconcile the paths."


def retire_moves(repo, task, head):
    """A move committed outside AC can already be complete, even in an old store."""
    paths = set(task["moves"]) | set(task["moves"].values())
    if not paths:
        return
    latest = repo.contents(head, paths)
    for src, dest in list(task["moves"].items()):
        pair = (src, dest)
        if any(p not in task["files"] or latest[p] != task["files"][p]["after"]
               or p in task.get("pending", {}) or task["errors"].get(p) not in (None, MOVE_ERROR)
               for p in pair) or latest[dest] is None:
            continue
        # Keep unresolved or partly committed moves for reconciliation. Never
        # interpret another chat's staged work as proof that a move landed.
        if any(p in task["staged"] and task["staged"][p] != latest[p] for p in pair):
            continue
        del task["moves"][src]
        for p in pair:
            task["errors"].pop(p, None)
            task["staged"].pop(p, None)
            del task["files"][p]


def rebase(repo, state, head):
    """Preserve independent edits across unrelated commits and completed renames."""
    old = state["head"]
    # Older builds advanced the recorded HEAD after flagging both ends of a
    # completed rename. Reconcile those records even without a new commit.
    for chat, task in list(state["tasks"].items()):
        if not task["moves"] or (old == head and MOVE_ERROR not in task["errors"].values()):
            continue
        retire_moves(repo, task, head)
        if not view(task) and not task["staged"] and not task["errors"]:
            del state["tasks"][chat]
    if old == head:
        return
    tokens = repo.git("diff", "--name-status", "-z", "-M", old, head).decode().split("\0")
    moves = {}
    cursor = 0
    while cursor < len(tokens) - 1:
        code, path = tokens[cursor:cursor+2]
        cursor += 2
        if code.startswith("R"):
            moves[path] = tokens[cursor]
            cursor += 1
    for chat, task in list(state["tasks"].items()):
        paths = list(task["files"])
        targets = [moves.get(p, p) for p in paths]
        latest = repo.contents(head, targets)
        for path, target in zip(paths, targets):
            rec = task["files"][path]
            if target == path and rec["base"] == latest[target]:
                continue
            if path in task["moves"] or target != path and target in task["files"]:
                task["errors"][path] = MOVE_ERROR
                continue
            try:
                if (rec["after"] == latest[target] and path == target and path not in task["errors"]
                        and path not in task["moves"].values()
                        and task["staged"].get(path, rec["after"]) == rec["after"]):
                    task["files"].pop(path)
                    task["staged"].pop(path, None)
                    continue
                fresh = {key: merge(rec["base"], value, latest[target]) for key, value in rec.items()}
                if path in task["staged"]:
                    projected = merge(rec["base"], task["staged"][path], latest[target])
                    del task["staged"][path]
                    task["staged"][target] = projected
                del task["files"][path]
                task["files"][target] = fresh
                if target != path:
                    task.setdefault("relocated", {})[path] = target
            except Conflict as error:
                task["errors"][path] = f"Committed change overlaps this review. {error}"
        task["staged"] = {p: v for p, v in task["staged"].items()
                          if p in task["files"] and v != task["files"][p]["base"]}
        if not view(task) and not task["staged"] and not task["errors"]:
            del state["tasks"][chat]
    state["head"] = head


def ingest(repo, state, chat, turn, changes):
    paths = {}
    for raw, change in changes.items():
        path = repo.relative(raw)
        if path is None:
            continue
        target = repo.relative(change["move_path"]) if change.get("move_path") else None
        if change.get("move_path") and not target:
            continue
        paths[path] = (change, target)
    names = set(paths) | {target for _, target in paths.values() if target}
    ignored = repo.ignored(names)
    names -= ignored
    if not names:
        return
    task = state["tasks"].setdefault(chat, new_task(state["streams"][chat]["title"]))
    try:
        base = repo.contents(state["head"], names)
    except Conflict as error:
        for path in names:
            task["errors"][path] = str(error)
        return
    for path, (change, target) in paths.items():
        if path in ignored or target in ignored:
            continue
        try:
            if target and base[target] is not None:
                raise Conflict("Move would replace a tracked destination")
            record(task, turn, path, change, base[path], target)
        except (Conflict, KeyError) as error:
            task["errors"].setdefault(path, str(error))
            task.setdefault("pending", {}).setdefault(path, []).append(change)
        task["updated"] = time.time()
        task.setdefault("touched", {})
        for name in (path, target):
            if name:
                task["touched"][name] = task["updated"]
            if state["claims"].get(name, {}).get("owner") == chat:
                del state["claims"][name]


def fragments(state, home, chat, path):
    """Resume can create a new JSONL file for the same session ID."""
    stream = state["streams"].get(chat, {})
    known = stream.get("fragments", [])
    if chat + "_" in path.name and str(path) not in known:
        import re
        if not re.fullmatch("[a-zA-Z0-9-]+", chat):
            raise Conflict("Invalid session id")
        root = home / "sessions"
        known = sorted(str(p.resolve()) for p in root.glob(f"*/*/*/rollout-*-{chat}*.jsonl")
                       if p.resolve().is_relative_to(root)
                       and (p.stem.endswith(chat) or chat + "_" in p.stem))
    for old in known:
        p = Path(old)
        if p != path and p.is_file() and p.resolve().is_relative_to(home):
            yield p
    yield path
    state["streams"][chat]["fragments"] = known or [str(path)]


def sync(repo, state, home):
    events = []
    names = titles(home) if home else {}
    feeds = sessions(home, repo.root, state["since"], names) if home is not None else ()
    for chat, path, title in feeds:
        for part in fragments(state, home, chat, path):
            events.extend(receive(state, chat, part, title))
    for chat, task in state["tasks"].items():
        title = names.get(chat) or state["streams"][chat].get("title")
        if title and title != chat and not title.startswith("Chat "):
            task["title"] = title
            task.pop("named", None)
    rebase(repo, state, repo.head())
    for _, chat, turn, changes in sorted(events, key=lambda event: event[0]):
        ingest(repo, state, chat, turn, changes)
    for path, claim in list(state["claims"].items()):
        if claim["until"] < time.time():
            del state["claims"][path]


def python_names(path, text):
    """Only direct imports and top-level definitions are knowable without running code."""
    imports, defined = set(), set()
    if not text or not path.endswith(".py"):
        return imports, defined
    try:
        tree = ast.parse(text)
    except (SyntaxError, ValueError, RecursionError):
        return imports, defined
    for node in tree.body:
        if isinstance(node, (ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            defined.add(node.name)
        elif isinstance(node, ast.Assign):
            defined.update(t.id for t in node.targets if isinstance(t, ast.Name))
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imports.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            parts = path.split("/")[:-node.level] if node.level else []
            if node.module:
                parts.append(node.module)
            imports.add(".".join(parts))
            imports.update(".".join(parts + [item.name]) for item in node.names)
    return imports, defined


def dependencies(state, chat):
    task = state["tasks"][chat]
    problems = {}
    pending = {}
    for other, peer in state["tasks"].items():
        if other == chat:
            continue
        if other in task.get("depends", []) and (view(peer) or peer["errors"]):
            problems[other] = "Depends on " + peer["title"]
        for path, change in view(peer).items():
            if not path.endswith(".py"):
                continue
            module = path[:-3].replace("/", ".").removesuffix(".__init__")
            before, after = change["before"], change["after"]
            if before is None or after is None:
                pending[module] = peer["title"]
            else:
                for name in python_names(path, after)[1] - python_names(path, before)[1]:
                    pending[module + "." + name] = peer["title"]
    if pending:
        for path, change in view(task).items():
            added = python_names(path, change["after"])[0] - python_names(path, change["before"])[0]
            matches = sorted(added.intersection(pending))
            if matches:
                problems[path] = "Check pending import " + ", ".join(
                    f"{name} ({pending[name]})" for name in matches)
    return problems


def issues(repo, state, chat):
    task = state["tasks"][chat]
    problems = {**dependencies(state, chat), **task["errors"]}
    if state["streams"][chat].get("warning"):
        problems["History"] = state["streams"][chat]["warning"]
    shared = {}
    for path, rec in task["files"].items():
        if rec["base"] == rec["after"] and path not in task["staged"]:
            continue
        for other, peer in state["tasks"].items():
            if chat == other:
                continue
            if path in peer["moves"]:
                shared.setdefault(path, []).append(peer["title"])
                problems[path] = f"Waiting for {peer['title']} to move this to {peer['moves'][path]}"
                continue
            if path in peer["errors"]:
                problems[path] = f"Unresolved edit in {peer['title']}"
            if path not in peer["files"]:
                continue
            second = peer["files"][path]
            if second["base"] == second["after"]:
                continue
            shared.setdefault(path, []).append(peer["title"])
            if path in task["moves"]:
                continue
            try:
                merge(rec["base"], rec["after"], second["after"], independent=True)
            except Conflict as error:
                problems[path] = f"{error} with {peer['title']}"
        if path in problems:
            continue
        try:
            disk = repo.disk(path)
            origin = repo.origin(task, path)
            if merge(origin, rec["after"], disk) != disk:
                raise Conflict("Review differs from the current working file")
        except Conflict as error:
            problems[path] = str(error)
    return problems, shared


def reserve(repo, state, chat, paths, capture=False):
    names = [repo.relative(p) for p in paths]
    if None in names or repo.ignored(names):
        raise Conflict("Only named, non-ignored repository files are supported")
    shared = {}
    for path in names:
        claim = state["claims"].get(path)
        if claim and claim["owner"] != chat:
            raise Conflict(f"{path} reserved by {claim['owner']} until their edit lands")
        for owner, task in state["tasks"].items():
            if owner != chat and path in task["moves"]:
                raise Conflict(f"{path} is moving to {task['moves'][path]} in {task['title']}")
            if owner != chat and path in view(task):
                shared.setdefault(path, []).append(task["title"])
        content = repo.disk(path)
        if claim and claim["capture"]:
            raise Conflict(f"Finish the existing capture for {path} first")
        state["claims"][path] = dict(owner=chat, until=time.time() + 900, capture=capture,
                                     before=content if capture else None)
    return shared


def finish_capture(repo, state, chat, turn, move=None):
    changes = {}
    found = False
    for name, claim in list(state["claims"].items()):
        if claim["owner"] != chat or not claim["capture"]:
            continue
        found = True
        if any(t.get("touched", {}).get(name, 0) > claim["until"] - 900
               for owner, t in state["tasks"].items() if owner != chat):
            raise Conflict(f"Another chat edited {name} during capture")
        after = repo.disk(name)
        if claim["before"] != after:
            changes[name] = edits_for(claim["before"], after)
        del state["claims"][name]
    if move:
        old, new = [repo.relative(p) for p in move]
        if changes.get(old, {}).get("type") != "delete" or changes.get(new, {}).get("type") != "add":
            raise Conflict("Expected both ends of the reserved move")
        change = edits_for(changes[old]["content"], changes.pop(new)["content"])
        changes[old] = dict(change, move_path=new)
    if not found:
        raise Conflict("No active capture. Check reservations and the files edited.")
    ingest(repo, state, chat, turn, changes)
    return list(changes)
