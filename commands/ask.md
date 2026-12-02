---
description: Hand one task to another coding agent (codex, agy, grok, kimi, claude) and bring back its answer
argument-hint: '<agent[,fallback...]> <task>'
allowed-tools: Bash, Read, Write
---

Delegate a task with baton. Raw arguments: `$ARGUMENTS`

The first word is the agent, or a comma-separated fallback chain such as `claude,codex`.
The rest is the task.

1. Find the CLI: `baton` if it is on PATH, otherwise `python3 "${CLAUDE_PLUGIN_ROOT}/baton.py"`.
2. Turn the task into a self-contained brief: the other agent sees nothing of this conversation.
   Name the files or diff to look at and what to return. If the brief is longer than a few
   lines, write it to a temp file and pass it with `-f`.
3. Run `baton run <agent> --cwd "$PWD" ...` in `read` mode unless the task clearly asks the
   other agent to edit files (then `--mode edit`). Run it in the background if it may take
   more than a minute, and wait for it.
4. Report which agent answered, its answer, and anything you verified or doubt.
   On exit 75 or 78, explain the stderr banner to the user instead of retrying elsewhere.
