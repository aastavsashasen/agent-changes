"""Index operations for one approved change set in the shared checkout."""
from __future__ import annotations

from contextlib import contextmanager
import os
import hashlib
from pathlib import Path
import shutil
import subprocess
import tempfile

from changes import Conflict, merge, revision, view


class Repository:
    def __init__(self, root):
        self.root = Path(root).resolve()
        self.branch = self.git("symbolic-ref", "-q", "HEAD").decode().strip()
        self.output = data_path(self.root, self.branch)

    def git(self, *args, data=None, index=None, check=True):
        env = dict(os.environ, GIT_OPTIONAL_LOCKS="0", GIT_LITERAL_PATHSPECS="1")
        for key in ("GIT_INDEX_FILE", "GIT_DIR", "GIT_WORK_TREE"):
            env.pop(key, None)
        if index:
            env["GIT_INDEX_FILE"] = str(index)
        proc = subprocess.run(["git", *args], cwd=self.root, env=env, input=data,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        if proc.returncode and (check or proc.returncode != 1):
            raise Conflict(proc.stderr.decode("utf8", "replace").strip() or f"git {args[0]} failed")
        return proc.stdout

    def head(self):
        head = self.git("rev-parse", "--quiet", "--verify", "HEAD", check=False)
        if head:
            return head.decode().strip()
        if self.git("for-each-ref", "--format=%(refname)", self.branch).strip():
            raise Conflict("Invalid HEAD")
        # A named branch without a first commit is compared to Git's empty tree.
        return self.git("mktree", data=b"").decode().strip()

    def relative(self, raw):
        value = Path(str(raw).removeprefix("\\\\?\\"))
        try:
            full = self.root / value
            path = full.resolve().relative_to(self.root)
        except (OSError, ValueError):
            return None
        if not path.parts or full.is_symlink() or full.absolute() != full.resolve() or any(
            p.lower() in {".git", "output", ".env", "node_modules", "__pycache__"}
            or p.lower().startswith(".env.") for p in path.parts
        ):
            return None
        return path.as_posix()

    def ignored(self, paths):
        if not paths:
            return set()
        result = self.git("--no-literal-pathspecs", "check-ignore", "-z", "--stdin",
                          data=("\0".join(paths) + "\0").encode(), check=False)
        return set(result.decode().split("\0")) - {""}

    def disk(self, name):
        path = self.root / name
        if not path.exists():
            return None
        if not path.is_file() or path.is_symlink() or path.stat().st_size > 8_000_000:
            raise Conflict("Unsupported file type or size above 8 MB")
        return self.decode(path.read_bytes())

    @staticmethod
    def decode(data):
        if b"\0" in data:
            raise Conflict("Binary file needs separate review")
        try:
            return data.decode("utf8").replace("\r\n", "\n")
        except UnicodeDecodeError as exc:
            raise Conflict("Expected UTF-8 text") from exc

    def contents(self, ref, paths):
        if not paths:
            return {}
        if any("\n" in p or "\r" in p for p in paths):
            raise Conflict("Unsupported filename")
        queries = "".join(f"{ref}:{name}\n" for name in paths).encode()
        output = self.git("cat-file", "--batch", data=queries)
        records = {}
        pos = 0
        for name in paths:
            end = output.index(b"\n", pos)
            fields = output[pos:end].split()
            pos = end + 1
            if fields[-1] == b"missing":
                records[name] = None
                continue
            if len(fields) != 3 or fields[1] != b"blob":
                raise Conflict(f"Unsupported Git entry for {name}")
            size = int(fields[2])
            records[name] = self.decode(output[pos:pos + size])
            pos += size + 1
        return records

    def write_entries(self, index, updates):
        entries = self.git("ls-files", "-s", "-z", "--", *updates, index=index)
        modes = {}
        for entry in entries.split(b"\0"):
            if entry:
                meta, path = entry.split(b"\t", 1)
                mode, _, stage = meta.split()
                if stage != b"0" or mode not in (b"100644", b"100755"):
                    raise Conflict("Resolve unmerged or special files separately")
                modes[path.decode()] = mode.decode()
        records = []
        for name, content in updates.items():
            mode, oid = "0", "0" * 40
            if content is not None:
                mode = modes.get(name, "100644")
                oid = self.git("hash-object", "-w", "--stdin", data=content.encode()).decode().strip()
            records.append(f"{mode} {oid}\t{name}\0")
        self.git("update-index", "-z", "--index-info", index=index, data="".join(records).encode())

    @contextmanager
    def index_lock(self):
        index = self.root / self.git("rev-parse", "--git-path", "index").decode().strip()
        lock = index.with_name(index.name + ".lock")
        with lock.open("xb"):
            pass
        identity = lock.stat()
        try:
            yield index, lock
        finally:
            if lock.exists() and os.path.samestat(lock.stat(), identity):
                lock.unlink(missing_ok=True)

    @staticmethod
    def origin(task, path):
        source = next((src for src, dst in task["moves"].items() if dst == path), path)
        return task["files"][source]["base"]

    def staged(self, task):
        """A previous offer can become stale if the user edits the index directly."""
        if revision(task) not in task["offers"]:
            return False
        try:
            index = self.contents("", list(task["staged"]))
            return all(merge(self.origin(task, p), after, index[p]) == index[p]
                       for p, after in task["staged"].items())
        except Conflict:
            return False

    def check_branch(self, expected):
        if self.git("symbolic-ref", "-q", "HEAD").decode().strip() != self.branch or self.head() != expected:
            raise Conflict("The branch has moved. Refresh the review first.")
        for marker in ["MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "rebase-merge", "rebase-apply"]:
            if (self.root / self.git("rev-parse", "--git-path", marker).decode().strip()).exists():
                raise Conflict(f"Finish the active Git operation ({marker}) first")

    def publish(self, task, head, turn, message=None, approved=None, *, confirmed_in_ui=False):
        """Stage via atomic index replacement, or advance the current branch conditionally."""
        digest = revision(task)
        commit = message is not None
        if commit:
            if not approved or approved != digest or approved not in task["offers"]:
                raise Conflict("Stage and review the current revision before approving it")
            if not confirmed_in_ui and (not turn or task["offers"][approved] == turn):
                raise Conflict("Commit requires approval in a later user turn")
        paths = [p for p, rec in task["files"].items()
                 if rec["base"] != rec["after"] or p in task["staged"]]
        if not paths or (commit and not view(task)):
            raise Conflict("No pending edits")
        if any(self.relative(p) != p for p in paths) or self.ignored(paths):
            raise Conflict("Review includes a protected or ignored file")
        with self.index_lock() as (shared, lock), tempfile.TemporaryDirectory(dir=self.output) as work:
            self.check_branch(head)
            if self.git("ls-files", "-u"):
                raise Conflict("Resolve the unmerged index first")
            index = self.contents("", paths)
            proposal, combined = {}, {}
            # A pure move carries the existing staged content to its new path.
            # The private proposal contains only the move, so peer edits stay staged.
            carried = {}
            for source, target in task["moves"].items():
                old = task["files"][source]["base"]
                if target not in task["staged"] and old is not None and index[source] != old:
                    if index[target] is not None or index[source] is None:
                        raise Conflict("Cannot relocate an ambiguous staged file")
                    carried[target] = merge(old, task["files"][target]["after"], index[source])
                    index[source] = old
            for path in paths:
                rec = task["files"][path]
                base, after = rec["base"], rec["after"]
                previous = task["staged"].get(path, base)
                try:
                    if index[path] == base and not commit:
                        previous = base
                    projected = carried[path] if path in carried else merge(previous, after, index[path])
                    disk = self.disk(path)
                    origin = self.origin(task, path)
                    if merge(origin, after, disk) != disk:
                        raise Conflict("Latest edit missing from disk")
                    if commit and projected != index[path]:
                        raise Conflict("Approved edit missing from the shared index")
                    if merge(origin, after, projected) != projected:
                        if commit:
                            raise Conflict("Approved edit missing from the shared index")
                        # A manual unstage can leave just a peer's unrelated lines.
                        projected = merge(origin, after, projected)
                except Conflict as exc:
                    raise Conflict(f"{path}: {exc}") from exc
                proposal[path], combined[path] = after, projected
            private = Path(work) / "proposal"
            self.git("read-tree", head, index=private)
            self.write_entries(private, proposal)
            snapshot = self.git("diff", "--cached", "--binary", "--no-ext-diff", "--no-textconv", head, index=private)
            if self.contents(head, paths) != {p: task["files"][p]["base"] for p in paths}:
                raise Conflict("Review base changed")
            patch = self.output / (digest + ".patch")
            if not commit:
                patch.write_bytes(snapshot)
                updated = Path(work) / "shared"
                if shared.exists():
                    shutil.copyfile(shared, updated)
                else:
                    self.git("read-tree", head, index=updated)
                self.write_entries(updated, combined)
                if self.git("ls-files", "--unmerged", index=updated):
                    raise Conflict("Staging produced unresolved entries")
                if head != self.head():
                    raise Conflict("HEAD moved during staging")
                shutil.copyfile(updated, lock)
                os.replace(lock, shared)
                task["staged"] = {p: value for p, value in proposal.items() if value != task["files"][p]["base"]}
                task["offers"] = {digest: turn}
                return {"review": digest, "patch": str(patch)}
            if not snapshot or snapshot != patch.read_bytes():
                raise Conflict("The exact approved Git patch has changed")
            tree = self.git("write-tree", index=private).strip().decode()
            initial = self.git("cat-file", "-t", head).strip() == b"tree"
            parents = [] if initial else ["-p", head]
            oid = self.git("commit-tree", tree, *parents, "-F", "-", data=message.encode()).strip().decode()
            if self.git("diff", "--binary", "--no-ext-diff", "--no-textconv", head, oid) != snapshot:
                raise Conflict("Proposed commit differs from the approved patch")
            self.check_branch(head)
            self.git("update-ref", "-m", "Agent Changes review", self.branch, oid,
                     "0" * len(head) if initial else head)
            return {"commit": oid, "review": digest}


def data_path(root, branch):
    base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / ".local" / "share")
    key = hashlib.sha256((os.path.normcase(str(root)) + "\0" + branch).encode()).hexdigest()[:32]
    return base / "AgentChanges" / "reviews" / key


def discover(cwd):
    result = subprocess.run(["git", "-C", str(cwd), "rev-parse", "--show-toplevel"],
                            capture_output=True)
    if result.returncode:
        raise Conflict("Choose a local Git checkout with a commit and a named branch")
    return Repository(result.stdout.decode().strip())
