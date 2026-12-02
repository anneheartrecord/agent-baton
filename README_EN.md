<p align="center">
  <img src="assets/banner.svg" alt="baton: hand the task to another agent, never fail silently" width="100%">
</p>

<p align="center">
  <a href="README.md">简体中文</a> · <b>English</b>
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/python-3.9%2B-3776AB.svg?logo=python&logoColor=white" alt="Python 3.9+">
  <img src="https://img.shields.io/badge/dependencies-zero-brightgreen.svg" alt="Zero dependencies">
  <img src="https://img.shields.io/badge/platform-macOS%20%7C%20Linux-lightgrey.svg" alt="Platform">
  <a href="https://github.com/anneheartrecord/agent-baton/actions/workflows/test.yml"><img src="https://github.com/anneheartrecord/agent-baton/actions/workflows/test.yml/badge.svg" alt="tests"></a>
  <img src="https://img.shields.io/badge/MCP-stdio-8A2BE2.svg" alt="MCP">
  <img src="https://img.shields.io/badge/Claude%20Code-plugin-D97757.svg" alt="Claude Code plugin">
</p>

**Let Claude Code hand work to Codex, agy, Grok, Kimi, or another Claude.** `baton` is a zero-dependency CLI that drives five agent CLIs headlessly through one set of flags. It does fallback chains, parallel cross-model reviews, and runs as an MCP server so any agent can call any other agent.

The one thing it cares about most is **saying clearly how something failed**. Running out of quota, a broken local install, and a task the agent could not finish are three different failures. Only the first one is worth retrying with another agent.

<p align="center">
  <img src="assets/demo-fanout.svg" alt="baton fanout asks claude, codex and agy to review the same code" width="92%">
</p>

## Why

This machine runs about ten unattended agent jobs a day: daily reports, trend scans, pull requests to open-source projects. Half a year of that surfaced three kinds of trouble:

1. **Every CLI goes headless differently, with its own traps.** `codex exec` waits forever when stdin is not a terminal. agy's plan mode writes a plan and stops to wait for approval. kimi's print mode accepts no permission flags at all.

2. **Fallback logic is where real problems go to hide.** Once, a Claude Code auto-update removed the binary version a script had pinned. The Codex fallback quietly took over for six days, and nobody noticed until the fallback channel went down too. Retrying with another agent never fixes a broken local install. It only hides it.

3. **Cross-checking models has to run in parallel.** Asking three agents one after another takes minutes. In parallel you wait only for the slowest.

`baton` folds those fixes into one tool and adds a Claude Code skill, slash commands and an MCP interface.

## Core idea: four outcomes, only one passes the baton

Every attempt lands in exactly one of these:

| Outcome | Typical cause | What baton does | Exit code |
|---|---|---|---|
| `ok` | finished | answer on stdout | `0` |
| `failed` | the agent ran, the task did not succeed | stop, pass the agent's exit code through | the agent's |
| `unavailable` | quota, outage, expired auth, timeout | hand the task to the next agent in the chain | `75` when none is left |
| `config_error` | CLI missing, stale path, exit 126 or 127 | stop and alert, **never fall back** | `78` |

```mermaid
flowchart LR
    T(["task"]) --> A["claude"]
    A -- "ok" --> D(["answer, exit 0"])
    A -- "failed: the task itself failed" --> F(["stop, pass exit code through"])
    A -- "config_error: missing or broken" --> X(["stop, exit 78, alert"])
    A -- "unavailable: quota, outage, auth, timeout" --> B["claude-gateway"]
    B -- "unavailable" --> C["codex"]
    C -- "unavailable" --> U(["exit 75, alert"])
```

Details behind the table:

- **Only high-specificity banners count.** Delegated agents spend their day reading issues and logs full of "rate limit", "quota" and "authentication". A bare-word match would mark a healthy agent that is fixing a rate-limit bug as down, then give its task to someone else.

- **The prompt is cut out first, and only the tail of the output is scanned.** codex echoes the prompt and tool output; a task that mentions `usage limit reached` is not an exhausted quota.

- **A timeout kills the whole process tree.** Agents spawn children. Killing only the parent leaves orphans running, and children that left the process group are found and killed too.

- **Exit 0 with no answer is `failed`.** agy can exit cleanly with empty hands after a tool was denied. That is not a success.

- **Nesting guard.** Children inherit `BATON_DEPTH`; delegation more than two levels deep is refused, so Claude calling Codex calling Claude cannot loop forever.

- **Secrets stay put.** A gateway token is read from `env_file` by name; nothing else in that file reaches any child process.

## Supported agents

