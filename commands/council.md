---
description: Ask every installed agent the same question in parallel, then compare their answers
argument-hint: '<question>'
allowed-tools: Bash, Read, Write
---

Run a council with baton. The question: `$ARGUMENTS`

1. Find the CLI: `baton` if it is on PATH, otherwise `python3 "${CLAUDE_PLUGIN_ROOT}/baton.py"`.
2. Run `baton agents` and pick the installed agents other than yourself (for example
   `codex,agy`), plus `claude` if a fresh Claude context helps.
3. Write a self-contained brief: the question, the files or context it needs, and the answer
   format (verdict first, then reasons, under 150 words).
4. Run `baton fanout <agents> --cwd "$PWD" -f <brief>` in read mode, in the background, and wait.
5. Report: where the agents agree, where they disagree, which answers you checked against the
   code, and your own verdict. Name agents that failed or were unavailable and why.
