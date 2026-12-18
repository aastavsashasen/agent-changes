"""Native panel protocol, checkout isolation and optional headless UI checks."""
import json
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
from repository import Repository
from panel import Panel, component
from server import Workspace
from tracker import ingest, transaction


class Viewer(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        folder = Path(temp.name)
        root = folder / "project"
        subprocess.run(["git", "init", "-qb", "main", str(root)], check=True)
        self.repo = repo = Repository(root)
        repo.output = folder / "private"
        repo.git("-c", "user.name=Test", "-c", "user.email=test@example.invalid",
                 "-c", "core.hooksPath=no-hooks", "-c", "commit.gpgsign=false",
                 "commit", "-qm", "Initial", "--allow-empty")
        with transaction(repo) as state:
            for id in "ABC":
                owner = "11111111-1111-1111-1111-111111111111" if id=="B" else id
                state["streams"][owner] = dict(title="Chat " + id, turn="1")
                (root / (id + ".py")).write_bytes(b"first\n")
                ingest(repo, state, owner, "1", {id + ".py": edits_for(None, "first\n")})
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
        for old in ("fetch(", "reviewKey", "BroadcastChannel", "repoView", "sessionStorage"):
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
        with patch("server.os.startfile", create=True) as launch, subprocess.Popen(
                ["node", str(Path(__file__).with_name("browser.cjs"))],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
            try:
                child.stdin.write(json.dumps(component()).encode() + b"\n")
                child.stdin.flush()
                for line in child.stdout:
                    request = json.loads(line)
                    self.assertIn(request["op"], ("list","refresh","prompt","file","native-review","preview","mark"))
                    result = panel.call("tools/call", dict(name="review_action", arguments=request))
                    child.stdin.write(json.dumps(result).encode() + b"\n")
                    child.stdin.flush()
                self.assertEqual(child.wait(timeout=10), 0)
            finally:
                if child.poll() is None:
                    child.kill()
            self.assertEqual([c.args[0] for c in launch.call_args_list], [
                f"codex://threads/{thread}?view=review&diffFilter=branch&path=lib%2Fextra.py"
                for thread in ("22222222-2222-2222-2222-222222222222",
                               "11111111-1111-1111-1111-111111111111")])
