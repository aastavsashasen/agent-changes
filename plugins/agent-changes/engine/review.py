"""Agent Changes. Run in a Git checkout with Python 3.10+."""
from __future__ import annotations

import argparse
from difflib import unified_diff
import json
import os
from pathlib import Path
import sqlite3
import sys
import time

from changes import Conflict, apply_diff, lines, new_task, revision, view
from inspection import display_files, has_pending, moved_paths, pending_paths
from repository import discover
from tracker import finish_capture, issues, reserve, sync, transaction


def summary(task, scope, moves=None):
    result = []
    moves = moved_paths(task) if moves is None else moves
    for path, pair in display_files(task, scope, moves).items():
        before, after = pair["before"], pair["after"]
        diff = list(unified_diff(lines(before), lines(after), n=0))[2:]
        item = dict(path=path, added=sum(line.startswith("+") for line in diff),
                    removed=sum(line.startswith("-") for line in diff),
                    status="A" if before is None else "D" if after is None else "M")
        if "source" in pair:
            item.update(status="R", source=pair["source"], pure=before == after,
                        inferred=pair["source"] not in task["moves"])
        if before is not None and after is not None and before != after and before.split() == after.split():
            item["whitespace"] = True
        result.append(item)
    return result


def scopes(task):
    moves = moved_paths(task)
    return {key: summary(task, key, moves) for key in ("base", "reviewed", "last")}


def catalog(repo, state):
    reviews = []
    covered = set()
    pending = pending_paths(repo, state["head"])
    for chat, task in state["tasks"].items():
        if not has_pending(task, pending):
            continue
        problems, shared = issues(repo, state, chat)
        covered.update(view(task))
        digest = revision(task)
        details = task.get("summary", {})
        bullets = details.get("items", []) if details.get("revision") == digest else []
        reviews.append(dict(id=chat, title=task["title"], revision=digest, issues=problems,
                            bullets=bullets, recovered=task.get("recovered", []),
                            shared=shared, moves=task["moves"], relocated=task.get("relocated", {}),
                            staged=repo.staged(task), updated=task.get("updated", 0),
                            history=[{"id": key, "time": entry["time"]} for key, entry in
                                     task.get("history", {}).items()],
                            scopes=scopes(task)))
    return dict(chats=sorted(reviews, key=lambda t: -t["updated"]),
                unassigned=sorted(pending - covered),
                head=state["head"], since=state["since"])


