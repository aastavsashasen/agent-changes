"""Local JSON-RPC transport for the ChatGPT conversation panel. No HTTP listener."""
from __future__ import annotations

import importlib
import json
import os
from pathlib import Path
import runpy
import sqlite3
import sys
import time
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
# A running service can outlive the installed files and the panel it serves.
def installed_version():
    manifest = json.loads((ROOT / "plugin.json").read_bytes())
    if manifest["name"] != "agent-changes" or not isinstance(manifest["version"], str):
        raise ValueError("Invalid Agent Changes installation.")
    return manifest["version"]


SERVICE_VERSION = installed_version()
ENGINE = str(ROOT / "engine")
if sys.path[0:1] != [ENGINE]:
    sys.path.insert(0, ENGINE)
from desktop import source
from repository import Repository, discover, data_path
from server import Workspace

# Keep the advertised address stable across releases. A restored tab can
# request the exact address it saw before the plugin was updated.
URI = "ui://agent-changes/review-v7.html"
PANEL_URIS = frozenset({URI, "ui://agent-changes/review-v6.html", "ui://agent-changes/review-v5.html"})
RESOURCE = {"uri": URI, "name": "Agent Changes", "mimeType": "text/html;profile=mcp-app"}
EMPTY = dict(type="object", properties={}, additionalProperties=False)
TOOLS = [
    dict(name="open_agent_changes", title="Agent Changes",
         inputSchema=dict(EMPTY, properties={k: {"type":"string"} for k in ("checkout", "chat", "thread")}),
         description="Open the local chat changes panel for review.",
         annotations=dict(readOnlyHint=True, openWorldHint=False),
         _meta={"ui": {"resourceUri": URI}, "ui/resourceUri": URI,
                "openai/ui": {"entrypoints": [{"type": "thread"}]}}),
    dict(name="review_action", title="Agent Changes controls",
         description="Private review controls for the local panel only.",
         inputSchema=dict(type="object", required=["op"], additionalProperties=False,
                          properties={k: {"type": "string"} for k in
                                      ("op", "id", "revision", "project", "path", "scope", "token", "job", "checkout",
                                       "panelVersion")}
                          | {"context": {"type": "integer", "minimum": 0, "maximum": 100},
                             "start": {"type": "integer", "minimum": 1},
                             "count": {"type": "integer", "minimum": 1}}),
         _meta={"ui": {"visibility": ["app"]}}),
    dict(name="agent_changes_home", title="Agent Changes", inputSchema=EMPTY,
         description="Open Agent Changes from the ChatGPT sidebar.",
         annotations=dict(readOnlyHint=True, openWorldHint=False),
         _meta={"ui": {"resourceUri": URI, "visibility": ["app"]},
                "openai/ui": {"entrypoints": [{"type": "global"}]}}),
]


def panel_links():
    """Only claim an exact HTTPS launch link explicitly set by a local installation."""
    links = {}
    for key, root in choices().items():
        config = data_path(root, "").parent / key / "panel-link.txt"
        if not config.is_file():
            continue
        address = config.read_text(encoding="utf8").strip()
        url = urlsplit(address)
        if (url.scheme == "https" and url.hostname and "." in url.hostname
                and url.netloc == url.hostname and url.path.endswith("/agent-changes.html")
                and url.query == "open=panel" and not url.fragment and "*" not in address):
            links[address] = key
    return links


def panel_tools():
    urls = list(panel_links())
    if not urls:
        return TOOLS
    launcher = dict(TOOLS[0], name="open_review_link",
                    inputSchema=dict(EMPTY, properties={"url":{"type":"string"}}, required=["url"]),
                    _meta={"ui": {"resourceUri": URI, "visibility":["app"]},
                           "openai/ui": {"entrypoints":[{"type":"deepLink", "patterns":urls}]}})
    return [*TOOLS, launcher]


def component():
    folder = ROOT / "reviewer"
    html = (folder / "index.html").read_text(encoding="utf8")
    style = (folder / "style.css").read_text(encoding="utf8")
    js = (folder / "app.js").read_text(encoding="utf8")
    if (f'const panelVersion="{SERVICE_VERSION}";' not in js
            or f'Agent Changes {SERVICE_VERSION}"' not in html or 'id="acRoot"' not in html):
        raise ValueError("Incomplete Agent Changes installation.")
    html = html.replace('<link rel="stylesheet" href="/style.css">', '<style id="acStyle">' + style + "</style>")
    return html.replace('<script defer src="/app.js"></script>', "").replace(
        "</body>", '<script id="acScript">' + js + "</script></body>")


def choices():
    base = data_path(Path.home(), "").parent
    options = {}
    for flag in base.glob("*/enabled.json"):
        try:
            config = json.loads(flag.read_bytes())
            root = Path(config["root"])
            if data_path(root, config["branch"]) == flag.parent and root.is_dir():
                options[flag.parent.name] = root
        except (OSError, ValueError, KeyError, TypeError):
            continue
    return options


