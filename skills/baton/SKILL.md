---
name: baton
description: Hand a task to another coding agent CLI (Codex, Antigravity agy / Gemini, Grok, Kimi, or another Claude) through the `baton` CLI, and bring its answer back. Use for a second opinion, a cross-model code review, the same question to several models in parallel, or when the user wants a different model to write or do something. Triggers: "ask codex", "let agy write this", "have Gemini check", "second opinion", "cross-check with another model", "fan out to codex and agy", "问问 codex", "让 agy 写", "交给 codex 做", "找别的模型复核", "多个 agent 一起看", "baton".
---

# baton: hand work to another agent

`baton` runs other agent CLIs headlessly and returns their final answer on stdout.
Every attempt ends as **ok**, **failed**, **unavailable** or **config_error**, and only
*unavailable* hands the task to the next agent in a fallback chain.

## Find the CLI

```bash
command -v baton || echo "not on PATH"
```

If it is not on PATH, use `python3 "${CLAUDE_PLUGIN_ROOT}/baton.py"` when installed as a
plugin, or `python3 <this skill's base directory>/../../baton.py` from a clone.
Run `baton agents` once to see which agents are installed and which models are pinned.

## When to delegate

- The user names another agent or model ("ask codex", "让 agy 写").
- A second opinion is worth its cost: a risky migration, a security-sensitive diff,
  a design choice, a bug you could not pin down.
- Parallel cross-checks: send one question to several agents and compare.

Do not delegate trivial lookups, and do not delegate just to avoid work you can do well.

## Write the brief

The other agent sees nothing of this conversation. Its prompt must stand alone:

1. The goal in one sentence, and what to return (format, length, language).
2. The exact files, paths, branch or diff range to look at. It runs in `--cwd`.
3. Facts already established and what is ruled out, so it does not redo them.
4. Constraints: read-only or allowed to edit, what not to touch.

Briefs longer than a few lines go in a file: write it, then `baton run codex -f brief.md`.

## Commands

```bash
baton run codex "Review the diff of HEAD~1..HEAD in this repo for correctness bugs. List at most 5, most severe first."
baton run agy --cwd ~/proj -f brief.md            # one agent
baton run claude,codex -f brief.md                # fallback chain: codex only if claude is unavailable
baton fanout claude,codex,agy "Is this lock-free queue correct? Answer yes/no first, then why."
baton run codex --mode edit -f fix-brief.md       # allowed to edit files in --cwd
baton run codex --json -f brief.md                # structured result with every attempt
```

Flags: `--cwd DIR`, `--mode read|edit|yolo`, `--model ID`, `--effort LEVEL`,
`--timeout SECONDS`, `--json`, `-q`.

- **Mode.** Default `read` (no edits). Use `edit` only when the user asked the other agent
  to change files. Never use `yolo` unless the user explicitly asked for it.
  In `read` mode agy may only run `git diff/log/show/status/blame`, `ls`, `rg` and `grep`,
  and every file write is denied; if it reports a denied tool, rerun with `--mode edit` or
  pick another agent. kimi's print mode has no permission flags at all.
- **Time.** Agents take 10 s to many minutes. For anything beyond a quick question, run the
  command in the background and wait for it to finish instead of polling.

## Read the result

| exit | meaning | what to do |
|---|---|---|
| 0 | ok | stdout is the answer |
| 75 | every agent in the chain was unavailable (quota, outage, auth, timeout) | tell the user which and why; stderr has the banner |
| 78 | config error: CLI missing or broken | tell the user what to install or fix; do not quietly switch agents |
| 2 | usage error | fix the command |
| other | the agent ran and failed the task | report it; another agent would not fix the task itself |

## Report back

- Say which agent answered (and if a fallback happened), then its answer or a faithful summary.
- Treat the answer as a claim to verify. Check file and line references against the code
  before acting on them, and say what you verified.
- In a fanout, lead with where the agents agree, then the disagreements and your judgement.
- Do not ask the other agent to call baton again. Nesting stops at `BATON_MAX_DEPTH` (2).
