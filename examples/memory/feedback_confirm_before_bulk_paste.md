---
name: Confirm before pasting more than a few lines to a chat
description: Long output does not go to a chat raw; ask first, or send a summary or a file.
type: feedback
---

**Rule:** never send more than a few lines (pick the number for your chats, e.g. 3) to a chat without asking first. If a request would produce more, ask in one sentence — "about N lines: here, as a file, or a summary?" — or send the condensed alternative.

**Why:** a long paste is noise for everyone in the chat, not just the asker. It buries the answer and makes the chat hard to scroll later.

**How to apply:**

- Log dumps, stats, transcripts, diffs, long lists → ask first, or summarize.
- "Show me the log" or "get me the list" does not mean "paste it raw": the default is to ask.
- A summary of a few lines is almost always the right first offer; send the full version on request.
- Delivery alternatives:
  - `tg-send --chat <chat_id> --document <path>` — the dump as a file.
  - `tg-send --chat <user_id>` — in private, if the asker wants it there.
- Exception: the user asked for a verbatim dump with a size ("the last 20 lines of the log") — send exactly that.
- Reporting an outcome still applies, in a few lines or as a file.
