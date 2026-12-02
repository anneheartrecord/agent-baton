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
</p>

**让 Claude Code 把任务交给 Codex、agy、Grok、Kimi，或者另一个 Claude。** `baton` 是一个零依赖的命令行工具，用同一套参数驱动五家 Agent CLI 的无头模式，支持降级链、多模型并发复核，也能作为 MCP server 让任意 Agent 调用任意 Agent。

它最在意的一件事是 **失败要说清楚** 。额度用完、本机装坏、任务本身没做成，是三种完全不同的失败，只有第一种值得换一家 Agent 重试。

<p align="center">
  <img src="assets/demo-fanout.svg" alt="baton fanout 同时让 claude、codex、agy 评审同一段代码" width="92%">
</p>

## 为什么做它

本机每天有十来个无人值守的 Agent 任务，写日报、扫热点、给开源项目提 PR。跑了大半年，踩出三类问题：

1. **每家 CLI 的无头调用都不一样，坑也各不相同。** `codex exec` 发现 stdin 不是终端就一直等输入，agy 的 plan 模式会写完计划停下来等批准，kimi 的 print 模式不接受任何权限参数。

2. **降级逻辑最容易把真问题藏起来。** 有一次 Claude Code 自动更新，把脚本钉住的二进制版本清理掉了，兜底的 Codex 默默接手了 6 天，直到兜底通道也挂掉才被发现。本机装坏这种问题，换一家 Agent 重试永远修不好，只会被掩盖。

3. **多模型交叉验证必须并行。** 串行问三家要等几分钟，并行只等最慢的那一家。

`baton` 把这大半年的修补收拢成一个工具，再补上 Claude Code 的 skill、斜杠命令和 MCP 接口。

## 核心设计：四种结局，只有一种会交棒

每一次调用都恰好落进下面四种结局之一：

| 结局 | 典型原因 | baton 的动作 | 退出码 |
|---|---|---|---|
| `ok` | 正常完成 | 答案写到 stdout | `0` |
| `failed` | Agent 跑了，任务没做成 | 立即停止，透传 Agent 的退出码 | Agent 自己的退出码 |
| `unavailable` | 额度用完、上游宕机、认证过期、超时 | 交给降级链上的下一家 | 全部不可用时为 `75` |
| `config_error` | CLI 没装、路径失效、退出码 126 或 127 | 立即停止并告警， **绝不降级** | `78` |

```mermaid
flowchart LR
    T(["任务"]) --> A["claude"]
    A -- "ok" --> D(["答案，exit 0"])
    A -- "failed：任务本身失败" --> F(["停止，透传退出码"])
    A -- "config_error：没装或装坏" --> X(["停止，exit 78，告警"])
    A -- "unavailable：额度、宕机、认证、超时" --> B["claude-gateway"]
    B -- "unavailable" --> C["codex"]
    C -- "unavailable" --> U(["exit 75，告警"])
```

这张表背后有几处细节：

- **只认 CLI 自己打印的高特异性横幅。** 被委托的 Agent 整天在读 issue 和日志，里面到处是 rate limit、quota、authentication 这类字眼。裸词匹配会把一个正在修限流 bug 的健康 Agent 误判成挂了，再把它的任务转给别人。

- **先剔除 prompt，再只扫输出尾部。** codex 会回显 prompt 和工具输出，任务描述里出现 usage limit reached 不能被当成额度耗尽。

- **超时连整棵进程树一起杀。** Agent 会拉起子进程，只杀父进程会留下孤儿进程继续占资源，脱离进程组的子进程也会被单独找出来清理。

- **退出码为 0 但没有答案，按 `failed` 处理。** agy 被拒绝工具调用后可能空手正常退出，这不能算成功。

- **嵌套保护。** 子进程继承 `BATON_DEPTH`，Agent 之间互相委托超过两层直接拒绝，防止 Claude 调 Codex、Codex 再调 Claude 的无限递归。

- **密钥不扩散。** 网关 token 只从 `env_file` 里读取被引用的那几个变量，文件里的其他 key 不会进入任何子进程。

## 支持的 Agent

| Agent | 无头调用 | `read` / `edit` / `yolo` 怎么落地 | 实测 |
|---|---|---|---|
| `claude` · Claude Code 2.1.334 | `claude -p --output-format json` | `plan` / `acceptEdits` / `--dangerously-skip-permissions` | ✅ 端到端 |
| `codex` · Codex CLI 0.163.0 | `codex exec -o <最后一条消息>` | `read-only` / `workspace-write` / `--dangerously-bypass-approvals-and-sandbox` | ✅ 端到端 |
| `agy` · Antigravity CLI 1.5.22 | `agy -p --output-format json` | 会话级规则禁止写文件并放行只读命令 / `accept-edits` / `--dangerously-skip-permissions` | ✅ 端到端 |
| `grok` · Grok Build 1.0.4 | `grok -p --output-format plain` | `plan` / `acceptEdits` / `--always-approve` | ⚠️ 参数与未登录横幅已验证 |
| `kimi` · Kimi Code 0.26.0 | `kimi -p` | print 模式不接受权限参数，baton 会提示该模式未生效 | ⚠️ 参数与认证失败横幅已验证 |
| 任意 CLI | 配置文件里的命令模板 | `mode_args` 自定义 | 取决于你的 CLI |

