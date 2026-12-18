"""Integration tests using disposable working trees."""
from concurrent.futures import ThreadPoolExecutor
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
from changes import Conflict, apply_diff, edits_for, merge, revision, view
from repository import Repository
from review import catalog, parser, run
from tracker import ingest, issues, rebase, reserve, sync, transaction


BASE = "title = 'original'\n# a\n# b\n# c\n# d\n# e\nperiod = 10\n"


class Reviews(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        import subprocess
        subprocess.run(["git", "init", "-q", "-b", "main", str(self.root)], check=True)
        self.repo = Repository(self.root)
        self.repo.output = self.root / "tools/output"
        self.git = self.repo.git
        self.git("config", "user.name", "Review fixture")
        self.git("config", "user.email", "fixture@example.invalid")
        self.git("config", "core.autocrlf", "false")
        self.git("config", "commit.gpgsign", "false")
        self.git("config", "core.hooksPath", "no-hooks")
        self.file = self.root / "a.py"
        self.file.write_bytes(BASE.encode())
        (self.root / ".gitignore").write_text("tools/**/output/\nprivate.txt\n")
        self.git("add", ".")
        self.git("commit", "-qm", "Fixture baseline")
        self.repo.output.mkdir(parents=True)
        self.state = dict(tasks={}, claims={}, closed={}, streams={
            c: dict(title="Chat " + c, turn="1") for c in "ABC"
        }, head=self.repo.head(), since=0)

    def edit(self, chat, old, new, path="a.py", turn="1"):
        file = self.root / path
        file.write_bytes(file.read_bytes().replace(old.encode(), new.encode()))
        ingest(self.repo, self.state, chat, turn, {path: edits_for(BASE.replace("original", old)
                if old == "changed" else BASE, file.read_text())})

    def issue(self, chat, *command):
        old = os.environ.get("CODEX_THREAD_ID")
        os.environ["CODEX_THREAD_ID"] = chat
        try:
            return run(self.repo, self.state, parser().parse_args(command))
        finally:
            if old is None:
                del os.environ["CODEX_THREAD_ID"]
            else:
                os.environ["CODEX_THREAD_ID"] = old

    def stage_commit(self, chat):
        digest = self.issue(chat, "stage")["review"]
        self.state["streams"][chat]["turn"] = "approved"
        result = self.issue(chat, "commit", "--approved", digest, "-m", "Review fixture")
        rebase(self.repo, self.state, self.repo.head())
        return result

    def test_concurrent_same_file_isolated_commits(self):
        self.edit("A", "original", "changed")
        self.issue("A", "stage")
        b = BASE.replace("10", "20")
        self.file.write_bytes(b.replace("original", "changed").encode())
        ingest(self.repo, self.state, "B", "1", {"a.py": edits_for(BASE, b)})
        self.issue("B", "stage")
        self.assertEqual(self.git("show", ":a.py"), self.file.read_bytes())
        self.assertEqual(view(self.state["tasks"]["B"])["a.py"]["after"], b)
        self.stage_commit("A")
        self.assertEqual(self.git("show", "HEAD:a.py").decode(), BASE.replace("original", "changed"))
        self.assertIn(b"+period = 20", self.git("diff", "--cached"))
        self.assertNotIn(b"+title", self.git("diff", "--cached"))
        self.stage_commit("B")
        self.assertFalse(self.git("status", "--porcelain"))

    def test_checkpoint_two_revisions_and_approval(self):
        self.edit("A", "original", "changed")
        ingest(self.repo, self.state, "A", "1", {"test.py": {"type": "add", "content": "ok\n"}})
        (self.root / "test.py").write_bytes(b"ok\n")
        digest = self.issue("A", "stage")["review"]
        with self.assertRaises(Conflict):
            self.issue("A", "commit", "--approved", digest, "-m", "Premature")
        self.issue("A", "mark", digest)
        self.state["streams"]["A"]["turn"] = "2"
        self.edit("A", "changed", "final", turn="2")
        with self.assertRaises(Conflict):
            self.issue("A", "commit", "--approved", digest, "-m", "Obsolete")
        with self.assertRaises(Conflict):
            self.issue("A", "mark", digest)
        task = self.state["tasks"]["A"]
        saved = self.issue("A", "diff", "--checkpoint", digest)
        self.assertIn("changed", saved["files"]["a.py"]["after"])
        self.assertEqual(set(view(task)), {"a.py", "test.py"})
        for scope in ("last", "reviewed"):
            self.assertEqual(list(view(task, scope)), ["a.py"])
            self.assertIn("changed", view(task, scope)["a.py"]["before"])
        self.stage_commit("A")
        self.assertIn(b"final", self.git("show", "HEAD:a.py"))
        self.assertNotIn("A", self.state["tasks"])

    def test_rename_carries_other_staged_work(self):
        self.edit("A", "original", "changed")
        self.issue("A", "stage")
        reserved = self.issue("B", "capture", "a.py", "renamed.py")
        self.assertEqual(reserved["alsoEditedBy"], {"a.py": ["Chat A"]})
        self.file.rename(self.root / "renamed.py")
        self.issue("B", "finish", "--move", "a.py", "renamed.py")
        self.assertIn("Waiting", issues(self.repo, self.state, "A")[0]["a.py"])
        self.stage_commit("B")
        self.assertEqual(self.git("show", "HEAD:renamed.py").decode(), BASE)
        self.assertIn(b"changed", self.git("show", ":renamed.py"))
        self.assertEqual(list(view(self.state["tasks"]["A"])), ["renamed.py"])
        self.stage_commit("A")
        self.assertFalse(self.git("status", "--porcelain"))

    def test_overlap_or_ambiguous_context_fails_closed(self):
        self.edit("A", "original", "changed")
        ingest(self.repo, self.state, "B", "1", {"a.py": edits_for(BASE, BASE.replace("original", "other"))})
        for c in "AB":
            with self.assertRaises(Conflict):
                self.issue(c, "stage")
        self.assertFalse(self.git("diff", "--cached"))
        with self.assertRaises(Conflict):
            apply_diff("x\nx\n", "@@ -7 +7 @@\n-x\n+y\n")

    def test_reservations_and_generator(self):
        self.issue("A", "capture", "a.py")
        self.assertEqual(self.issue("A", "finish")["captured"], [])
        self.assertFalse(self.state["claims"])
        self.issue("A", "capture", "a.py")
        with self.assertRaises(Conflict):
            self.issue("B", "prepare", "a.py")
        self.file.write_bytes(b"generated\n")
        self.issue("A", "finish")
        self.assertEqual(view(self.state["tasks"]["A"])["a.py"]["after"], "generated\n")
        self.issue("B", "prepare", "a.py")
        for name in ["../outside", ".git/config", "private.txt", ".env", "tools/output/log"]:
            with self.assertRaises(Conflict):
                reserve(self.repo, self.state, "A", [name])

    def test_deletion_and_unrelated_user_edits_survive(self):
        self.file.unlink()
        ingest(self.repo, self.state, "A", "1", {"a.py": edits_for(BASE, None)})
        apart = self.root / "user.txt"
        apart.write_bytes(b"staged\n")
        self.git("add", "user.txt")
        apart.write_bytes(b"unstaged\n")
        self.stage_commit("A")
        self.assertEqual(self.git("show", ":user.txt"), b"staged\n")
        self.assertEqual(apart.read_bytes(), b"unstaged\n")
        self.assertEqual(self.git("diff", "--name-only", "HEAD^", "HEAD"), b"a.py\n")

    def test_reverted_work_removes_previous_stage(self):
        self.edit("A", "original", "changed")
        self.issue("A", "stage")
        self.edit("A", "changed", "original", turn="2")
        self.issue("A", "stage")
        self.assertFalse(self.git("diff", "--cached"))
        self.assertFalse(catalog(self.repo, self.state)["chats"])

    def test_dirty_after_review_and_lock_contention(self):
        self.edit("A", "original", "changed")
        digest = self.issue("A", "stage")["review"]
        self.state["streams"]["A"]["turn"] = "2"
        self.file.write_bytes(b"other\n")
        with self.assertRaises(Conflict):
            self.issue("A", "commit", "--approved", digest, "-m", "Stale")
        self.file.write_bytes(BASE.replace("original", "changed").encode())
        lock = self.root / ".git/index.lock"
        lock.write_bytes(b"foreign")
        with self.assertRaises(FileExistsError):
            self.issue("A", "stage")
        self.assertEqual(lock.read_bytes(), b"foreign")

    def test_missing_stage_and_tampered_approval(self):
        self.edit("A", "original", "changed")
        offer = self.issue("A", "stage")
        digest = offer["review"]
        self.assertTrue(catalog(self.repo, self.state)["chats"][0]["staged"])
        self.git("restore", "--staged", "--", "a.py")
        self.assertFalse(catalog(self.repo, self.state)["chats"][0]["staged"])
        self.state["streams"]["A"]["turn"] = "2"
        with self.assertRaisesRegex(Conflict, "index"):
            self.issue("A", "commit", "--approved", digest, "-m", "Missing")
        self.issue("A", "stage")
        self.state["streams"]["A"]["turn"] = "3"
        Path(offer["patch"]).write_text("tampered")
        with self.assertRaisesRegex(Conflict, "patch"):
            self.issue("A", "commit", "--approved", digest, "-m", "Altered")
        self.assertEqual(self.repo.head(), self.state["head"])
        self.assertEqual(self.git("show", ":a.py"), self.file.read_bytes())

    def test_prerequisites_for_new_modules_and_symbols(self):
        self.git("config", "core.autocrlf", "true")
        for chat, path, text in [
            ("A", "pkg/new.py", "def build(): pass\n"),
            ("B", "pkg/test.py", "from .new import build\n"),
            ("C", "runner.py", "from a import report\n"),
        ]:
            (self.root / path).parent.mkdir(exist_ok=True)
            (self.root / path).write_text(text)
            ingest(self.repo, self.state, chat, "1", {path: edits_for(None, text)})
        self.file.write_text(BASE + "def report(): pass\n")
        ingest(self.repo, self.state, "A", "1", {"a.py": edits_for(BASE, self.file.read_text())})
        for chat in "BC":
            with self.assertRaisesRegex(Conflict, "Chat A"):
                self.issue(chat, "stage")
        self.issue("C", "depends", "B")
        self.stage_commit("A")
        with self.assertRaisesRegex(Conflict, "Chat B"):
            self.issue("C", "stage")
        self.stage_commit("B")
        self.stage_commit("C")
        self.assertFalse(self.git("status", "--porcelain"))

    def test_parallel_stage_from_three_pending_chats(self):
        with transaction(self.repo) as state:
            state.update(self.state)
            for chat in "ABC":
                path = chat + ".txt"
                (self.root / path).write_bytes(chat.encode())
                ingest(self.repo, state, chat, "1", {path: edits_for(None, chat)})
        def stage(chat):
            with transaction(self.repo) as state:
                item = self.repo.publish(state["tasks"][chat], state["head"], "1")
                diff = Path(item["patch"]).read_text()
                self.assertEqual(diff.count("diff --git"), 1)
                self.assertIn("+" + chat, diff)
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(stage, "ABC"))
        self.assertEqual(self.git("diff", "--cached", "--name-only").splitlines(),
                         [b"A.txt", b"B.txt", b"C.txt"])

    def test_restage_after_peer_keeps_only_their_lines(self):
        self.edit("A", "original", "changed")
        self.issue("A", "stage")
        peer = BASE.replace("10", "20")
        self.file.write_bytes(peer.encode())
        self.git("add", "a.py")
        self.file.write_bytes(peer.replace("original", "changed").encode())
        self.assertFalse(self.repo.staged(self.state["tasks"]["A"]))
        self.issue("A", "stage")
        self.assertEqual(self.git("show", ":a.py"), self.file.read_bytes())
        self.stage_commit("A")
        self.assertIn(b"+period = 20", self.git("diff", "--cached"))
        self.assertNotIn(b"+title", self.git("diff", "--cached"))

    def test_conflict_on_shared_partial_hunk_and_wrong_owner(self):
        self.edit("A", "original", "changed")
        self.file.write_text(self.file.read_text().replace("10", "20"))
        ingest(self.repo, self.state, "B", "1", {"a.py": edits_for(BASE, self.file.read_text())})
        for chat in "AB":
            with self.assertRaisesRegex(Conflict, "Both chats"):
                self.issue(chat, "stage")
        with self.assertRaisesRegex(Conflict, "owning"):
            self.issue("C", "--chat", "A", "stage")

    def test_stale_head_and_foreign_commit_are_safe(self):
        self.edit("A", "original", "changed")
        self.issue("A", "stage")
        self.git("commit", "-qm", "Independent external commit")
        with self.assertRaisesRegex(Conflict, "branch has moved"):
            self.issue("A", "stage")
        rebase(self.repo, self.state, self.repo.head())
        self.assertFalse(self.state["tasks"])
        self.assertFalse((self.root / ".git/index.lock").exists())

    def test_binary_input_and_conflicting_context(self):
        self.edit("A", "original", "changed")
        before = self.file.read_text()
        after = before.replace("changed", "something else")
        self.file.write_text(after)
        ingest(self.repo, self.state, "B", "1", {"a.py": edits_for(before, after)})
        for chat in "AB":
            with self.assertRaises(Conflict):
                self.issue(chat, "stage")
        (self.root / "binary").write_bytes(b"a\0b")
        with self.assertRaisesRegex(Conflict, "Binary"):
            self.issue("C", "capture", "binary")

    def test_three_chats_replay_after_restart_and_partial_line(self):
        home = self.repo.output / "codex"
        home.mkdir()
        db = sqlite3.connect(home / "state_5.sqlite")
        db.execute("create table threads(id,cwd,rollout_path,title,updated_at)")
        for chat in "ABC":
            path = home / (chat + ".jsonl")
            db.execute("insert into threads values(?,?,?,?,?)",
                       (chat, str(self.root), str(path), "Task " + chat, 9999999999))
            def item(status, name):
                return dict(type="item_completed", thread_id=chat, turn_id="t1", item=dict(
                    type="FileChange", id=name, status=status, changes={
                        str(self.root / name): dict(type="add", content=chat)}))
            events = [dict(type="task_started", turn_id="t1"), item("failed", "bad"),
                      item("completed", chat), item("completed", chat)]
            data = [json.dumps(dict(timestamp="2030-01-01T00:00:00Z", type="event_msg", payload=e)) for e in events]
            path.write_bytes(("\n".join(data) + ("\n" if chat != "C" else "")).encode())
            (self.root / chat).write_bytes(chat.encode())
        db.commit()
        db.close()
        def refresh(_):
            with transaction(self.repo) as state:
                sync(self.repo, state, home)
                self.assertEqual(len(state["tasks"]), 3)
                for c in "ABC":
                    self.assertEqual(list(view(state["tasks"][c])), [c])
                    self.assertFalse(state["tasks"][c]["errors"])
        with ThreadPoolExecutor(max_workers=3) as pool:
            list(pool.map(refresh, range(3)))
        with path.open("ab") as handle:
            handle.write(b"\n")
        refresh(4)

    def test_diff_edge_cases(self):
        for original, final in [("a", "b"), ("a\n", "b"), ("", "b\n"), (BASE, BASE.upper()),
                                ("a\nb\nc\nd\ne\n", "first\nx\nb\nc\nd\nlast\n")]:
            self.assertEqual(apply_diff(original, edits_for(original, final)["unified_diff"]), final)
        self.assertEqual(apply_diff("a\n", "@@ -1 +1 @@\n-a\r\n+b\r\n"), "b\n")
        with self.assertRaises(Conflict):
            merge("1\n", "a\n", "b\n")

    def test_blank_line_insertions_are_stable(self):
        before = "a\nb\n\nx\n"
        after = before.replace("x", "new\n\nx")
        other = before.replace("a", "z\ny")
        combined = after.replace("a", "z\ny")
        self.assertEqual(merge(before, after, other), combined)
        self.assertEqual(merge(before, after, combined), combined)

    def test_rotating_session_logs_preserve_first_turn(self):
        from tracker import fragments, receive
        home = self.repo.output
        folder = home / "sessions/2030/01/01"
        folder.mkdir(parents=True)
        old = folder / "rollout-01-A.jsonl"
        new = folder / "rollout-02-A_restart.jsonl"
        for path, turn in [(old, "1"), (new, "2")]:
            start = dict(type="task_started", turn_id=turn)
            item = dict(type="FileChange", status="completed", id=turn,
                        changes={turn: edits_for(None, turn)})
            edit = dict(type="item_completed", turn_id=turn, item=item)
            path.write_bytes("".join(json.dumps(dict(timestamp="2030-01-01T00:00:00Z",
                             type="event_msg", payload=e))+"\n" for e in (start, edit)).encode())
        stream = self.state["streams"]["A"]
        stream.update(offset=old.stat().st_size, recent=["1"])
        def collect():
            return [event for path in fragments(self.state, home, "A", new)
                    for event in receive(self.state, "A", path, "Chat A")]
        self.assertEqual([e[2] for e in collect()], ["2"])
        self.assertEqual(collect(), [])

    def test_hooks_in_workspace_with_spaces(self):
        from desktop import observe
        path = "space here.py"
        event = dict(session_id="D", turn_id="new", tool_name="apply_patch",
                     tool_use_id="abc", cwd=str(self.root),
                     tool_input={"command":"*** Begin Patch\n*** Add File: "+path+"\n+content\n*** End Patch"})
        observe(self.repo, self.state, dict(event, hook_event_name="PreToolUse"))
        (self.root / path).write_bytes(b"content\n")
        for _ in range(2):
            observe(self.repo, self.state, dict(event, hook_event_name="PostToolUse"))
        task = self.state["tasks"]["D"]
        self.assertFalse(task["errors"])
        self.assertEqual(view(task)[path]["after"], "content\n")
        observe(self.repo, self.state, dict(session_id="D", turn_id="iteration", tool_name="Bash"))
        self.assertEqual(self.state["streams"]["D"]["turn"], "iteration")
        self.assertEqual(task["turn"], "new")

    def test_non_main_and_cross_branch_protection(self):
        self.git("switch", "-qc", "topic")
        repo = Repository(self.root)
        repo.output = self.repo.output
        self.edit("A","original","changed")
        with self.assertRaises(Conflict):
            self.issue("A","stage")
        self.repo = repo
        self.stage_commit("A")
        self.assertEqual(self.git("show", "main:a.py"), BASE.encode())
        self.assertIn(b"changed", self.git("show","topic:a.py"))
