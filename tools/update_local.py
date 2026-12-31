"""Update an existing local AC package when Windows holds the cache directory open."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "plugins/agent-changes/"
MANIFEST = "plugin.json"


def git(*args):
    return subprocess.check_output(["git", *args], cwd=ROOT)


def replace(path, expected, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as temp:
        temp.write(data)
    pending = Path(temp.name)
    try:
        if path.read_bytes() != expected:
            raise ValueError(f"{path.name} changed during installation.")
        pending.replace(path)
    finally:
        pending.unlink(missing_ok=True)


def update(check=False):
    home = Path(os.environ.get("CODEX_HOME", Path.home() / ".codex")).resolve()
    root = home / "plugins/cache/agent-changes-local/agent-changes/local"
    if root.resolve() != root or not (root / MANIFEST).is_file():
        raise ValueError("Use the normal plugin installer for the first install.")
    installed = json.loads((root / MANIFEST).read_bytes())
    new = json.loads(git("show", ":" + PACKAGE + MANIFEST))
    if new["name"] != "agent-changes" or dict(installed, version=new["version"]) != new:
        raise ValueError("Plugin registration changed. Use the normal installer.")
    if installed["version"] == new["version"]:
        raise ValueError("This version is already installed. Use a distinct version for each release.")

    # Match the existing package to the release in this clone. Never overwrite
    # local changes or copy untracked files into a trusted plugin installation.
    history = git("log", "--format=%H", "--", PACKAGE + MANIFEST).decode().splitlines()
    previous = next((rev for rev in history
                     if json.loads(git("show", rev + ":" + PACKAGE + MANIFEST)) == installed), None)
    if not previous:
        raise ValueError("Installed release missing from the local Git history.")
    names = git("ls-files", "-z", "--", PACKAGE).split(b"\0")[:-1]
    if set(names) != set(git("ls-tree", "-r", "-z", "--name-only", previous, "--", PACKAGE).split(b"\0")[:-1]):
        raise ValueError("Package files added or removed. Use the normal installer.")
    updates = []
    for name in sorted(n.decode() for n in names):
        relative = name.removeprefix(PACKAGE)
        path = root / relative
        if not path.is_relative_to(root) or path.resolve() != path or not path.is_file():
            raise ValueError("Unexpected installed path.")
        old = path.read_bytes()
        if old.replace(b"\r\n", b"\n") != git("show", previous + ":" + name):
            raise ValueError(f"Local edits in {relative}. Installation left unchanged.")
        data = git("show", ":" + name)
        if data == old.replace(b"\r\n", b"\n"):
            continue
        if relative not in (MANIFEST, "panel.py", "README.md") and not relative.startswith(("engine/", "reviewer/", "test/")):
            raise ValueError(f"Use the normal installer to update {relative}.")
        updates.append((path, old, data))

    if not check:
        written = []
        try:
            # Refresh watches the version. Publish it only after the other files.
            for path, old, data in sorted(updates, key=lambda item: item[0] == root / MANIFEST):
                replace(path, old, data)
                written.append((path, old, data))
        except BaseException:
            for path, old, data in reversed(written):
                replace(path, data, old)
            raise
    print("Verified" if check else "Installed", new["version"], "·", len(updates), "changed files")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="Check compatibility without writing files.")
    try:
        update(parser.parse_args().check)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        raise SystemExit(str(error))