实测环境是 2026 年 12 月的 macOS，用真实账号跑通了 `baton agents --ping`、代码评审与降级链。grok 和 kimi 在测试机上没有登录，所以只验证了参数能被正确解析、未登录与认证失败的横幅能被识别为 `unavailable`，回答链路没有验证。

## 安装

**方式一：Claude Code 插件。** CLI 本体随插件一起分发，附带 skill 和两个斜杠命令。

```text
/plugin marketplace add anneheartrecord/agent-baton
/plugin install baton@agent-baton
```

**方式二：克隆后一键安装。** `baton` 链接到 `~/.local/bin`，skill 链接到 `~/.claude/skills` 与 `~/.codex/skills`。

```bash
git clone https://github.com/anneheartrecord/agent-baton.git && cd agent-baton
./install.sh
```

**方式三：只装命令行。**

```bash
uv tool install git+https://github.com/anneheartrecord/agent-baton
# 或者 pipx install git+https://github.com/anneheartrecord/agent-baton
```

装好后先看本机有哪些 Agent，`--ping` 会给每家发一个单词的问题：

```console
$ baton agents --ping
AGENT          CLI                      VERSION                      PING
claude         Claude Code              2.1.334 (Claude Code)        ok 11.0s
codex          OpenAI Codex CLI         codex-cli 0.163.0            ok 16.5s
agy            Google Antigravity CLI   1.5.22                       ok 29.5s
grok           Grok Build CLI           grok 1.0.4 (d846eb93d94d)    unavailable 1.4s · Not signed in. To authenticate
kimi           Kimi Code CLI            0.26.0                       unavailable 3.3s · provider.auth_error
```

## 用法

```bash
# 交给一家
baton run codex "Review the diff of HEAD~1..HEAD for correctness bugs. List at most 5."

# 降级链：claude 不可用时才轮到 codex
baton run claude,codex -f task.md

# 并发多模型复核，所有回答按顺序打印
baton fanout claude,codex,agy "Is this migration safe to run online? Verdict first."

# 允许改文件，指定工作目录
baton run codex --mode edit --cwd ~/proj -f fix.md

# 降级链里各家模型 ID 不通用，可以分别指定
baton run claude,agy --model claude=opus,agy=gemini-4-hydrogen-high -f task.md

# 定时任务：任务名、日志、桌面告警、JSON 结果
baton run nightly --job daily-report --log ~/logs/baton.log --notify -f prompt.md
baton run codex --json "Summarize CHANGELOG.md" | jq .status
```

一次真实的降级，grok 没登录，任务自动交给 agy：

```console
$ baton run grok,agy "In one short sentence: what is a relay race baton for?"
baton ▸ grok ⤳ unavailable (Not signed in. To authenticate) → handing the baton to agy
baton ▸ agy ✓ ok · 12.3s
It is passed between teammates to hand off each leg of the race from one runner to the next.
```

一次真实的配置错误，codex 明明可用也不会被拿来兜底：

```console
$ baton run cursor,codex "Summarize README.md"
baton ▸ cursor ✗ config error (`cursor-agent` not found on PATH (install it, or set agents.cursor.bin)), not falling back
$ echo $?
78
```

三档权限模式，默认 `read`：

| 模式 | 含义 |
|---|---|
| `read` | 只读，不改任何文件，适合评审、问答、第二意见 |
| `edit` | 可以在工作目录里改文件，命令执行仍受各家 CLI 自身的审批约束 |
| `yolo` | 跳过全部权限确认，只在外部已经隔离好的环境里用 |

## 在 Claude Code 里用

**Skill。** 装好后直接说让 codex 复核一下这个 diff，或者问问 agy 怎么看。Claude Code 会写好一份自包含的任务说明交出去，拿回答案后先对照代码核实，再告诉你哪家怎么说。

**斜杠命令。** 插件自带两个：

```text
/baton:ask codex 检查 src/auth 里有没有越权漏洞
/baton:council 这个缓存失效策略有没有竞态
```

`/baton:council` 会把同一个问题并发发给本机所有可用的 Agent，再把共识、分歧和它自己的判断汇总给你。

**MCP。** `baton mcp` 是一个 stdio MCP server，提供 `list_agents`、`ask_agent`、`ask_agents` 三个工具。同一条命令也能挂到 Codex 和 agy 上，于是任意 Agent 都能调用任意 Agent：

