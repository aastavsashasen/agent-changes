"""Native panel protocol, checkout isolation and optional headless UI checks."""
import json
import importlib.util
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "engine")]
from changes import edits_for
from inspection import syntax
from repository import Repository
from panel import Panel, component
from server import Workspace, groups
from tracker import ingest, transaction


class Viewer(unittest.TestCase):
    def make_repo(self, name):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name)
        root = folder / name
        subprocess.run(["git", "init", "-qb", "main", str(root)], check=True)
        repo = Repository(root)
        repo.output = folder / "private"
        repo.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "-c", "core.hooksPath=no-hooks", "-c", "commit.gpgsign=false",
                 "commit", "-qm", "Initial", "--allow-empty")
        return repo

    def setUp(self):
        self.repo = repo = self.make_repo("project")
        root = repo.root
        with transaction(repo) as state:
            original = "".join(f"line {n}\n" for n in range(1, 631))
            for id in "ABC":
                owner = "11111111-1111-1111-1111-111111111111" if id=="B" else id
                state["streams"][owner] = dict(title="Chat " + id, turn="1")
                before = original if id == "C" else "first\n"
                (root / (id + ".py")).write_bytes(before.encode())
                ingest(repo, state, owner, "1", {id + ".py": edits_for(None, before)})
            # An extra line in the first change shifts all subsequent line numbers.
            after = original.replace("line 27\n", "one\ntwo\n").replace("line 97\n", "three\n")
            (root / "C.py").write_bytes(after.encode())
            ingest(repo, state, "C", "2", {"C.py": edits_for(original, after)})
            (root / "lib").mkdir()
            (root / "lib/extra.py").write_bytes(b"new\nmore\n")
            (root / "A.py").write_bytes(b"second\n")
            ingest(repo, state, "A", "2", {"A.py": edits_for("first\n", "second\n"),
                                          "lib/extra.py": edits_for(None, "new\nmore\n")})
            repo.publish(state["tasks"]["A"],state["head"],"2")
        self.workspace = Workspace(repo, None)

    def test_viewer_isolation(self):
        w = self.workspace
        with self.assertRaises(ValueError):
            w.action({"op": "commit"})
        data = w.action({"op": "list"})
        self.assertEqual(len(data["chats"]), 3)
        a = next(c for c in data["chats"] if c["id"] == "A")
        info = dict(id="A", revision=a["revision"], scope="last")
        with self.assertRaises(KeyError):
            w.action(dict(info, op="file", path="../private"))
        with self.assertRaises(ValueError):
            w.action(dict(info, op="mark", revision="stale"))
        marked = w.action(dict(info, op="mark"))
        self.assertEqual(next(c for c in marked["chats"] if c["id"] == "A")["scopes"]["reviewed"], [])
        self.assertEqual(self.repo.git("diff","--cached","--name-only"),b"A.py\nlib/extra.py\n")

    def change_other_chat(self, text="updated\n"):
        (self.repo.root / "parallel.py").write_bytes(text.encode())
        with transaction(self.repo) as state:
            ingest(self.repo, state, "11111111-1111-1111-1111-111111111111", "3",
                   {"parallel.py": edits_for(None, text)})

    def test_checkpoint_does_not_reload_other_chats(self):
        w = self.workspace
        data = w.action({"op": "refresh"})
        a = next(c for c in data["chats"] if c["id"] == "A")
        self.change_other_chat()
        with patch("server.catalog", side_effect=AssertionError("Unexpected reload")):
            saved = w.action(dict(op="mark", id="A", revision=a["revision"]))
        def paths(snapshot):
            b = next(c for c in snapshot["chats"] if c["title"] == "Chat B")
            return {f["path"] for f in b["scopes"]["base"]}
        self.assertEqual(paths(saved), {"B.py"})
        self.assertEqual(paths(w.action({"op": "refresh"})), {"B.py", "parallel.py"})

    def test_context_in_changed_files_and_checkpoints(self):
        w = self.workspace
        data = w.action(dict(op="list"))
        rev = next(c["revision"] for c in data["chats"] if c["id"] == "C")
        ref = dict(id="C", revision=rev, scope="last", path="C.py")
        diff = w.action(dict(ref, op="file", context=5))
        self.assertEqual(diff["total"], 631)
        self.assertEqual([group[0][3] for group in diff["groups"]], [22, 93])
        self.assertNotIn("line 60\n", [line for group in diff["groups"] for op in group for line in op[4]])
        self.assertEqual(len(w.action(dict(ref, op="file", context=50))["groups"]), 1)
        self.assertIsInstance(w.action(dict(ref, op="file")), list)
        for invalid in [-1, 101, "5", True, 0.5]:
            with self.assertRaises(ValueError):
                w.action(dict(ref, op="file", context=invalid))
        w.action(dict(op="mark", id="C", revision=rev))
        (self.repo.root / "C.py").write_bytes(b"other chat\n")
        read = dict(ref, op="context", start=34, count=59)
        expected = [f"line {n}\n" for n in range(33, 92)]
        self.assertEqual(w.action(read), expected)
        self.assertEqual(w.action(dict(read, scope=rev)), expected)
        for override in (dict(start=0), dict(count=-1), dict(start=True), dict(count=599),
                         dict(path="../private"), dict(id="A"), dict(revision="stale"), dict(scope="reviewed")):
            with self.assertRaises((KeyError, ValueError)):
                w.action({**read, **override})

    def test_context_at_file_edges(self):
        for before, after in [(None, "new\n"), ("removed\n", None),
                              ("a\nb\n", "a\nb\nc\n"), ("a\nb\n", "b\n")]:
            data = groups(dict(before=before, after=after), 0)
            self.assertEqual(data["total"], len((after or "").splitlines()))
            self.assertEqual(len(data["groups"]), 1)
            for tag, _, old, _, new in data["groups"][0]:
                if tag == "equal":
                    self.assertEqual((old, new), ([], []))

    def test_syntax_plain_text_fallback(self):
        self.assertFalse(syntax("data.txt", "class Example:"))
        self.assertFalse(syntax("large.py", "return 0\n" * 35_000))
        self.assertFalse(syntax("compact.js", "let x=" + "1"*8193))
        with patch.dict(sys.modules, {"pygments.lexers": None}):
            self.assertFalse(syntax("missing.py", "class Example:"))

    @unittest.skipUnless(importlib.util.find_spec("pygments"), "Optional syntax colors need Pygments")
    def test_syntax_offsets_and_visible_lines(self):
        def tokens(name, text):
            return [(text[start:end], kind) for start, end, kind in syntax(name, text)[1]]
        self.assertIn(("return", "keyword"), tokens("main.ts", "function go(){return 1}"))
        self.assertIn(("42", "number"), tokens("data.json", '{"n":42}'))
        self.assertIn(("true", "keyword"), tokens("config.YML", "active: true"))
        self.assertIn(("42", "number"), tokens("config.yaml", "limit: 42"))
        self.assertIn(("call", "function"), tokens("app.py", 'a="\U0001f431"; call()'))
        old = '"""doc\r\nold text\r\nlast"""\r\n'
        new = old.replace("old", "new")
        result = groups(dict(before=old, after=new), 0, "app.py")
        self.assertEqual(result["colors"]["old"], {2: [[0, 8, "string"]]})
        self.assertEqual(result["colors"]["new"], result["colors"]["old"])
        self.assertEqual(result["groups"], groups(dict(before=old, after=new), 0)["groups"])
        moved = groups(dict(before="class A:\n", after="key: true\n", source="old.py"), 1, "new.yml")
        self.assertEqual(moved["colors"]["old"][1][-1][2], "type")
        self.assertEqual(moved["colors"]["new"][1][0][2], "key")

    def test_native_only(self):
        from contextlib import redirect_stderr
        import io
        from review import parser
        from desktop import dispatch
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            parser().parse_args(["serve"])
        with patch("desktop.discover", return_value=self.repo), patch("desktop.source", return_value=None), \
                patch("desktop.os.getenv", side_effect=lambda k,d=None: "B" if k=="CODEX_THREAD_ID" else os.environ.get(k,d)), \
                patch("socket.socket.bind") as listen:
            self.assertEqual(dispatch(parser().parse_args(["open","--if-changed"])), {"changed":False})
            target = dispatch(parser().parse_args(["--chat","A","open","--if-changed"]))
            self.assertEqual(target, dict(changed=True, chat="A", thread="B", checkout=self.repo.output.name))
            listen.assert_not_called()
        self.assertFalse((self.repo.output/"viewer.json").exists())
        for old in ("fetch(", "reviewKey", "BroadcastChannel", "repoView", "sessionStorage",
                    "ui/message", "openai/message", "codex://threads/", "sendFollowUpMessage"):
            self.assertNotIn(old, component())
        with self.assertRaises(ValueError):
            self.workspace.action({"op": "pending"})

    def test_prompt(self):
        from commit_agent import instruction
        w=self.workspace
        repo=self.repo
        data=w.action(dict(op="list"))
        a=next(c for c in data["chats"] if c["id"]=="A")
        info=w.action(dict(op="prompt",id="A",revision=a["revision"]))
        self.assertEqual(info["prompt"],instruction({})+(repo.output/(a["revision"]+".patch")).read_bytes().decode())
        self.assertFalse(w.agent.jobs)

    def test_browser(self):
        if not shutil.which("node") or subprocess.run(
                ["node", "-e", "require.resolve('playwright')"], capture_output=True).returncode:
            self.skipTest("Optional panel test needs Node, Playwright and Chromium")
        # Service the headless host over stdio using the real app-only action handler.
        panel = Panel()
        panel.workspaces["test"] = self.workspace
        sample = self.make_repo("colors")
        gap = "    # reveal this comment\n" * 15
        before = "class Old:\n" + gap + "    def before(self): pass\n"
        after = ("class Report:\n" + gap + "    @staticmethod\n    def show():\n"
                 '        return render("\U0001f431<img src=x>", 42)  # example\n')
        config = "settings:\n  enabled: true\n  limit: 8\n"
        with transaction(sample) as state:
            state["streams"]["demo"] = dict(title="Example", turn="1")
            (sample.root / "app.py").write_bytes(after.encode())
            (sample.root / "config.yaml").write_bytes(config.encode())
            ingest(sample, state, "demo", "1", {"app.py": edits_for(None, before)})
            ingest(sample, state, "demo", "2", {"app.py": edits_for(before, after),
                                               "config.yaml": edits_for(None, config)})
        panel.workspaces["colors"] = Workspace(sample, None)
        controls = self.make_repo("controls")
        original = "first\nmiddle\nlast\n"
        (controls.root / "common.txt").write_text(original)
        (controls.root / "old.txt").write_bytes(b"move\n")
        controls.git("add", ".")
        controls.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                     "-c", "core.hooksPath=no-hooks", "-c", "commit.gpgsign=false", "commit", "-qm", "Before")
        with transaction(controls) as state:
            for owner, before, after in (("owner","first","mine"), ("same","first","theirs"), ("other","last","separate")):
                state["streams"][owner] = dict(title=owner, turn="1")
                ingest(controls, state, owner, "1", {"common.txt": edits_for(original, original.replace(before,after))})
            (controls.root / "common.txt").write_text("mine\nmiddle\nseparate\n")
            (controls.root / "old.txt").rename(controls.root / "renamed.txt")
            ingest(controls, state, "owner", "1", {"old.txt": dict(edits_for("move\n","move\n"),move_path="renamed.txt")})
        panel.workspaces["controls"] = Workspace(controls, None)
        # Same chat and path in a second repository, with independent folds.
        other = self.make_repo("linked")
        with transaction(other) as state:
            state["streams"]["A"] = dict(title="Chat A", turn="1")
            (other.root / "A.py").write_bytes(b"linked file\n")
            ingest(other, state, "A", "1", {"A.py": edits_for(None, "linked file\n")})
        self.workspace.children["linked"] = Workspace(other, None)
        with transaction(self.repo) as state:
            state["linked"] = {"linked": str(other.root)}
        with patch("os.startfile", create=True) as launch, subprocess.Popen(
                ["node", str(Path(__file__).with_name("browser.cjs"))],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
            try:
                child.stdin.write(json.dumps(component()).encode() + b"\n")
                child.stdin.flush()
                parallel = "".join(f"parallel {n}\n" for n in range(1, 651))
                changed = revised = False
                for line in child.stdout:
                    request = json.loads(line)
                    self.assertIn(request["op"], ("list","refresh","prompt","file","context","preview","mark",
                                                  "mark-file","unmark-file","compare","cancel-preview"))
                    self.assertNotIn("thread", request)
                    if not changed and request["op"] == "context" and request["id"] == "C":
                        self.change_other_chat(parallel)
                        changed = True
                    # B's open snapshot stays stable until the user comes back.
                    if not revised and request.get("path") == "parallel.py":
                        after = parallel.replace("parallel 530\n", "revised 530\n")
                        (self.repo.root / "parallel.py").write_bytes(after.encode())
                        (self.repo.root / "ahead.py").write_bytes(b"first\n")
                        with transaction(self.repo) as state:
                            ingest(self.repo, state, request["id"], "4", {
                                "ahead.py": edits_for(None, "first\n"),
                                "parallel.py": edits_for(parallel, after)})
                        revised = True
                    result = panel.call("tools/call", dict(name="review_action", arguments=request))
                    child.stdin.write(json.dumps(result).encode() + b"\n")
                    child.stdin.flush()
                self.assertEqual(child.wait(timeout=10), 0)
                self.assertTrue(changed and revised)
            finally:
                if child.poll() is None:
                    child.kill()
            launch.assert_not_called()
