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

**Let Claude Code hand work to Codex, agy, Grok, Kimi, or another Claude.** Zero dependencies, one set of flags for five agent CLIs, with fallback chains, parallel cross-model reviews and MCP.

<p align="center">
  <img src="assets/demo-fanout.svg" alt="baton fanout asks claude, codex and agy to review the same code" width="100%">
</p>

## Where it fits

<p align="center">
  <img src="assets/flow.svg" alt="a terminal, a cron job, Claude Code or any MCP client calls baton, and baton hands the task to an agent CLI" width="100%">
</p>

A terminal, a cron job, Claude Code or any MCP client calls baton, and baton hands the task to the agent you name.

## Failures that say what happened

<p align="center">
  <img src="assets/outcomes.svg" alt="every call ends in one of four outcomes, and only unavailable falls back" width="100%">
</p>

Running out of quota, a broken local install and a task the agent could not finish are three different failures. Only the first is worth retrying with another agent. When a broken install falls back too, the problem hides: once a broken Claude Code install went unnoticed for six days while the Codex fallback quietly took over.

<p align="center">
  <img src="assets/demo-fallback.svg" alt="grok is not signed in so agy takes over, and a config error stops the chain" width="100%">
</p>

## Supported agents

<p align="center">
  <img src="assets/agents.svg" alt="claude, codex, agy, grok and kimi are built in, plus any CLI" width="100%">
</p>

grok and kimi were not signed in on the test machine, so only their flags and sign-in banners were verified.

## Install

```text
/plugin marketplace add anneheartrecord/agent-baton
/plugin install baton@agent-baton
```

Without the Claude Code plugin, clone the repo and run `./install.sh`, or install just the CLI:

```bash
uv tool install git+https://github.com/anneheartrecord/agent-baton
```

## Quick start

```bash
baton agents --ping                                   # which agents work on this machine
baton run codex "Review HEAD~1..HEAD for bugs."       # one agent
baton run claude,codex -f task.md                     # fallback chain
baton fanout claude,codex,agy "Is this migration safe?"   # parallel cross-check
baton run codex --mode edit -f fix.md                 # allowed to edit files
```

Inside Claude Code, just say "have codex review this diff", or use `/baton:ask` and `/baton:council`. Other agents can call it over MCP:

```bash
claude mcp add baton -- baton mcp
codex mcp add baton -- baton mcp
```

## More

Design notes, per-agent flags, config fields, exit codes and the traps found along the way are in [docs/reference_EN.md](docs/reference_EN.md). A config example is in [examples/config.toml](examples/config.toml).

## License

[MIT](LICENSE)