```bash
claude mcp add baton -- baton mcp
codex mcp add baton -- baton mcp
agy mcp add baton baton mcp
```

实测 Claude Code 通过 MCP 让 agy 计算 17×23，拿回 391。耗时较长的任务更适合用 CLI 在后台运行，MCP 调用会受客户端工具超时的限制。

## 配置

配置文件位于 `~/.config/baton/config.toml`，TOML 需要 Python 3.11 以上，更低版本用同结构的 `config.json`。完整示例见 [examples/config.toml](examples/config.toml)。

```toml
[defaults]
mode = "read"
timeout = 1800

# 给某家钉模型、加代理
[agents.agy]
model = "gemini-4-hydrogen-high"
env = { HTTPS_PROXY = "http://127.0.0.1:7890" }

# 再起一个走网关的 Claude，作为降级链的第二级
[agents.claude-gateway]
use = "claude"
optional = true
env_file = "~/.config/secrets/llm.env"
env = { ANTHROPIC_BASE_URL = "${GATEWAY_URL}", ANTHROPIC_AUTH_TOKEN = "${GATEWAY_TOKEN}" }
unset_env = ["ANTHROPIC_API_KEY"]

# 接入任意 CLI
[agents.opencode]
command = ["opencode", "run", "{prompt}"]

[chains]
nightly = ["claude", "claude-gateway", "codex"]
```

| 字段 | 作用 |
|---|---|
| `use` | 继承一个内置适配器，比如给 claude 起一个走网关的别名 |
| `bin` | CLI 的路径或命令名 |
| `model` · `effort` · `timeout` | 这家 Agent 的默认模型、推理强度和单次超时 |
| `env` · `env_file` · `unset_env` | 子进程环境变量；`${VAR}` 先从 `env_file` 取，再从当前环境取 |
| `optional` | 缺二进制或缺 token 时跳过这一家，而不是报 `config_error` |
| `command` · `mode_args` | 自定义 CLI 的命令模板，占位符有 `{prompt}` `{prompt_file}` `{cwd}` `{model}` `{effort}` `{mode}` |
| `args` · `patterns` | 追加的命令行参数，额外的不可用横幅正则 |
| `[chains]` | 命名降级链，任何能写 Agent 名的地方都能用 |

告警默认关闭。`--notify` 或 `defaults.notify = true` 打开后，macOS 用系统通知，Linux 用 `notify-send`，也可以用 `notify_cmd` 换成任意命令。`--notify-on-fallback` 会在每次降级时也提醒一次，防止兜底悄悄接管主链路。

## 退出码

| 退出码 | 含义 |
|---|---|
| `0` | 成功，答案在 stdout |
| `2` | 用法错误，或者嵌套超过 `BATON_MAX_DEPTH` |
| `75` | 降级链上的每一家都不可用 |
| `78` | 配置错误，没有降级 |
| 其他 | Agent 跑了但任务失败，透传它自己的退出码 |

## 实测踩过的坑

这些坑都已经在 baton 里处理掉了，自己写调用脚本时也值得留意：

1. `codex exec` 发现 stdin 不是终端就会等待输入，脚本里不重定向就会一直挂着。baton 统一把 stdin 接到 `/dev/null`。

2. agy 的 `--mode plan` 是真正的规划模式，可能写完计划就停下来等批准，不给答案。baton 的 `read` 模式改用默认的 Auto 模式，再加一条会话级规则禁止所有文件写入，只放行 `git diff`、`rg` 这类只读命令。

3. agy 的 `--mode plan` 和 `--disable-slash-commands` 一起用时，plan 会静默失效。

4. agy 被拒绝工具调用后，退出码仍然是 0，stdout 为空，原因只写在 stderr 里。baton 读取 `--output-format json` 里的 `denied_actions`，直接告诉你缺哪项权限。

5. agy 的交互默认模型在无头模式下很慢，实测单词级问题 180 秒超时，配置里钉一个快模型就好。

6. kimi 的 `-p` 不接受 `--plan`、`--auto`、`--yolo`，baton 会明确提示这次的权限模式没有生效。

7. 以 `-` 开头的 prompt 会被各家 CLI 当成参数解析，baton 会自动在前面补一个空格。

8. Python 3.12 以下的 argparse 不支持把 `nargs="*"` 的位置参数写在选项后面，baton 会把剩下的单词拼回 prompt。

## 测试

```bash
python3 -m unittest discover -s tests -v
```

39 个测试用一个假的 Agent CLI 替代真实服务，覆盖四种结局的判定、正文裸词不误判、prompt 回显不误判、中转 token 不泄漏、横幅出现后提前终止、超时清理整棵进程树、并发 fanout、MCP 握手与调用，以及五家适配器的参数拼装。CI 在 macOS 和 Ubuntu 上分别跑 Python 3.9 与 3.13。

## License

[MIT](LICENSE)
