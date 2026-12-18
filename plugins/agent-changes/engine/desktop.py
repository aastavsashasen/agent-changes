"""Desktop entry points. Data is local, branch-specific and outside source control."""
from __future__ import annotations

import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import sys
import time

from changes import Conflict, edits_for, new_task, revision, view
from repository import discover
from tracker import ingest, sync, transaction

PLUGIN = Path(__file__).resolve().parents[1]


def enable(repo, args):
    repo.head()
    repo.output.mkdir(parents=True, exist_ok=True, mode=0o700)
    flag = repo.output / "enabled.json"
    if args.import_from:
        original = args.import_from.resolve()
        old = original / "reviews.sqlite"
        target = repo.output / "reviews.sqlite"
        if not old.is_file() or target.exists():
            raise Conflict("Import requires an existing source and a fresh destination")
        with sqlite3.connect(old.as_uri() + "?mode=ro", uri=True) as src, sqlite3.connect(target) as dest:
            row = src.execute("SELECT state FROM tracker WHERE id=1").fetchone()
            if not row or json.loads(row[0])["head"] != repo.head():
                raise Conflict("Verify the previous reader is current before import")
            src.backup(dest)
        src.close()
        dest.close()
        for patch in original.glob("*.patch"):
            if re.fullmatch(r"[a-f0-9]{64}\.patch", patch.name) and not patch.is_symlink():
                shutil.copyfile(patch, repo.output / patch.name)
    config = dict(root=str(repo.root), branch=repo.branch, receipts=args.receipts)
    if flag.exists() and json.loads(flag.read_text(encoding="utf8")) != config:
        raise Conflict("Already enabled with a different data source")
    with transaction(repo):
        pass
    flag.write_text(json.dumps(config), encoding="utf8")
    return dict(enabled=True, **config)


def source(repo):
    flag = repo.output / "enabled.json"
    if not flag.is_file():
        raise Conflict("Run enable in this checkout first")
    settings = json.loads(flag.read_text(encoding="utf8"))
    if Path(settings["root"]) != repo.root or settings["branch"] != repo.branch:
        raise Conflict("This installation belongs to a different checkout or branch")
    if settings["receipts"]:
        return Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).resolve()
    return None


def edit_paths(repo, cwd, command):
    files = {}
    current = None
    for line in command.splitlines():
        m = re.match(r"^\*\*\* (?:Add|Delete|Update) File: (.+)$", line)
        if m:
            current = repo.relative(Path(cwd) / m[1])
            if current:
                files[current] = None
        elif current and line.startswith("*** Move to: "):
            target = repo.relative(Path(cwd) / line[13:])
            if target:
                files[current] = target
    return files


def observe(repo, state, event):
    chat, turn = event["session_id"], event["turn_id"]
    stream = state["streams"].setdefault(chat, {"title": "Chat " + chat[:8], "offset": 0})
    stream["turn"] = turn
    if event.get("tool_name") != "apply_patch":
        return
    key = chat + "/" + event["tool_use_id"]
    pending = state.setdefault("hooks", {})
    for k, old in list(pending.items()):
        if old["start"] < time.time() - 900:
            del pending[k]
    if event["hook_event_name"] == "PreToolUse":
        paths = edit_paths(repo, event["cwd"], event["tool_input"]["command"])
        names = set(paths) | {p for p in paths.values() if p}
        ignored = repo.ignored(names)
        paths = {p: dest for p, dest in paths.items() if p not in ignored and dest not in ignored}
        if paths:
            pending[key] = dict(start=time.time(), paths=paths,
                                before={p: repo.disk(p) for p in names - ignored})
    elif event["hook_event_name"] == "PostToolUse":
        snapshot = pending.pop(key, None)
        if not snapshot:
            return
        changes = {}
        for path, target in snapshot["paths"].items():
            before, after = snapshot["before"][path], repo.disk(target or path)
            if target and (repo.disk(path) is not None or snapshot["before"][target] is not None):
                continue
            if before == after and not target:
                continue
            if any(path in t.get("touched", {}) and t["touched"][path] > snapshot["start"]
                   for owner, t in state["tasks"].items() if owner != chat):
                task = state["tasks"].setdefault(chat, new_task(stream["title"]))
                task["errors"][path] = "Concurrent file change during patch. Reconcile manually."
                continue
            change = edits_for(before, after)
            if target:
                change["move_path"] = target
            changes[path] = change
        ingest(repo, state, chat, turn, changes)


def stop_request(state, event):
    chat = event["session_id"]
    task = state["tasks"].get(chat)
    if event.get("stop_hook_active") or not task or not (view(task) or task["errors"] or task["staged"]):
        return {}
    if task.get("opened") == [event.get("turn_id"), revision(task)]:
        return {}
    return dict(decision="block", reason=(
        "This chat has pending changes. Open Agent Changes in ChatGPT now. "
        "Use the plugin's open --if-changed command and open_agent_changes panel. "
        "If unavailable, show the relevant diff in chat. Do not repeat the review."))


def dispatch(args):
    if args.action == "hook":
        event = json.load(sys.stdin)
        stopped = event["hook_event_name"] == "Stop"
        try:
            repo = discover(event["cwd"])
        except Conflict:
            return {} if stopped else None
        if not (repo.output / "enabled.json").is_file():
            return {} if stopped else None
        home = source(repo)
        if stopped:
            with transaction(repo) as state:
                sync(repo, state, home)
                return stop_request(state, event)
        if home and event["hook_event_name"] != "PostToolUse":
            return
        # A shell invocation can be the first operation of the approval turn.
        # Store its IDs only. Never attribute an entire shell command's writes.
        if event["tool_name"] == "Bash":
            event = {k: event[k] for k in ("session_id", "turn_id", "tool_name")}
        with transaction(repo) as state:
            sync(repo, state, home)
            if not home:
                observe(repo, state, event)
        return
    repo = discover(Path.cwd())
    if args.action == "enable":
        return enable(repo, args)
    home = source(repo)
    if args.action == "open":
        thread = os.getenv("CODEX_THREAD_ID", "")
        chat = args.chat or thread
        with transaction(repo) as state:
            sync(repo, state, home)
            task = state["tasks"].get(chat)
            changed = bool(task and (view(task) or task["errors"] or task["staged"]))
            links = state.get("linked", {})
        if not changed and links:
            from server import linked_repo
            for key, root in links.items():
                other = linked_repo(key, root)
                with transaction(other) as state:
                    sync(other, state, source(other))
                    task = state["tasks"].get(chat)
                    if task and (view(task) or task["errors"] or task["staged"]):
                        changed = True
                        break
        if args.if_changed and not changed:
            return {"changed": False}
        if changed:
            with transaction(repo) as state:
                task = state["tasks"].get(chat)
                if task:
                    task["opened"] = [state["streams"][chat].get("turn"), revision(task)]
        return dict(changed=changed, checkout=repo.output.name, thread=thread, chat=chat if changed else "")
    from review import run
    with transaction(repo) as state:
        sync(repo, state, home)
        return run(repo, state, args)
