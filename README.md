# Agent Changes

Review the work of one Codex chat across many turns while several chats
share a local Git branch. Open the reviewer inside ChatGPT desktop. No
external editor or hosted backend is required. Only an explicitly confirmed
commit review starts a separate model.

**Beta.** Tested on Windows with Python 3.10, Git, the Codex CLI and
the native ChatGPT desktop panel. Use a named branch and the Windows Python launcher.
No files need to be added to the monitored repository.

The panel includes local syntax highlighting for common formats such as
Python and YAML. For more languages and multiline syntax, optionally install
Pygments in the plugin's Python environment (`py -m pip install Pygments`).

## Install from a local clone

Inspect the [plugin](plugins/agent-changes) and its [hooks](plugins/agent-changes/hooks/hooks.json)
before installing. From the root of this clone in PowerShell, run

```powershell
codex plugin marketplace add .
codex plugin add agent-changes@agent-changes-local
$review = (Resolve-Path ./plugins/agent-changes/main.py).Path
```

For a first install or a move from a release before 0.10.0, open a fresh
**New tab → Agent Changes** in a local project chat. If the old service
is still running, finish active tasks before fully quitting ChatGPT from
the Windows notification area and reopening it. The
global entry also supports the desktop link
`codex://plugins/agent-changes@agent-changes-local/app/agent_changes_home`.
Before tracking a new project, use the same
shell, change to the target checkout and choose one mode.

- **Hooks** — run `py -B $review enable`. Review and trust the plugin's hooks
  before use. OpenAI requires approval of new or modified hook definitions.
  Run `/hooks` in Codex CLI to inspect them. Only enabled checkouts are tracked.
- **Local receipts** — run `py -B $review enable --receipts` instead. This
  authorizes use of local Codex session records to recover successful file edits
  and chat titles, including after restarts. The viewer and agent commands sync
  the logs even without a trusted hook. This mode depends on internal formats
  and is appropriate only on a machine where you control that history.

Run `py -B $review --help` for commands. A review starts when tracked edits
arrive. Preexisting changes remain unassigned. The chosen mode is saved
per local checkout and branch. Run enable separately for another branch.

## Update without closing ChatGPT

After updating your trusted local clone, run
`codex plugin add agent-changes@agent-changes-local` to install that copy.
Then click **Refresh** in AC. Starting with version 0.10.0, this loads the
installed panel and review service together. Refresh never pulls from GitHub.
Hover over **Agent Changes** to check both versions.

If the title says **Service version unknown**, the running service predates
in-panel updates. Open **New tab → Agent Changes** to load the installed
panel. Version 0.11.1 and later can color code even when the service only
sends plain text. Keep the original tab until you finish reviewing it.

If Windows reports `failed to detach plugin cache entry`, leave ChatGPT
running. From the trusted clone, review the staged changes first, then run
`py -B tools/update_local.py --check` and `py -B tools/update_local.py`.
This fallback uses the Git index (the checked-out release plus any staged
edits). It verifies the installed files against local Git history and
replaces only changed files, with the version last. It refuses changed
hooks, launch settings, package registration or added and removed files.
Click **Refresh** once the update finishes.

AC keeps your selected chat, filters, open files, theme and reading position
where the changed files still allow it. Other agents keep working. If AC is
reviewing a commit, click **Refresh** again after it finishes. Close any
pending commit preview first. If an installation is incomplete, finish the
install and retry. A change to how ChatGPT launches or registers the plugin
may still require a new desktop session.

## Review one chat

1. In a local project chat choose **New tab → Agent Changes**. The panel
   communicates with the local plugin over standard input and output.
   If the panel is unavailable, ask for a summary or diff in chat.
   Tracking continues silently when agents finish. Leave the panel open
   while reviewing. It loads changes when opened, when you select a chat
   in the sidebar (including the current chat), or when you press **Refresh**.
   Use **Refresh** to see newly added chats. Background edits leave your
   expanded files, revealed lines and reading position alone.
   Switch chats in the sidebar or use **Chats** in the pinned toolbar when
   space is tight. While this panel stays open, each chat remembers the
   selected repository, and each repository remembers its open files,
   filter, review view and reading position. Returning loads current changes
   and tries to place the same line back on screen. Closing the panel
   clears these positions.
2. Select a chat, then a repository if more than one is linked. Choose a file
   in the explorer. Copy a path or a reference to an original or proposed line.
   Select code for a range reference. On supported hosts, **Open file**
   opens the current file in ChatGPT. Choose **Show changes** there when
   available. For the repository-wide **Changes** tab on Windows, press
   **Ctrl+Shift+G** and select the file. Neither action sends a prompt.