| Agent | Headless call | How `read` / `edit` / `yolo` map | Tested |
|---|---|---|---|
| `claude` · Claude Code 2.1.334 | `claude -p --output-format json` | `plan` / `acceptEdits` / `--dangerously-skip-permissions` | ✅ end to end |
| `codex` · Codex CLI 0.163.0 | `codex exec -o <last message>` | `read-only` / `workspace-write` / `--dangerously-bypass-approvals-and-sandbox` | ✅ end to end |
| `agy` · Antigravity CLI 1.5.22 | `agy -p --output-format json` | session rules deny all file writes and allow read-only commands / `accept-edits` / `--dangerously-skip-permissions` | ✅ end to end |
| `grok` · Grok Build 1.0.4 | `grok -p --output-format plain` | `plan` / `acceptEdits` / `--always-approve` | ⚠️ flags and signed-out banner verified |
| `kimi` · Kimi Code 0.26.0 | `kimi -p` | print mode takes no permission flags; baton says the mode is not enforced | ⚠️ flags and auth-error banner verified |
| any CLI | a command template in the config | your own `mode_args` | depends on your CLI |

Tested on macOS in December 2026 with real accounts: `baton agents --ping`, a code review and a fallback chain. grok and kimi were not signed in on the test machine, so only flag parsing and the recognition of their signed-out and auth-error banners as `unavailable` were verified, not a full answer.

## Install

**Option 1: Claude Code plugin.** The CLI ships inside the plugin, with the skill and two slash commands.

```text
/plugin marketplace add anneheartrecord/agent-baton
/plugin install baton@agent-baton
```

**Option 2: clone and run the installer.** Links `baton` into `~/.local/bin` and the skill into `~/.claude/skills` and `~/.codex/skills`.

```bash
git clone https://github.com/anneheartrecord/agent-baton.git && cd agent-baton
./install.sh
```

**Option 3: the CLI only.**

```bash
uv tool install git+https://github.com/anneheartrecord/agent-baton
# or: pipx install git+https://github.com/anneheartrecord/agent-baton
```

Then see what is installed. `--ping` sends each agent a one-word question:

```console
$ baton agents --ping
AGENT          CLI                      VERSION                      PING
claude         Claude Code              2.1.334 (Claude Code)        ok 11.0s
codex          OpenAI Codex CLI         codex-cli 0.163.0            ok 16.5s
agy            Google Antigravity CLI   1.5.22                       ok 29.5s
grok           Grok Build CLI           grok 1.0.4 (d846eb93d94d)    unavailable 1.4s · Not signed in. To authenticate
kimi           Kimi Code CLI            0.26.0                       unavailable 3.3s · provider.auth_error
```

## Usage

```bash
# one agent
baton run codex "Review the diff of HEAD~1..HEAD for correctness bugs. List at most 5."

# fallback chain: codex only runs if claude is unavailable
baton run claude,codex -f task.md

# parallel cross-check; every answer is printed in order
baton fanout claude,codex,agy "Is this migration safe to run online? Verdict first."

# allowed to edit files, in a given directory
baton run codex --mode edit --cwd ~/proj -f fix.md

# model IDs differ per agent, so a chain can set them one by one
baton run claude,agy --model claude=opus,agy=gemini-4-hydrogen-high -f task.md

# scheduled jobs: job name, log file, desktop alerts, JSON result
baton run nightly --job daily-report --log ~/logs/baton.log --notify -f prompt.md
baton run codex --json "Summarize CHANGELOG.md" | jq .status
```

A real fallback: grok is signed out, so the task goes to agy.

```console
$ baton run grok,agy "In one short sentence: what is a relay race baton for?"
baton ▸ grok ⤳ unavailable (Not signed in. To authenticate) → handing the baton to agy
baton ▸ agy ✓ ok · 12.3s
It is passed between teammates to hand off each leg of the race from one runner to the next.
```

A real config error: codex is healthy and still not used as a fallback.

```console
$ baton run cursor,codex "Summarize README.md"
baton ▸ cursor ✗ config error (`cursor-agent` not found on PATH (install it, or set agents.cursor.bin)), not falling back
$ echo $?
78
```

Three permission modes, `read` by default:

| Mode | Meaning |
|---|---|
| `read` | read-only, no file changes; for reviews, questions, second opinions |
| `edit` | may change files in the working directory; commands still follow each CLI's own approval rules |
| `yolo` | skips every permission prompt; only inside an environment that is already sandboxed |

## Inside Claude Code

**Skill.** Once installed, just say "have codex review this diff" or "ask agy what it thinks". Claude Code writes a self-contained brief, hands it over, checks the answer against the code, and tells you who said what.

**Slash commands.** The plugin adds two:

