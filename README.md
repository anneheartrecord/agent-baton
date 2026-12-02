<p align="center">
  <img src="assets/banner.svg" alt="baton：把任务交给另一个 Agent，挂了就大声说" width="100%">
</p>

<p align="center">
  <b>简体中文</b> · <a href="README_EN.md">English</a>
</p>

<p align="center">
  <a href="LICENSE"><img src="https://img.shields.io/badge/license-MIT-blue.svg" alt="License: MIT"></a>
  <img src="https://img.shields.io/badge/python-3.9%2B-3776AB.svg?logo=python&logoColor=white" alt="Python 3.9+">
  <img src="https://img.shields.io/badge/dependencies-zero-brightgreen.svg" alt="Zero dependencies">
  <img src="https://img.shields.io/badge/platform-macOS%20%7C%20Linux-lightgrey.svg" alt="Platform">
  <a href="https://github.com/anneheartrecord/agent-baton/actions/workflows/test.yml"><img src="https://github.com/anneheartrecord/agent-baton/actions/workflows/test.yml/badge.svg" alt="tests"></a>
  <img src="https://img.shields.io/badge/MCP-stdio-8A2BE2.svg" alt="MCP">
  <img src="https://img.shields.io/badge/Claude%20Code-plugin-D97757.svg" alt="Claude Code plugin">

**让 Claude Code 把任务交给 Codex、agy、Grok、Kimi，或者另一个 Claude。** 零依赖，一套参数驱动五家 Agent CLI，支持降级链、多模型并发复核和 MCP。

<p align="center">
  <img src="assets/demo-fanout.svg" alt="baton fanout 同时让 claude、codex、agy 评审同一段代码" width="100%">
</p>

## 怎么接进来

<p align="center">
  <img src="assets/flow.svg" alt="终端、定时任务、Claude Code 和任意 MCP 客户端调用 baton，baton 再把任务交给各家 Agent" width="100%">
</p>

终端、定时任务、Claude Code 和任意 MCP 客户端都能调用 baton，它再把任务交给你指定的 Agent。

## 失败要说清楚

<p align="center">
  <img src="assets/outcomes.svg" alt="每次调用落进四种结局之一，只有 unavailable 会交给下一家" width="100%">
</p>

额度用完、本机装坏、任务没做成是三种不同的失败，只有第一种值得换一家重试。本机装坏如果也被兜底接走，问题就被藏起来了：曾经有一次 Claude Code 装坏，兜底的 Codex 默默接手了 6 天才被发现。

<p align="center">
  <img src="assets/demo-fallback.svg" alt="grok 没登录时交给 agy，配置错误时直接停下" width="100%">
</p>

## 支持的 Agent

<p align="center">
  <img src="assets/agents.svg" alt="内置 claude、codex、agy、grok、kimi，也能接入任意 CLI" width="100%">
</p>

grok 和 kimi 在测试机上没有登录，只验证了参数解析和未登录横幅的识别。

## 安装

```text
/plugin marketplace add anneheartrecord/agent-baton
/plugin install baton@agent-baton
```

不用 Claude Code 插件的话，克隆仓库后运行 `./install.sh`，或者只装命令行：

```bash
uv tool install git+https://github.com/anneheartrecord/agent-baton
```

## 上手

```bash
baton agents --ping                                   # 本机有哪些 Agent 可用
baton run codex "Review HEAD~1..HEAD for bugs."       # 交给一家
baton run claude,codex -f task.md                     # 降级链
baton fanout claude,codex,agy "Is this migration safe?"   # 多模型并发复核
baton run codex --mode edit -f fix.md                 # 允许改文件
```

在 Claude Code 里直接说让 codex 复核一下这个 diff，或者用 `/baton:ask` 和 `/baton:council`。其他 Agent 也能通过 MCP 调用它：

```bash
claude mcp add baton -- baton mcp
codex mcp add baton -- baton mcp
```

## 更多

设计细节、各家参数、配置字段、退出码和实测踩过的坑都在 [docs/reference.md](docs/reference.md)，配置示例在 [examples/config.toml](examples/config.toml)。

## License

[MIT](LICENSE)
