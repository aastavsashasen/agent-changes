---
name: agent-changes
description: Review cumulative local changes by Codex chat. Open Agent Changes in the native ChatGPT desktop panel, compare revisions, check conflicts and protect shared Git work.
---

Use the current local Git checkout as the working directory. Resolve the bundled
`../../main.py` relative to this skill directory. Run with `py -B` on Windows
or `python3 -B` on macOS and Linux.

On every local response in an enabled project run `main.py open --if-changed`
immediately before finishing, even if the changes are from earlier turns.
For "open agent changes" or "review this chat", run `main.py open` instead.
If the result includes a checkout, invoke the open_agent_changes panel tool.
Pass only the returned `checkout`, `chat` and `thread` fields. The thread
hosts the panel even when reviewing another chat. Never start a web server
or launch an external editor. If the native tool is unavailable, use `main.py status` or `main.py diff` and show the relevant
excerpts inline. Avoid exposing other chats' code in the reply.

File clicks use the desktop file control only. Never send a message,
start a model, or open a thread link on behalf of a navigation click.

Only when the user explicitly asks in chat to open native Changes, handle any pending automatic
panel open. Then call open_in_codex with target type review, the exact
Git-relative path and the requested Git view. Omit threadId. Never choose
a conversation from a review owner or a cached tab. Check the checkout
before opening. For working changes without an explicit view, use Git
status to choose staged or unstaged. Keep the native review in front.
Report a queued request as queued. The host controls file focus.

Enable tracking only for an intended checkout with `enable`. Default mode
uses trusted edit hooks. Optional `enable --receipts` reads local Codex logs
instead and requires the user's consent to local history access.

Use `sync` and `prepare PATH ...` for active reviews and short edit reservations.
For generated edits, use `capture PATH ...` before and `finish` after, including
`finish --move OLD NEW` for a file move. Check `status` and the actual diff.
Use `depends ID ...` for manual prerequisites. Do not claim ambiguous changes.
Use `stage --summary "First change" --summary "Second change"` only when
authorized by the project's review workflow. Summarize all pending work
in this chat and checkout. Use the real chat title. Verify the
returned patch. A checkpoint is never approval. Commit only after explicit
later user approval of the exact revision using `commit --approved FULL_ID -m MESSAGE`.
Preserve other staged changes. Respect local Git checks. Never push implicitly.