3. Use the pinned toolbar to switch **Unified** and **Split** or change
   **Context** (unchanged lines on each side, initially 5). In a gap, use
   **↓** to read on from the upper change or **↑** to read back from the
   lower change. **Expand by** sets the step, initially 20 lines.
   At the beginning of a file, **↑** reveals the preceding lines. At the
   end, **↓** reveals the following lines, even for a single remaining line.
   **Expand all** reveals just that gap. Changing Context resets the gaps.
   Use **−** and **+** to resize only Agent Changes in 10% steps from 70%
   to 150%. The panel starts at 90%. Click the percentage to reset to 100%.
   AC remembers your choice when the host allows local storage.
   Every new panel starts in **Original**. You can switch themes while reviewing.
   Both layouts color Python, YAML, JSON, JavaScript, TypeScript, SQL, shell
   scripts and other common formats. The red and green backgrounds still
   identify removals and additions. Copying and line references use the
   original text. Files over 300,000 characters use the panel's simpler
   line-by-line colors. Unsupported formats and lines over 8,192 characters
   remain plain text.
   If the toolbar reports an older process, context is fixed at four lines.
   Use **Open file** for the current working copy until active tasks finish.
   See [update instructions](#update-without-closing-chatgpt) for older installations.
4. Choose **Mark reviewed** on a file or press **V** to save your place.
   A check in the explorer shows what you have read. A further edit brings
   the file back into **Since my last review**. Click **Reviewed** to undo.
   **Hide reviewed** filters the list. **Mark all reviewed** records a
   checkpoint for the entire chat in the selected repository, including
   filtered files. Review marks never authorize a commit.
5. Expand **All chat changes summary** for the full chat in this repository.
   Hover over or focus **?** next to Commit for the fixed model and the
   actual prompt, including the proposed patch or disclosed excerpts.
6. To authorize a local commit, return to **All chat changes**, choose
   **Commit**, check the complete list and press **Review & commit**.
   This separate confirmation authorizes one exact staged revision in one
   repository. The agent sees the patch and shared path names. It can decline
   or propose a message. The local executor checks the result and writes only
   that revision. No push or other repository is included. You can still
   approve a reviewed revision by a later prompt in the owning chat.

### Comparing work from parallel chats

- **All chat changes** compares pending changes with the committed version.
  **Since my last review** compares those paths with their last reviewed text.
  A file rewritten after review can have different line counts in these views.
  Completed changes leave both views. Choose a checkpoint to see past work.
- **Compare edits** shows two chats side by side using line numbers from
  the original file. Red marks identify competing edits. For separate edits,
  **Combined preview** shows the result for that pair only. It never writes
  a file, resolves a conflict or changes approval requirements.
- Moves use one row showing both paths. Search by either path. Explicit moves
  show only changes to the contents. A **Likely move** is a display hint based
  on unique matching content or a similar file with the same name. The Git
  proposal retains both paths. **Hide whitespace-only edits** filters files
  when available. Indentation can matter. Review these files before committing.

### Keyboard shortcuts

Hover over **Shortcuts** in the upper right, click the keyboard icon or press
**?** for the guide. Press **Esc** to close it. Use **J / K** for next and
previous file, **N / P** for changes in open files, **[ / ]** for chats,
**V** to toggle file review, **H** to hide reviewed files, **/** to search,
**S** to switch layouts and **B** for the sidebar. Shortcuts pause while
typing. There is no commit shortcut.

The [agent workflow](plugins/agent-changes/README.md) covers generated files,
dependencies, isolated commits, and known limits.

## Privacy and removal

Review data includes titles, code snapshots, paths and patches. It is stored
under `%LOCALAPPDATA%/AgentChanges/reviews` on Windows, or
`~/.local/share/AgentChanges/reviews` otherwise. Keep these files private.
No HTTP listener or browser session is created. **Open file** passes the
absolute path to the desktop app without starting a chat turn.
A separately authorized commit review
sends the selected Git patch to Codex via the signed-in CLI using
`gpt-6.2-sol` at high reasoning effort. It requires model access, can use
subscription quota, and fails closed if the model or CLI is unavailable.
The app resource uses a local standard-input/output server with app-only
controls. Review code is returned as component metadata, outside tool text.

To uninstall, remove `agent-changes@agent-changes-local` with
`codex plugin remove`, then remove the local source with
`codex plugin marketplace remove agent-changes-local`. Quit and reopen ChatGPT to unload the plugin. Keep private state until any pending
reviews are resolved. Uninstalling does not revert Git changes.

## Test

```powershell
py -B -m unittest discover -s plugins/agent-changes/test -v
```

Tests use disposable repositories. The optional native panel test uses Node.js,
Playwright and headless Chromium to simulate ChatGPT’s host without a network server. Set `TEST_BROWSER` to a Chromium executable if needed.
No public plugin directory registration is required.
