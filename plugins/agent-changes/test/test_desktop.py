"""Desktop protocol, migration and user-approved Git workflows on temporary repos."""
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "engine")]
from changes import Conflict, edits_for, view
from commit_agent import review_patch, packet
from desktop import dispatch
from panel import Panel, Runtime, URI, component
from recovery import recover
from repository import Repository
from review import parser
from server import Workspace
from tracker import ingest, transaction

YES = dict(approve=True, message="Update one line", reason="Isolated")
BASE = "alpha\none\ntwo\nthree\nbeta\n"


class Desktop(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        if "LOCALAPPDATA" in os.environ:
            self.addCleanup(os.environ.__setitem__, "LOCALAPPDATA", os.environ["LOCALAPPDATA"])
        else:
            self.addCleanup(os.environ.pop, "LOCALAPPDATA")
        os.environ["LOCALAPPDATA"] = str(self.root / "profiles")
        self.repo = self.create("project")
        self.path = self.repo.root / "shared.txt"
        self.path.write_bytes(BASE.encode())
        self.git = self.repo.git
        self.git("add", "shared.txt")
        self.git("commit", "-qm", "Initial")
        self.start = self.repo.head()
        self.workspace = Workspace(self.repo, None)
        with transaction(self.repo) as state:
            state["streams"] = {i: dict(title="Thread " + i, turn="edit") for i in "AB"}
            for owner, before, after in (("A", "alpha", "first"), ("B", "beta", "last")):
                self.path.write_bytes(self.path.read_bytes().replace(before.encode(), after.encode()))
                ingest(self.repo, state, owner, "edit", {"shared.txt": edits_for(BASE, BASE.replace(before, after))})
                offer = self.repo.publish(state["tasks"][owner], self.start, "edit")
                if owner == "A":
                    self.params = dict(id="A", revision=offer["review"])

    def create(self, name):
        root = self.root / name
        subprocess.run(["git", "init", "-qb", "main", str(root)], check=True)
        repo = Repository(root)
        for option, value in (("user.name", "Test"), ("user.email", "test@example.invalid"),
                              ("core.autocrlf", "false"), ("core.hooksPath", "no-hooks"),
                              ("commit.gpgsign", "false")):
            repo.git("config", option, value)
        repo.output.mkdir(parents=True)
        (repo.output / "enabled.json").write_text(json.dumps(dict(root=str(root), branch=repo.branch, receipts=False)))
        return repo

    def decide(self, action):
        send = self.workspace.action
        preview = send(dict(op="preview", **self.params))
        self.assertEqual(preview["paths"], ["shared.txt"])
        confirm = dict(op="confirm", token=preview["token"], **self.params)
        with patch("commit_agent.review_patch", side_effect=action):
            job = send(confirm)
            for _ in range(400):
                item = send(dict(op="job", **job))
                if item["status"] != "running":
                    break
                time.sleep(.05)
            self.assertNotEqual(item["status"], "running")
            with self.assertRaises(KeyError):
                send(confirm)
            return item

    def test_commit_preserves_another_chat_in_same_file(self):
        def verify(text, shared):
            self.assertIn("+first", text)
            self.assertNotIn("+last", text)
            self.assertIn("shared.txt", shared)
            return YES
        item = self.decide(verify)
        self.assertEqual(item["status"], "done", item)
        self.assertEqual(self.git("show", "HEAD:shared.txt").decode(), BASE.replace("alpha", "first"))
        self.assertIn(b"+last", self.git("diff", "--cached"))
        self.assertEqual(self.path.read_bytes(), self.git("show", ":shared.txt"))
        self.assertEqual([c["id"] for c in self.workspace.action(dict(op="refresh"))["chats"]], ["B"])

    def test_changed_while_running(self):
        def mutate(*args):
            self.path.write_bytes(b"changed\n")
            return YES
        self.assertEqual(self.decide(mutate)["status"], "failed")
        self.assertEqual(self.repo.head(), self.start)

    def test_agent_decline_and_invalid_messages(self):
        for answer in (dict(approve=False, reason="Needs review"), dict(approve=True, message="x\nx"), {}):
            self.assertEqual(self.decide(lambda *_: answer)["status"], "failed")
            self.assertEqual(self.repo.head(), self.start)

    def test_stale_conflict_and_cross_chat_rejection(self):
        send = self.workspace.action
        with self.assertRaises(Conflict):
            send(dict(op="preview", id="A", revision="wrong"))
        preview = send(dict(op="preview", **self.params))
        with self.assertRaises(Conflict):
            send(dict(op="confirm", id="B", revision=self.params["revision"], token=preview["token"]))
        with transaction(self.repo) as state:
            state["tasks"]["B"]["files"]["shared.txt"]["after"] = BASE.replace("alpha","overlap")
        with self.assertRaises(Conflict):
            send(dict(op="preview", **self.params))

    def test_large_file_includes_full_neighbor_and_discloses_omission(self):
        data = b"diff --git a/b b/b\n+" + b"x" * 330000 + b"\ndiff --git a/c b/c\n+keep\n"
        text, large = packet(data)
        self.assertEqual(large,["diff --git a/b b/b"])
        self.assertIn("SHA-256", text)
        self.assertIn("+keep", text)
        self.assertLess(len(text), 10000)

    def test_exact_agent_invocation(self):
        def fake(argv, **kw):
            self.assertIn("gpt-6.2-sol", argv)
            self.assertIn('model_reasoning_effort="high"', argv)
            self.assertIn("read-only", argv)
            self.assertNotIn("OPENAI_API_KEY", kw["env"])
            self.assertNotIn("patch bytes", argv)
            self.assertIn(b"patch bytes", kw["input"])
            Path(argv[argv.index("-o")+1]).write_text(json.dumps(YES))
            return subprocess.CompletedProcess(argv, 0)
        with patch("commit_agent.shutil.which", return_value="codex"), patch("commit_agent.subprocess.run", side_effect=fake):
            self.assertEqual(review_patch("patch bytes", {}), YES)

    def test_stop_tracks_silently_even_with_pending_changes(self):
        with transaction(self.repo) as state:
            task=state["tasks"]["A"]
            task.update(title="Old label", named=True)
        for turn in ("edit", "follow-up"):
            event = dict(hook_event_name="Stop", cwd=str(self.repo.root), session_id="A", turn_id=turn)
            with patch("desktop.json.load", return_value=event):
                self.assertEqual(dispatch(parser().parse_args(["hook"])), {})
        with transaction(self.repo) as state:
            self.assertEqual(state["tasks"]["A"]["title"], "Thread A")
            self.assertTrue(view(state["tasks"]["A"]))

    def test_recover_link_and_first_commit(self):
        repo = self.create("other")
        file = repo.root / "entry.py"
        file.write_bytes(b"first\n")
        repo.git("add",file.name)
        with transaction(repo) as state:
            with self.assertRaises(Conflict):
                recover(repo,state,"A","Thread A","edit",{file.name:"wrong"},[])
            digest = recover(repo,state,"A","Thread A","edit",
                             {file.name:repo.git("rev-parse",":"+file.name).decode().strip()},["First file"])
        with transaction(self.repo) as state:
            state["linked"]={repo.output.name:str(repo.root)}
        index=self.workspace.action(dict(op="list"))
        other=index["projects"][repo.output.name]
        self.assertEqual(other["chats"][0]["bullets"], ["First file"])
        self.assertEqual(self.workspace.action(dict(op="file",project=repo.output.name,id="A",
                                                   revision=digest,scope="base")), [file.name])
        with transaction(repo) as state:
            repo.publish(state["tasks"]["A"],state["head"],"later","First commit",digest)
        self.assertEqual(repo.git("show","HEAD:entry.py"), b"first\n")
        self.assertEqual(self.start,self.repo.head())

    def test_cached_panel_addresses_load_the_same_current_panel(self):
        panel = Panel()
        self.assertEqual(URI, "ui://agent-changes/review-v7.html")
        expected = component()
        for version in (5, 6, 7):
            uri = f"ui://agent-changes/review-v{version}.html"
            item, = panel.call("resources/read", {"uri": uri})["contents"]
            self.assertEqual(item["uri"], uri)
            self.assertEqual(item["text"], expected)
        for uri in (URI + "?other", URI + "/../secret", "ui://other/review-v7.html", ""):
            with self.assertRaises(LookupError):
                panel.call("resources/read", {"uri": uri})

    def test_refresh_defers_upgrade_for_commit_and_preview_in_linked_checkout(self):
        runtime = Runtime()
        runtime.panel.workspaces["root"] = self.workspace
        other = Workspace(self.repo, None)
        self.workspace.children["linked"] = other
        request = dict(name="review_action", arguments=dict(
            checkout="root", op="refresh", panelVersion=runtime.panel.version))
        with patch("panel.installed_version", return_value="next"), patch.object(runtime, "upgrade") as upgrade:
            other.agent.jobs["job"] = dict(status="running")
            response = runtime.call("tools/call", request)["_meta"]
            self.assertIn("updateNotice", response)
            self.assertNotIn("component", response)
            other.agent.jobs["job"] = dict(status="done", commit="saved")
            other.agent.pending["preview"] = (time.monotonic()+180, "A")
            self.assertIn("updateNotice", runtime.call("tools/call", request)["_meta"])
            upgrade.assert_not_called()
            other.action(dict(op="cancel-preview", token="preview"))
            self.assertFalse(other.agent.pending)
            runtime.call("tools/call", request)
            upgrade.assert_called_once()
            self.assertEqual(other.agent.jobs["job"]["commit"], "saved")

    def test_manual_refresh_replaces_installed_runtime_and_recovers_after_failed_install(self):
        # Exercise the same isolated launcher as the desktop, retaining its pipes.
        install = self.root / "installed"
        shutil.copytree(ROOT, install, ignore=shutil.ignore_patterns("__pycache__", "output"))
        command = json.loads((install / ".mcp.json").read_bytes())["mcpServers"]["agent-changes"]
        manifest = json.loads((install / "plugin.json").read_bytes())
        old = manifest["version"]
        current = "88.1.0"
        with subprocess.Popen([sys.executable, *command["args"]], cwd=self.repo.root,
                              env=dict(os.environ, PLUGIN_ROOT=str(install)),
                              stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
            def call(method, **params):
                process.stdin.write(json.dumps(dict(jsonrpc="2.0", id=1, method=method, params=params)).encode()+b"\n")
                process.stdin.flush()
                return json.loads(process.stdout.readline())["result"]

            def refresh(**kwargs):
                return call("tools/call", name="review_action",
                            arguments=dict(checkout=self.repo.output.name, op="refresh", **kwargs))["_meta"]

            try:
                self.assertEqual(call("initialize")["serverInfo"]["version"], old)
                self.assertEqual(refresh(panelVersion=old)["review"]["serviceVersion"], old)
                (install / "plugin.json").write_text(json.dumps(dict(manifest, version=current)))
                for name in ("reviewer/app.js", "reviewer/index.html"):
                    path = install / name
                    path.write_text(path.read_text(encoding="utf8").replace(old, current), encoding="utf8")
                engine = install / "engine/server.py"
                updated = engine.read_text(encoding="utf8").replace('else "Hooks"', 'else "Updated hooks"')
                engine.write_text("raise ImportError('incomplete update')", encoding="utf8")
                failed = refresh(panelVersion=old)
                self.assertIn("updateNotice", failed)
                self.assertEqual(failed["review"]["serviceVersion"], old)
                self.assertNotIn("component", failed)
                engine.write_text(updated, encoding="utf8")
                self.assertEqual(refresh()["review"]["mode"], "Hooks")
                result = refresh(panelVersion=old)
                self.assertEqual(result["review"]["mode"], "Updated hooks")
                self.assertEqual(result["review"]["serviceVersion"], current)
                self.assertIn("Agent Changes "+current, result["component"])
                self.assertEqual(call("resources/read", uri=URI)["contents"][0]["text"], result["component"])
                self.assertNotIn("component", refresh(panelVersion=current))
                self.assertEqual(process.poll(), None)
            finally:
                process.stdin.close()
                process.wait(timeout=10)

    def test_obsolete_navigation_actions_are_unavailable(self):
        self.workspace.action(dict(op="list"))
        for op in ("native-review", "review-target"):
            with self.assertRaises(Conflict):
                self.workspace.action(dict(op=op, path="shared.txt", scope="base", **self.params))
        self.assertFalse(self.workspace.agent.jobs)

    def test_global_and_thread_launch_without_arguments(self):
        panel = Panel()
        tools = panel.call("tools/list", {})["tools"]
        for name, kind in (("open_agent_changes", "thread"), ("agent_changes_home", "global")):
            meta = next(t["_meta"] for t in tools if t["name"] == name)
            self.assertEqual(meta["openai/ui"]["entrypoints"], [{"type": kind}])
            self.assertEqual(meta["ui"]["resourceUri"], URI)
            result = panel.call("tools/call", dict(name=name, arguments={}))
            self.assertEqual(result["_meta"]["ui"]["resourceUri"], URI)
        action = next(t for t in tools if t["name"] == "review_action")
        self.assertNotIn("thread", action["inputSchema"]["properties"])

    def test_opt_in_link_only_opens_exact_checkout(self):
        link="https://docs.example.invalid/agent-changes.html?open=panel"
        panel=Panel()
        (self.repo.output/"panel-link.txt").write_text(link)
        tools=panel.call("tools/list",{})["tools"]
        self.assertEqual(tools[-1]["_meta"]["openai/ui"]["entrypoints"],
                         [{"type":"deepLink","patterns":[link]}])
        def open_link(address):
            return panel.call("tools/call",dict(name="open_review_link",arguments={"url":address}))
        self.assertEqual(open_link(link)["_meta"]["focus"]["checkout"],self.repo.output.name)
        with self.assertRaises(KeyError):
            open_link(link+"&other=1")

    def test_stdio_panel_and_privacy(self):
        portable = json.loads((ROOT/"mcp.json").read_bytes())["mcpServers"]["agent-changes"]
        compat = json.loads((ROOT/".mcp.json").read_bytes())["mcpServers"]["agent-changes"]
        self.assertEqual(portable,dict(compat,type="stdio"))
        methods=[("initialize",{}),("tools/list",{}),("resources/read",dict(uri=URI)),
                 ("tools/call",dict(name="open_agent_changes",arguments={})),
                 ("tools/call",dict(name="review_action",arguments=dict(op="list",checkout=self.repo.output.name)))]
        lines=[json.dumps(dict(jsonrpc="2.0",method=m,params=p,id=i)) for i,(m,p) in enumerate(methods)]
        out=subprocess.run([sys.executable,*compat["args"]], input="\n".join(lines).encode(),
                           capture_output=True,check=True,cwd=self.repo.root,
                           env=dict(os.environ,PLUGIN_ROOT=str(ROOT)))
        results=[json.loads(line)["result"] for line in out.stdout.splitlines()]
        tools=results[1]["tools"]
        self.assertEqual(tools[0]["_meta"]["openai/ui"]["entrypoints"],[dict(type="thread")])
        self.assertEqual(tools[1]["_meta"]["ui"]["visibility"],["app"])
        html=results[2]["contents"][0]["text"]
        self.assertNotIn('src="/app.js"',html)
        self.assertNotIn("127.0.0.1",html)
        self.assertEqual(results[4]["content"],[])
        self.assertEqual(len(results[4]["_meta"]["review"]["chats"]),2)
