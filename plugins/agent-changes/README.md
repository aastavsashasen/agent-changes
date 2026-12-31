# Agent Changes desktop engine

The plugin assigns local Codex edits to their owning chat, stores separate
proposals and opens a review page in ChatGPT desktop.

The portable server declaration is in `mcp.json`. The Windows compatibility
loader also needs `.mcp.json`. Keep the same server name and arguments in both.

The app advertises `open_agent_changes` as a conversation tab and
`agent_changes_home` as a global sidebar app. Both accept empty arguments.
Only local project chats can discover these local tools. A fresh CLI listing
does not show which servers an already running ChatGPT desktop process loaded.
For compatible updates starting with 0.10.0, install the new package, then
press **Refresh** in the open panel. Only that click requests a version
change. It reads the local installation and never downloads code. If a
commit or its confirmation is pending, finish or cancel it before retrying.

When preparing an update, change the version in `plugin.json`, the panel
title and the `panelVersion` constant together. The isolated service checks
the installation, imports the new engine and verifies it can serve the
requested checkout before switching. The panel replaces its own controls
and listeners in the same frame. Other tabs keep their UI until refreshed.
Changes to the launcher, tool registration or the update protocol itself
may still require a fresh desktop session.

Keep the advertised panel address stable across releases. Older tabs and
cached tool descriptions can still request review-v5.html or review-v6.html.
Serve the current panel for these addresses and echo the requested URI.
If a tab fails after an upgrade, finish active work before quitting ChatGPT
from the system tray and reopening it. Closing one window may leave an old
server running.

**Open file** requires the host's experimental `openai/files` capability.
A click calls [`openai/files/open`](https://github.com/openai/mcp-extensions/blob/main/docs/spec.md#opening-local-files)
with the selected absolute path. This opens a file tab, where **Show changes**
may be available. The interface accepts no Git view or line range. Use
**Ctrl+Shift+G** on Windows for the separate repository review tab and select
the file there. Never send a chat message or navigate to a thread as a fallback.

For an optional private launch link, put the exact URL of your own guide
ending in `/agent-changes.html?open=panel` in `panel-link.txt` in the enabled
checkout's local review data directory. The host can offer to open this
single URL in an embedded panel. The guide should also work as a fallback
when the desktop app does not offer a handler. Do not include credentials.

```mermaid
flowchart LR
  A[Edit hook or local receipt] --> B[ingest records changed lines by chat]
  B --> C[issues checks overlaps and dependencies]
  C --> D[Viewer compares revisions]
  D --> E[Checkpoint records what was read]
  C --> F[stage saves exact proposal and combines disjoint lines]
  F --> G[Later approval verifies the patch using a temporary index]
```

Run the installed `main.py` with Python 3.10+ from the target checkout.
After [setup](../../README.md), use the selected interpreter and script as
the prefix for these commands. For example, in PowerShell with `$review`
set to the absolute script path, run `py -B $review status`.

| Command | Purpose |
| --- | --- |
| `sync` | List pending reviews and other pending paths |
| `open` | Return the checkout, chat and thread for the native panel. Add `--if-changed` to skip quiet chats |
| `link CHECKOUT` | Include another enabled checkout with a separate repository tab per shared chat ID |
| `name "Title"` | Fallback display title if the desktop title is unavailable |
| `prepare path ...` | Reserve paths for 15 minutes and identify shared files |
| `capture path ...`, `finish` | Record generator or shell edits immediately before and after the command |
| `finish --move old new` | Record a captured move before reformatting |
| `depends ID ...` | Set prerequisite chats. An empty list clears explicit prerequisites |
| `status`, `diff --scope base` | Check the owning chat's changes. Other scopes are reviewed and last |
| `mark ID` | Save a checkpoint of the current full revision |
| `stage` | Merge owned hunks and save a private patch. Repeat `--summary "Change"` for up to four revision-specific bullets |
| `commit --approved ID -m "Message"` | Verify the reviewed revision and commit only that patch |

Use `--chat ID` before `diff` or `status` for another review. The owning
Codex thread is selected with `CODEX_THREAD_ID`. Re-read paths after
reservation. Keep untracked generator output out of proposed changes. The
tracker cannot distinguish overlapping manual edits during a shell capture.
Inspect the actual patch before staging and after any coordination.

The hook source observes direct patch edits. Its shell hook records the session
and turn IDs, never shell text. Other editing tools may lack attribution.
Receipt mode depends on local logs and may need updates when formats change.
Use `enable --receipts --import-from PATH` only for a trusted previous store at
the same commit in the same checkout, before the first enable.

## Safety boundaries

- Use UTF-8 text up to 8 MB. Renames, line endings, binary files, symlinks,
  generated code and conflicting edits may need separate review. Unsupported
  files should never be silently included in a larger commit.
- For an unresolved text receipt inspect the original edit and peer proposals,
  then use `resolve path patchfile` only with verified unified hunks relative
  to HEAD, starting at the first @@ line. Verify the resulting proposal.
- The tracker checks direct Python imports and declared dependencies. It
  cannot infer every runtime or data dependency. Test independently.
- The CLI requires a later approval turn. The panel requires a separate
  confirmation for the exact staged digest. A checkpoint never authorizes
  a commit. The reviewer checks the working and staged content again. It uses
  Git plumbing (`commit-tree` and guarded `update-ref`) and does not invoke
  ordinary Git commit hooks. Run required checks separately. The tool never
  pushes or creates branches. Never use this workflow to skip required checks.
- The normal Git staging area remains shared. A plain Git commit can include
  other chats' files. Check your exact proposal and resulting commit.

The panel sends no Git command or model argument supplied by a page.
A one-use confirmation expires in three minutes. A read-only ephemeral
Codex process runs outside the checkout with shell, plugin and hook
features disabled. Only the local executor can advance the branch. A
changed patch or peer, a pending reservation, missing agent access, or an
invalid decision stops the operation. For patches above 300,000 bytes,
the dialog lists any large files sent as excerpts. Git always verifies
the complete proposal. Oversized remaining input and binaries need
separate review. In a chat spanning repositories, make one
explicit decision per repository.

Use `engine/recovery.py` only for operator-verified historical imports.
Check the original successful edit or generator output, the Git object
IDs, and the staging record first. Recovery updates only the private
database and patch files. Never infer authorship solely from a mention.

Code lives in `engine/`, the interface in `reviewer/`, and disposable
tests in `test/`. Run `py -B -m unittest discover -s test -v` here.