def run(repo, state, args):
    action = args.action
    if action == "sync":
        return catalog(repo, state)
    chat = args.chat or os.getenv("CODEX_THREAD_ID")
    if action == "link":
        from desktop import source
        other = discover(args.checkout)
        source(other)
        if other.root == repo.root:
            raise Conflict("Choose a different enabled checkout")
        state.setdefault("linked", {})[other.output.name] = str(other.root)
        return {"linked": other.root.name}
    if not chat or chat not in state["streams"]:
        raise Conflict("No matching local Codex chat. Use sync to list IDs.")
    turn = state["streams"][chat]["turn"]
    if action not in ("diff", "mark", "status") and chat != os.getenv("CODEX_THREAD_ID"):
        raise Conflict("Only the owning Codex chat can change this review")
    if action in ("prepare", "capture"):
        shared = reserve(repo, state, chat, args.paths, action == "capture")
        return {"reserved": args.paths, "alsoEditedBy": shared}
    if action == "finish":
        if not finish_capture(repo, state, chat, turn, args.move):
            return {"captured": [], "message": "No changes. Released reservations."}
    if action == "name":
        task = state["tasks"].setdefault(chat, new_task(args.title))
        task.update(title=args.title, named=True)
        return {"title": args.title}
    if chat not in state["tasks"]:
        if action == "status":
            return dict(chat=chat, files=[], problems={}, shared={})
        raise Conflict("No recorded changes for this chat yet")
    task = state["tasks"][chat]
    digest = revision(task)
    if action == "diff":
        if args.checkpoint:
            saved = task.get("history", {}).get(args.checkpoint)
            if not saved:
                raise Conflict("No matching review checkpoint")
            return {"title": task["title"], "revision": args.checkpoint, "files": saved["files"]}
        return {"title": task["title"], "revision": digest, "files": view(task, args.scope)}
    if action == "depends":
        if chat in args.peers or set(args.peers) - state["tasks"].keys():
            raise Conflict("Choose pending peer chat IDs from sync")
        task["depends"] = args.peers
    if action == "mark":
        if digest != args.revision:
            raise Conflict("The review changed. Reopen the latest revision.")
        if task["errors"]:
            raise Conflict("Resolve missing edits before marking this review")
        task.setdefault("history", {})[digest] = dict(time=time.time(), files=view(task))
        for rec in task["files"].values():
            rec["reviewed"] = rec["after"]
        return {"reviewed": digest}
    if action == "resolve":
        path = repo.relative(args.path)
        if path is None or path not in task["errors"]:
            raise Conflict("Choose an unresolved path in this chat")
        before = repo.contents(state["head"], [path])[path]
        proposed = apply_diff(before, Path(args.patch).read_text(encoding="utf8"))
        rec = task["files"].setdefault(path, dict(last=before, reviewed=before))
        rec.update(base=before, after=proposed)
        task["errors"].pop(path)
        task.get("pending", {}).pop(path, None)
        task["offers"].clear()
    problems, shared = issues(repo, state, chat)
    if action in ("stage", "commit"):
        if problems:
            raise Conflict(json.dumps(problems))
        if not turn or chat != os.getenv("CODEX_THREAD_ID"):
            raise Conflict("Only the owning Codex chat can stage or commit its review")
        if action == "stage":
            result = repo.publish(task, state["head"], turn)
            if getattr(args, "summary", None):
                task["summary"] = dict(revision=digest, items=args.summary[:4])
            return result
        result = repo.publish(task, state["head"], turn, args.message, args.approved)
        state["closed"][chat] = result
        del state["tasks"][chat]
        for peer in state["tasks"].values():
            if chat in peer.get("depends", []):
                peer["depends"].remove(chat)
        return result
    return dict(chat=chat, title=task["title"], revision=revision(task), problems=problems,
                shared=shared, files=summary(task, "base"))


def parser():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--chat", help="Review a specific local Codex thread")
    commands = cli.add_subparsers(dest="action", required=True)
    setup = commands.add_parser("enable")
    setup.add_argument("--receipts", action="store_true", help="Follow local Codex edit receipts as the event source")
    setup.add_argument("--import-from", type=Path, help="Import a trusted previous data directory once")
    commands.add_parser("open").add_argument("--if-changed", action="store_true")
    commands.add_parser("link").add_argument("checkout")
    commands.add_parser("hook")
    commands.add_parser("stage").add_argument("--summary", action="append")
    for name in ("sync", "status"):
        commands.add_parser(name)
    for name in ("prepare", "capture"):
        commands.add_parser(name).add_argument("paths", nargs="+")
    commands.add_parser("finish").add_argument("--move", nargs=2, metavar=("FROM", "TO"))
    commands.add_parser("name").add_argument("title")
    diff = commands.add_parser("diff").add_mutually_exclusive_group()
    diff.add_argument("--scope", choices=["base", "reviewed", "last"], default="base")
    diff.add_argument("--checkpoint", help="Reopen a previously marked revision")
    commands.add_parser("depends").add_argument("peers", nargs="*", help="Set explicit prerequisites by chat ID")
    commands.add_parser("mark").add_argument("revision")
    resolve = commands.add_parser("resolve")
    resolve.add_argument("path")
    resolve.add_argument("patch", help="Reviewed unified hunks relative to current HEAD, without file headers")
    commit = commands.add_parser("commit")
    commit.add_argument("--approved", required=True, help="Digest from the previously staged review")
    commit.add_argument("-m", "--message", required=True)
    return cli


def main():
    args = parser().parse_args()
    from desktop import dispatch
    result = dispatch(args)
    if result is None:
        return
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False).encode() + b"\n")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, sqlite3.Error) as error:
        print(f"Agent changes: {error}", file=sys.stderr)
        sys.exit(1)
