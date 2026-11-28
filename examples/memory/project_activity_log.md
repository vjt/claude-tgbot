---
name: Rolling 14-day activity log
description: Sliding window of meaningful events and decisions. Older entries fall off; anything that must survive gets promoted to an explicit typed memory.
type: project
---

**Purpose:** a coherent mid-term memory (the past ~2 weeks) that does not depend on compaction summaries. Anything that must survive longer goes into its own typed memory file (`user_*`, `feedback_*`, `project_*`, `reference_*`).

## Maintenance rules

1. **At session start** (or the first time this file is opened in a session), compare `currentDate` from the environment context with the `### YYYY-MM-DD` headings below and **delete every section more than 14 days old**, heading included.
2. **Append new entries** under today's heading; create it if missing. One line per bullet: `HH:MM what happened — why it matters (if non-obvious) — who (if relevant)`. Read the time with `date`, never estimate it.
3. **If an entry will matter beyond 14 days**, write it to a typed memory file instead, not here. The log is ephemera: the point is that it fades.
4. **Don't log every message.** Decisions, work shipped, people met, plans formed, surprises, incidents. Chat that changed nothing = skip.
5. **Size cap:** past ~15 KB even within 14 days, trim the oldest bullets. The log is meant to be read in full.

## Deep history

Older than the window: grep the session transcripts at `~/.claude/projects/<encoded-consumer-dir>/*.jsonl`. Claude Code does not delete them.

## Recent activity

<!-- `### YYYY-MM-DD` headings with bullets, for example:

### 2026-01-15
- 10:02 Bridge online for the first time.
- 16:40 Shipped the first page — commit abc1234.

End of example. -->
