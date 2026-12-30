"""AC review projections and checkpoints, tested against real temporary Git trees."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine"))
import test_reviews
from changes import Conflict, edits_for, revision, view
from inspection import comparison, display_files, moved_paths
from review import catalog, scopes
from server import Workspace
from tracker import MOVE_ERROR, ingest, issues, rebase, transaction

BASE = test_reviews.BASE


class Inspection(unittest.TestCase):
    def setUp(self):
        self.case = test_reviews.Reviews()
        self.case.setUp()
        self.addCleanup(self.case.doCleanups)
        self.repo, self.state = self.case.repo, self.case.state

    def move(self, after=BASE):
        self.case.issue("A", "capture", "a.py", "b.py")
        self.case.file.rename(self.repo.root / "b.py")
        (self.repo.root / "b.py").write_bytes(after.encode())
        self.case.issue("A", "finish", "--move", "a.py", "b.py")
        return self.state["tasks"]["A"]

    def commit(self):
        self.repo.git("add", "-A")
        self.repo.git("commit", "-qm", "External commit")

    def persist(self):
        with transaction(self.repo) as state:
            state.update(self.state)
        w = Workspace(self.repo, None)
        w.action(dict(op="refresh"))
        return w

    def test_completed_external_move_with_edits_retires(self):
        self.move(BASE.replace("10", "20"))
        self.case.issue("A", "stage")
        self.commit()
        rebase(self.repo, self.state, self.repo.head())
        self.assertNotIn("A", self.state["tasks"])
        self.assertFalse(catalog(self.repo, self.state)["chats"])
        self.assertFalse(self.repo.git("status", "--porcelain"))

    def test_already_rebased_obsolete_move_is_repaired_once(self):
        task = self.move()
        self.commit()
        self.state["head"] = self.repo.head()
        task["errors"]["a.py"] = MOVE_ERROR
        task["files"]["b.py"]["base"] = BASE
        self.case.issue("B", "capture", "other.txt")
        (self.repo.root / "other.txt").write_text("peer")
        self.case.issue("B", "finish")
        for _ in range(2):
            rebase(self.repo, self.state, self.repo.head())
            self.assertEqual(list(self.state["tasks"]), ["B"])
            self.assertEqual(catalog(self.repo, self.state)["chats"][0]["id"], "B")

    def test_incomplete_move_keeps_warning(self):
        self.move()
        self.repo.git("add", "a.py")
        self.repo.git("commit", "-qm", "Only remove original")
        rebase(self.repo, self.state, self.repo.head())
        self.assertIn("a.py", self.state["tasks"]["A"]["errors"])
        self.assertEqual(catalog(self.repo, self.state)["chats"][0]["id"], "A")

    def test_reverted_paths_excluded_from_pending_scopes(self):
        self.case.edit("A", "original", "changed")
        task = self.state["tasks"]["A"]
        self.case.issue("A", "mark", revision(task))
        self.case.edit("A", "changed", "original", turn="2")
        for items in scopes(task).values():
            self.assertEqual(items, [])
        self.assertFalse(catalog(self.repo, self.state)["chats"])

    def test_clean_git_hides_stale_receipt_without_destroying_it(self):
        self.case.edit("A", "original", "changed")
        self.case.file.write_bytes(BASE.encode())
        self.assertFalse(self.repo.git("status", "--porcelain"))
        self.assertFalse(catalog(self.repo, self.state)["chats"])
        self.assertIn("A", self.state["tasks"])

    def test_move_projection_preserves_git_paths_and_marking(self):
        task = self.move(BASE.replace("10", "20"))
        before = revision(task)
        row, = scopes(task)["base"]
        self.assertEqual((row["source"], row["path"], row["added"], row["removed"]), ("a.py", "b.py", 1, 1))
        self.assertEqual(set(view(task)), {"a.py","b.py"})
        self.assertEqual(display_files(task, "base")["b.py"]["before"], BASE)
        w = self.persist()
        ref = dict(id="A", revision=before, path="b.py")
        self.assertFalse(w.action(dict(ref, op="mark-file"))["reviewed"])
        self.assertEqual(len(w.action(dict(ref, op="unmark-file"))["reviewed"]),1)
        self.assertEqual(revision(w.state["tasks"]["A"]),before)
        self.assertFalse(self.repo.git("diff","--cached"))

    def test_file_review_survives_reopen_and_invalidates_on_edit(self):
        self.case.edit("A", "original", "changed")
        self.case.issue("A", "capture", "more.txt")
        (self.repo.root/"more.txt").write_text("extra")
        self.case.issue("A", "finish")
        w = self.persist()
        ref = dict(op="mark-file",id="A",revision=revision(self.state["tasks"]["A"]),path="a.py")
        remaining = w.action(ref)["reviewed"]
        self.assertEqual([f["path"] for f in remaining], ["more.txt"])
        w = Workspace(self.repo, None)
        self.assertEqual(w.action(dict(op="refresh"))["chats"][0]["scopes"]["reviewed"],remaining)
        with self.assertRaises(Conflict):
            w.action(dict(ref,path="../other"))
        old = BASE.replace("original","changed")
        new = BASE.replace("original","again")
        self.case.file.write_bytes(new.encode())
        with transaction(self.repo) as state:
            ingest(self.repo,state,"A","3",{"a.py":edits_for(old,new)})
        with self.assertRaises(Conflict):
            w.action(ref)
        self.assertEqual(len(w.action(dict(op="refresh"))["chats"][0]["scopes"]["reviewed"]),2)

    def test_ambiguous_identical_files_are_not_paired(self):
        task = self.move()
        task["moves"].clear()
        self.assertEqual(moved_paths(task), {"b.py":"a.py"})
        ingest(self.repo, self.state, "A", "1", {"c.py": edits_for(None, BASE)})
        self.assertFalse(moved_paths(task))

    def test_formatting_flag_never_changes_proposal(self):
        self.case.edit("A", "period = 10", "period  =  10")
        task = self.state["tasks"]["A"]
        self.assertTrue(scopes(task)["base"][0]["whitespace"])
        self.assertIn("period  =  10", view(task)["a.py"]["after"])

    def test_visual_overlap_agrees_with_commit_guard(self):
        self.case.edit("A", "original", "changed")
        for chat, after in (("B", BASE.replace("original","other")), ("C",BASE.replace("10","20"))):
            ingest(self.repo, self.state, chat, "1", {"a.py":edits_for(BASE,after)})
        peers = {p["id"]:p for p in comparison(self.state,"A","a.py")}
        self.assertTrue(peers["B"]["mine"][0]["overlap"])
        self.assertEqual(peers["B"]["theirs"][0]["start"],1)
        self.assertNotIn("combined",peers["B"])
        self.assertFalse(peers["C"]["mine"][0]["overlap"])
        self.assertEqual([op["start"] for op in peers["C"]["combined"]],[1,7])
        self.assertIn("a.py",issues(self.repo,self.state,"A")[0])
        with self.assertRaises(Conflict):
            self.case.issue("A","stage")