class Panel:
    def __init__(self):
        self.workspaces = {}
        # Keep the service and UI from the same installation until a manual refresh.
        self.version = SERVICE_VERSION
        self.html = component()

    def reviewing(self):
        for root in self.workspaces.values():
            for workspace in (root, *root.children.values()):
                agent = workspace.agent
                with agent.lock:
                    if (any(j["status"] == "running" for j in agent.jobs.values()) or
                            any(p[0] > time.monotonic() for p in agent.pending.values())):
                        return True
        return False

    def inherit(self, previous):
        # Keep other open tabs' snapshots and any final job responses they have
        # yet to collect. Never transfer an approval token or running thread.
        def restore(old):
            repo = Repository(old.repo.root)
            if repo.branch != old.repo.branch or repo.output != old.repo.output:
                raise ValueError("The checkout changed during the update.")
            current = Workspace(repo, old.home)
            current.child = getattr(old, "child", False)
            current.cache = old.cache
            current.state = getattr(old, "state", None)
            current.agent.jobs = old.agent.jobs.copy()
            current.children = {key: restore(child) for key, child in old.children.items()}
            return current
        self.workspaces = {key: restore(root) for key, root in previous.workspaces.items()}

    def action(self, request):
        if request["op"] == "projects":
            options = choices()
            try:
                default = discover(Path.cwd()).output.name
            except (OSError, ValueError):
                default = ""
            return dict(choices={k: p.name for k, p in options.items()}, refreshUpdates=True,
                        default=default if default in options else "",
                        focus=os.environ.get("CODEX_THREAD_ID", ""))
        key = request["checkout"]
        if key not in self.workspaces:
            repo = discover(choices()[key])
            if repo.output.name != key:
                raise ValueError("Branch changed. Reopen Agent Changes.")
            self.workspaces[key] = Workspace(repo, source(repo))
        return self.workspaces[key].action(request)

    def call(self, method, params):
        if method == "initialize":
            version = params.get("protocolVersion")
            return dict(protocolVersion=version if version in ("2025-03-26", "2025-06-18", "2025-11-25")
                        else "2025-11-25", capabilities=dict(tools={}, resources={}),
                        serverInfo=dict(name="agent-changes", title="Agent Changes", version=SERVICE_VERSION))
        if method == "ping":
            return {}
        if method == "tools/list":
            return dict(tools=panel_tools())
        if method == "resources/list":
            return dict(resources=[RESOURCE])
        if method == "resources/templates/list":
            return {"resourceTemplates": []}
        if method == "resources/read" and params.get("uri") in PANEL_URIS:
            return dict(contents=[dict(RESOURCE, uri=params["uri"], text=self.html)])
        if method == "tools/call":
            if params["name"] in ("open_agent_changes", "open_review_link", "agent_changes_home"):
                focus = params.get("arguments", {})
                if params["name"] == "open_review_link":
                    focus = dict(checkout=panel_links()[focus["url"]])
                return dict(content=[dict(type="text", text="Agent Changes")],
                            _meta={"ui": {"resourceUri": URI}, "focus": focus})
            if params["name"] == "review_action":
                try:
                    result = self.action(params["arguments"])
                    if params["arguments"]["op"] in ("list", "refresh"):
                        result = dict(result, serviceVersion=SERVICE_VERSION)
                    meta = {"review": result}
                    args = params["arguments"]
                    if args["op"] == "refresh" and args.get("panelVersion") not in (None, self.version):
                        # Only the installed component, never a file supplied by a checkout.
                        meta["component"] = self.html
                    return dict(content=[], _meta=meta)
                except (OSError, ValueError, KeyError, TypeError, sqlite3.Error) as error:
                    return dict(isError=True, content=[dict(type="text", text=str(error))])
        raise LookupError("Unsupported MCP method or resource")


class Runtime:
    """Keep the host connection open while switching the local implementation."""

    def __init__(self):
        self.panel = Panel()

    def call(self, method, params):
        args = params.get("arguments", {}) if method == "tools/call" else {}
        if not (params.get("name") == "review_action" and args.get("op") == "refresh"
                and args.get("panelVersion")):
            return self.panel.call(method, params)
        try:
            version = installed_version()
            if version == self.panel.version:
                return self.panel.call(method, params)
            if self.panel.reviewing():
                message = "AC update waiting. Refresh after the commit review or preview finishes."
            else:
                return self.upgrade(version, params)
        except Exception:
            message = "Could not load the installed update. Kept AC " + self.panel.version + ". Retry Refresh."
        response = self.panel.call(method, params)
        response.setdefault("_meta", {})["updateNotice"] = message
        return response

    def upgrade(self, version, params):
        # This isolated stdio process serializes requests. No commit worker is
        # active. Re-import only AC engine modules, leaving the old objects
        # untouched until the candidate can serve this checkout.
        def modules():
            return {name: module for name, module in list(sys.modules.items())
                    if os.path.dirname(getattr(module, "__file__", None) or "") == ENGINE}

        previous = modules()
        for name in previous:
            del sys.modules[name]
        try:
            importlib.invalidate_caches()
            candidate = runpy.run_path(str(ROOT / "panel.py"))["Panel"]()
            if candidate.version != version:
                raise ValueError("Installation changed during refresh.")
            candidate.inherit(self.panel)
            result = candidate.call("tools/call", params)
            if result.get("isError") or installed_version() != version:
                raise ValueError("New service could not refresh.")
        except BaseException:
            for name in modules():
                del sys.modules[name]
            sys.modules.update(previous)
            raise
        self.panel = candidate
        return result


def main():
    panel = Runtime()
    for line in sys.stdin.buffer:
        request = {}
        try:
            request = json.loads(line)
            if "id" not in request:
                continue
            response = {"result": panel.call(request["method"], request.get("params", {}))}
        except (ValueError, OSError, LookupError, TypeError) as error:
            response = {"error": {"code": -32601 if type(error) is LookupError else -32602,
                                  "message": str(error)}}
        packet = dict(response, jsonrpc="2.0", id=request.get("id") if isinstance(request, dict) else None)
        sys.stdout.buffer.write(json.dumps(packet).encode() + b"\n")
        sys.stdout.buffer.flush()


if __name__ == "__main__":
    main()