```text
/baton:ask codex check src/auth for privilege escalation
/baton:council is there a race in this cache invalidation?
```

`/baton:council` sends one question to every available agent in parallel, then reports the agreement, the disagreements and its own verdict.

**MCP.** `baton mcp` is a stdio MCP server with three tools: `list_agents`, `ask_agent`, `ask_agents`. The same command plugs into Codex and agy as well, so any agent can call any other:

```bash
claude mcp add baton -- baton mcp
codex mcp add baton -- baton mcp
agy mcp add baton baton mcp
```

Tested: Claude Code asked agy for 17×23 over MCP and got back 391. Long tasks are better run with the CLI in the background, since MCP calls are bound by the client's tool timeout.

## Configuration

The config file is `~/.config/baton/config.toml`. TOML needs Python 3.11+; older versions read the same structure from `config.json`. Full example: [examples/config.toml](examples/config.toml).

```toml
[defaults]
mode = "read"
timeout = 1800

# pin a model and a proxy for one agent
[agents.agy]
model = "gemini-4-hydrogen-high"
env = { HTTPS_PROXY = "http://127.0.0.1:7890" }

# a second Claude behind a gateway, as the second tier of a chain
[agents.claude-gateway]
use = "claude"
optional = true
env_file = "~/.config/secrets/llm.env"
env = { ANTHROPIC_BASE_URL = "${GATEWAY_URL}", ANTHROPIC_AUTH_TOKEN = "${GATEWAY_TOKEN}" }
unset_env = ["ANTHROPIC_API_KEY"]

# any other CLI
[agents.opencode]
command = ["opencode", "run", "{prompt}"]

[chains]
nightly = ["claude", "claude-gateway", "codex"]
```

| Key | Purpose |
|---|---|
| `use` | inherit a built-in adapter, e.g. a gateway alias of claude |
| `bin` | path or name of the CLI |
| `model` · `effort` · `timeout` | default model, reasoning effort and per-attempt timeout |
| `env` · `env_file` · `unset_env` | child environment; `${VAR}` resolves from `env_file` first, then the current env |
| `optional` | skip this agent when its binary or token is missing instead of a `config_error` |
| `command` · `mode_args` | command template for any CLI; placeholders `{prompt}` `{prompt_file}` `{cwd}` `{model}` `{effort}` `{mode}` |
| `args` · `patterns` | extra arguments; extra unavailable-banner regexes |
| `[chains]` | named fallback chains, usable wherever an agent name is |

Alerts are off by default. With `--notify` or `defaults.notify = true`, macOS shows a system notification, Linux uses `notify-send`, and `notify_cmd` can be any command. `--notify-on-fallback` also alerts on every fallback, so a backup never takes over the main path unnoticed.

## Exit codes

| Code | Meaning |
|---|---|
| `0` | success, the answer is on stdout |
| `2` | usage error, or nesting beyond `BATON_MAX_DEPTH` |
| `75` | every agent in the chain was unavailable |
| `78` | config error, no fallback attempted |
| other | the agent ran and failed; its own exit code |

## Traps found the hard way

All of these are handled inside baton, and worth knowing if you script agents yourself:

1. `codex exec` waits for input when stdin is not a terminal, so a script that does not redirect it hangs. baton always connects stdin to `/dev/null`.

2. agy's `--mode plan` is a real planning mode. It may write a plan and stop for approval instead of answering. baton's `read` mode stays in agy's default Auto mode and adds session-only rules that deny every file write and allow a few read-only commands such as `git diff` and `rg`.

3. agy's `--mode plan` is silently ignored when combined with `--disable-slash-commands`.

4. When agy is denied a tool it still exits 0 with an empty stdout, and the reason appears only on stderr. baton reads `denied_actions` from `--output-format json` and tells you which permission was missing.

5. agy's interactive default model is slow headless; a one-word ping hit a 180 s timeout. Pin a fast model in the config.

6. kimi's `-p` rejects `--plan`, `--auto` and `--yolo`; baton says plainly that the permission mode is not enforced.

7. A prompt that starts with `-` is parsed as a flag by every one of these CLIs; baton prefixes a space.

8. On Python < 3.12, argparse cannot place a `nargs="*"` positional after options; baton folds the leftover words back into the prompt.

## Tests

```bash
python3 -m unittest discover -s tests -v
```

38 tests replace the real services with a fake agent CLI. They cover the four-outcome classification, bare words and prompt echoes that must not look like outages, gateway tokens that must not leak, early stop on a banner, timeouts that clean up the whole process tree, parallel fan-out, the MCP handshake and calls, and the argument building of all five adapters. CI runs Python 3.9 and 3.13 on macOS and Ubuntu.

## License

[MIT](LICENSE)
