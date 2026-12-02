#!/usr/bin/env python3
"""baton: hand a task from one coding agent to another, and never fail silently.

One CLI in front of Claude Code, Codex, Antigravity (agy), Grok and Kimi:

    baton run codex "review the diff on this branch"
    baton run claude,claude-relay,codex -f task.md     # fallback chain
    baton fanout claude,codex,agy "is this migration safe?"
    baton agents                                        # what is installed
    baton mcp                                           # same tools over MCP stdio

Every attempt ends in exactly one of four outcomes, and only one of them moves on
to the next agent in a chain:

    ok            exit 0                         -> done
    failed        the agent ran and failed       -> stop; another agent will not fix the task
    unavailable   quota, outage, auth, timeout   -> try the next agent
    config_error  binary missing or broken       -> stop and alert; retrying elsewhere hides it

Zero dependencies. Python 3.9+. macOS and Linux.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
from dataclasses import dataclass, field
from typing import Callable, Dict, List, Optional, Tuple

VERSION = "0.1.0"

EX_USAGE = 2
EX_UNAVAILABLE = 75  # sysexits EX_TEMPFAIL: every agent in the chain was unavailable
EX_CONFIG = 78       # sysexits EX_CONFIG: a local setup problem, retrying elsewhere would hide it

OK, FAILED, UNAVAILABLE, CONFIG_ERROR, SKIPPED = "ok", "failed", "unavailable", "config_error", "skipped"
MODES = ("read", "edit", "yolo")

POLL_SECONDS = float(os.environ.get("BATON_POLL_SECONDS", "1"))
DEFAULT_TIMEOUT = 1800
MAX_DEPTH = int(os.environ.get("BATON_MAX_DEPTH", "2"))
TAIL_CHARS = 6000  # CLI error banners land at the end; scanning only the tail keeps tool transcripts out

# Banners the agent CLIs themselves print when the upstream is unavailable. Each one is
# specific on purpose: agents spend their day reading issues and logs that say "rate limit",
# "quota" or "authentication", and a bare-word match would read a healthy agent's working
# notes as an outage and hand its task to someone else.
UNAVAILABLE_PATTERNS = [
    r"you've hit your (weekly|daily|usage) limit",
    r"you've hit your session limit.*resets",   # the bare phrase also shows up in issue bodies
    r"usage limit reached",
    r"claude ai usage limit",
    r"api error: (4[0-9][0-9]|5[0-9][0-9])",
    r"api error: connection (closed|error|reset|dropped)",
    r"connection closed mid-response",
    r"econnreset",
    r"failed to authenticate",
    r"request not allowed",
    r"unable to connect to api",
    r"connectionrefused",
    r"invalid (api|x-api)[- ]?key",
    r"not logged in",
    r"not signed in\. to authenticate",
    r"please run.*login",
    r"provider\.auth_error",
    r"stream disconnected before completion",
    r"request timed out",
    r"etimedout",
    r"reconnecting\.\.\. waiting for network",
    r"transport channel closed",
    r"low max file descriptors",
    r"eligibility check failed",           # agy: Google sign-in check could not reach the API
    r"individual quota reached",           # agy: plan quota used up, "Resets in 1h14m"
    r"resource_exhausted \(code 429\)",
]


# --------------------------------------------------------------------------- adapters

@dataclass
class Adapter:
    """How to drive one agent CLI headlessly."""
    label: str
    bin: str
    homepage: str
    build: Callable[["AgentSpec", str, str, str, str], Tuple[List[str], Optional[str]]]
    watch_live: bool = True        # scan output while running and stop early on a banner
    parse: Optional[Callable[[str], Tuple[str, bool, str]]] = None  # stdout -> (answer, is_error, note)
    version_args: Tuple[str, ...] = ("--version",)
    patterns: Tuple[str, ...] = ()       # extra unavailable banners for this CLI
    fail_patterns: Tuple[str, ...] = ()  # exit 0, but the answer says the task did not run
    enforces_mode: bool = True           # False: the CLI has no headless permission flags


def _safe_prompt(prompt: str) -> str:
    # A prompt that starts with "-" gets parsed as a flag by every one of these CLIs.
    return " " + prompt if prompt.startswith("-") else prompt


def _build_claude(spec, prompt, mode, cwd, tmp):
    argv = [spec.bin, "-p", _safe_prompt(prompt), "--output-format", "json"]
    argv += {"read": ["--permission-mode", "plan"],
             "edit": ["--permission-mode", "acceptEdits"],
             "yolo": ["--dangerously-skip-permissions"]}[mode]
    if spec.model:
        argv += ["--model", spec.model]
    if spec.effort:
        argv += ["--effort", spec.effort]
    return argv + spec.args, None


def _last_json(stdout: str, key: str) -> Optional[dict]:
    for line in reversed(stdout.strip().splitlines()):
        line = line.strip()
        if line.startswith("{"):
            try:
                data = json.loads(line)
            except ValueError:
                continue
            if isinstance(data, dict) and key in data:
                return data
    return None


def _parse_claude(stdout: str) -> Tuple[str, bool, str]:
    data = _last_json(stdout, "result")
    if data is None:
        return stdout, False, ""
    return str(data.get("result") or ""), bool(data.get("is_error")), ""


def _parse_agy(stdout: str) -> Tuple[str, bool, str]:
    data = _last_json(stdout, "response")
    if data is None:
        return stdout, False, ""
    denied = sorted({str(d.get("display_name") or d.get("action")) for d in data.get("denied_actions") or []
                     if isinstance(d, dict)})
    note = ("agy was denied %s in this mode; try --mode edit" % ", ".join(denied)) if denied else ""
    return str(data.get("response") or ""), str(data.get("status", "SUCCESS")) != "SUCCESS", note


def _build_codex(spec, prompt, mode, cwd, tmp):
    last = os.path.join(tmp, "codex-last-message.txt")
    argv = [spec.bin, "exec", "--skip-git-repo-check", "--ephemeral", "--cd", cwd, "-o", last]
    argv += {"read": ["--sandbox", "read-only"],
             "edit": ["--sandbox", "workspace-write"],
             "yolo": ["--dangerously-bypass-approvals-and-sandbox"]}[mode]
    if spec.model:
        argv += ["-m", spec.model]
    if spec.effort:
        argv += ["-c", 'model_reasoning_effort="%s"' % spec.effort]
    return argv + spec.args + [_safe_prompt(prompt)], last


# agy's --mode plan is a real planning mode: it may write a plan and stop to wait for
# approval instead of answering. Read mode therefore stays in the default Auto mode and adds
# session-only permission rules: every file write is denied, a few read-only commands allowed.
AGY_READ_SETTINGS = json.dumps({"permissions": {
    "allow": ["command(git diff)", "command(git log)", "command(git show)", "command(git status)",
              "command(git blame)", "command(ls)", "command(rg)", "command(grep)"],
    "deny": ["write_file(*)"]}})


def _build_agy(spec, prompt, mode, cwd, tmp):
    argv = [spec.bin, "-p", _safe_prompt(prompt), "--output-format", "json"]
    argv += {"read": ["--settings", AGY_READ_SETTINGS],
             "edit": ["--mode", "accept-edits"],
             "yolo": ["--dangerously-skip-permissions"]}[mode]
    if spec.model:
        argv += ["--model", spec.model]
    if spec.effort:
        argv += ["--effort", spec.effort]
    return argv + spec.args, None


def _build_grok(spec, prompt, mode, cwd, tmp):
    argv = [spec.bin, "-p", _safe_prompt(prompt), "--output-format", "plain", "--cwd", cwd]
    argv += {"read": ["--permission-mode", "plan"],
             "edit": ["--permission-mode", "acceptEdits"],
             "yolo": ["--always-approve"]}[mode]
    if spec.model:
        argv += ["-m", spec.model]
    if spec.effort:
        argv += ["--reasoning-effort", spec.effort]
    return argv + spec.args, None


def _build_kimi(spec, prompt, mode, cwd, tmp):
    # kimi refuses --plan, --auto and --yolo together with --prompt, so its print mode
    # keeps its own permission defaults and baton's mode is not enforced (see enforces_mode).
    argv = [spec.bin, "-p", _safe_prompt(prompt)]
    if spec.model:
        argv += ["-m", spec.model]
    return argv + spec.args, None


def _build_custom(spec, prompt, mode, cwd, tmp):
    prompt_file = os.path.join(tmp, "prompt.txt")
    with open(prompt_file, "w", encoding="utf-8") as f:
        f.write(prompt)
    values = {"prompt": _safe_prompt(prompt), "prompt_file": prompt_file, "cwd": cwd,
              "model": spec.model, "effort": spec.effort, "mode": mode}
    argv: List[str] = []
    for part in spec.command:
        names = re.findall(r"{(\w+)}", part)
        if any(n in values and not values[n] for n in names):
            # An empty placeholder drops its element; a bare "{model}" also drops the flag before it.
            if re.fullmatch(r"{\w+}", part) and argv and argv[-1].startswith("-"):
                argv.pop()
            continue
        argv.append(re.sub(r"{(\w+)}", lambda m: values.get(m.group(1), m.group(0)), part))
    argv[1:1] = list(spec.mode_args.get(mode, []))
    return argv + spec.args, None


ADAPTERS: Dict[str, Adapter] = {
    "claude": Adapter("Claude Code", "claude", "https://docs.anthropic.com/en/docs/claude-code",
                      _build_claude, parse=_parse_claude),
    "codex": Adapter("OpenAI Codex CLI", "codex", "https://github.com/openai/codex",
                     _build_codex, watch_live=False),  # its log echoes tool output, so judge it at exit only
    # In read mode agy auto-denies shell commands, may end with no answer, and still exits 0.
    "agy": Adapter("Google Antigravity CLI", "agy", "https://antigravity.google",
                   _build_agy, parse=_parse_agy, fail_patterns=(r"^jetski: no output produced",)),
    "grok": Adapter("Grok Build CLI", "grok", "https://x.ai", _build_grok),
    "kimi": Adapter("Kimi Code CLI", "kimi", "https://moonshotai.github.io/kimi-code/", _build_kimi,
                    enforces_mode=False),
    "custom": Adapter("custom command", "", "", _build_custom, watch_live=False, enforces_mode=False),
}


# --------------------------------------------------------------------------- config

@dataclass
class AgentSpec:
    name: str
    kind: str
    bin: str
    model: str = ""
    effort: str = ""
    timeout: Optional[int] = None
    env: Dict[str, str] = field(default_factory=dict)
    unset_env: List[str] = field(default_factory=list)
    env_file: str = ""
    args: List[str] = field(default_factory=list)
    command: List[str] = field(default_factory=list)
    mode_args: Dict[str, List[str]] = field(default_factory=dict)
    patterns: List[str] = field(default_factory=list)
    optional: bool = False


@dataclass
class Config:
    agents: Dict[str, AgentSpec]
    chains: Dict[str, List[str]]
    mode: str = "read"
    timeout: int = DEFAULT_TIMEOUT
    notify: bool = False
    notify_cmd: List[str] = field(default_factory=list)
    path: str = ""


class UsageError(Exception):
    pass


def config_path() -> str:
    explicit = os.environ.get("BATON_CONFIG")
    if explicit:
        return os.path.expanduser(explicit)
    base = os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "baton")
    for name in ("config.toml", "config.json"):
        candidate = os.path.join(base, name)
        if os.path.exists(candidate):
            return candidate
    return ""


def _read_config_file(path: str) -> dict:
    if not path:
        return {}
    with open(path, "rb") as f:
        raw = f.read()
    if path.endswith(".json"):
        return json.loads(raw.decode("utf-8"))
    try:
        import tomllib  # Python 3.11+
    except ImportError:
        try:
            import tomli as tomllib  # the same parser, installable on 3.9 / 3.10
        except ImportError:
            raise UsageError("%s needs Python 3.11+ (or `pip install tomli`) for TOML; "
                             "or write the same structure as config.json" % path)
    return tomllib.loads(raw.decode("utf-8"))


def load_config(path: Optional[str] = None) -> Config:
    path = config_path() if path is None else path
    data = _read_config_file(path)
    defaults = data.get("defaults", {})
    agents: Dict[str, AgentSpec] = {}
    for kind, adapter in ADAPTERS.items():
        if kind != "custom":
            agents[kind] = AgentSpec(name=kind, kind=kind, bin=adapter.bin)
    for name, raw in (data.get("agents") or {}).items():
        raw = dict(raw)
        if "command" in raw:
            kind = "custom"
        else:
            kind = raw.pop("use", name if name in ADAPTERS else "")
            if kind not in ADAPTERS or kind == "custom":
                raise UsageError("agents.%s: set `use` to one of %s, or give a `command`"
                                 % (name, ", ".join(k for k in ADAPTERS if k != "custom")))
        base = agents.get(kind) if kind != "custom" else None
        spec = AgentSpec(name=name, kind=kind, bin=(base.bin if base else ""))
        for key, value in raw.items():
            if key == "use":
                continue
            if not hasattr(spec, key) or key in ("name", "kind"):
                raise UsageError("agents.%s: unknown key `%s`" % (name, key))
            setattr(spec, key, value)
        if kind == "custom":
            if not spec.command:
                raise UsageError("agents.%s: `command` must be a non-empty list" % name)
            spec.bin = spec.bin or spec.command[0]
            spec.command = [spec.bin] + list(spec.command[1:])
        agents[name] = spec
    mode = defaults.get("mode", "read")
    if mode not in MODES:
        raise UsageError("defaults.mode must be one of %s" % ", ".join(MODES))
    notify_cmd = defaults.get("notify_cmd") or []
    if isinstance(notify_cmd, str):
        notify_cmd = shlex.split(notify_cmd)
    return Config(agents=agents, chains=dict(data.get("chains") or {}), mode=mode,
                  timeout=int(defaults.get("timeout", DEFAULT_TIMEOUT)),
                  notify=bool(defaults.get("notify", False)), notify_cmd=list(notify_cmd), path=path)


def resolve_chain(cfg: Config, target: str) -> List[AgentSpec]:
    names: List[str] = []
    for part in [p.strip() for p in target.split(",") if p.strip()]:
        if part in cfg.chains:
            names.extend(cfg.chains[part])
        else:
            names.append(part)
    if not names:
        raise UsageError("no agent given")
    chain = []
    for n in names:
        if n not in cfg.agents:
            raise UsageError("unknown agent `%s` (known: %s)" % (n, ", ".join(sorted(cfg.agents))))
        chain.append(cfg.agents[n])
    return chain


def parse_env_file(path: str) -> Dict[str, str]:
    """Read KEY=VALUE / export KEY="VALUE" lines without executing anything."""
    values: Dict[str, str] = {}
    path = os.path.expanduser(path)
    if not os.path.exists(path):
        return values
    with open(path, encoding="utf-8") as f:
        for line in f:
            m = re.match(r"\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=(.*)$", line)
            if not m:
                continue
            key, value = m.group(1), m.group(2).strip()
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                quoted_single = value[0] == "'"
                value = value[1:-1]
            else:
                quoted_single = False
                value = value.split(" #", 1)[0].strip()
            if not quoted_single:
                value = _expand(value, lambda k: values.get(k, os.environ.get(k)))[0]
            values[key] = value
    return values


def _expand(text: str, lookup: Callable[[str], Optional[str]]) -> Tuple[str, List[str]]:
    missing: List[str] = []

    def sub(m):
        key = m.group(1) or m.group(2)
        value = lookup(key)
        if value is None or value == "":
            missing.append(key)
            return ""
        return value

    return re.sub(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}|\$([A-Za-z_][A-Za-z0-9_]*)", sub, text), missing


def build_env(spec: AgentSpec) -> Tuple[Dict[str, str], List[str]]:
    """The child environment: inherited env, minus unset_env, plus spec.env.

    ${VAR} in spec.env resolves from spec.env_file first, then the inherited env.
    Only the referenced variables leave the env file; the rest never reach the child.
    """
    env = dict(os.environ)
    for key in spec.unset_env:
        env.pop(key, None)
    file_values = parse_env_file(spec.env_file) if spec.env_file else {}
    missing: List[str] = []
    for key, value in spec.env.items():
        expanded, miss = _expand(str(value), lambda k: file_values.get(k, os.environ.get(k)))
        missing.extend(miss)
        env[key] = expanded
    env["BATON_DEPTH"] = str(current_depth() + 1)
    env["BATON_AGENT"] = spec.name
    return env, missing


def current_depth() -> int:
    try:
        return int(os.environ.get("BATON_DEPTH", "0"))
    except ValueError:
        return 0


# --------------------------------------------------------------------------- running

@dataclass
class Attempt:
    agent: str
    status: str
    exit_code: Optional[int]
    seconds: float
    output: str = ""
    detail: str = ""
    tail: str = ""

    def to_dict(self) -> dict:
        return {"agent": self.agent, "status": self.status, "exit_code": self.exit_code,
                "seconds": round(self.seconds, 2), "output": self.output, "detail": self.detail}


@dataclass
class RunOptions:
    mode: str = "read"
    cwd: str = "."
    timeout: int = DEFAULT_TIMEOUT
    model: str = ""
    effort: str = ""
    log_path: str = ""
    job: str = "baton"
    quiet: bool = False
    notify: bool = False
    notify_on_fallback: bool = False
    notify_cmd: List[str] = field(default_factory=list)


def match_banner(text: str, prompt: str, extra: Tuple[str, ...] = ()) -> str:
    """Return the matched unavailable banner, or "" if none.

    The prompt is cut out first: CLIs like codex echo it, and a task *about* a rate-limit
    bug must not read as the agent hitting one.
    """
    if prompt:
        text = text.replace(prompt, "")
    tail = text[-TAIL_CHARS:]
    for pattern in list(UNAVAILABLE_PATTERNS) + list(extra):
        m = re.search(pattern, tail, re.IGNORECASE)
        if m:
            return m.group(0)
    return ""


def _descendants(pid: int) -> List[int]:
    try:
        out = subprocess.run(["ps", "-A", "-o", "pid=,ppid="], capture_output=True, text=True,
                             timeout=10).stdout
    except (OSError, subprocess.SubprocessError):
        return []
    children: Dict[int, List[int]] = {}
    for line in out.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0].isdigit() and parts[1].isdigit():
            children.setdefault(int(parts[1]), []).append(int(parts[0]))
    found, stack = [], [pid]
    while stack:
        for child in children.get(stack.pop(), []):
            found.append(child)
            stack.append(child)
    return found


def kill_tree(proc: subprocess.Popen) -> None:
    """Stop the agent and everything it spawned, including children that left its group."""
    tree = _descendants(proc.pid)
    for sig in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(proc.pid, sig)
        except (ProcessLookupError, PermissionError):
            pass
        for pid in tree:
            try:
                os.kill(pid, sig)
            except (ProcessLookupError, PermissionError):
                pass
        try:
            proc.wait(timeout=2)
            if sig == signal.SIGTERM and not any(_alive(p) for p in tree):
                return
        except subprocess.TimeoutExpired:
            continue


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
        return True
    except (ProcessLookupError, PermissionError):
        return False


def _read(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as f:
            return f.read()
    except OSError:
        return ""


def model_override(value: str, spec: AgentSpec) -> str:
    """`--model ID` applies to every agent; `--model agy=ID,codex=ID` picks per agent."""
    if "=" not in value:
        return value
    for pair in value.split(","):
        name, _, model = pair.partition("=")
        if name.strip() in (spec.name, spec.kind):
            return model.strip()
    return ""


def run_attempt(spec: AgentSpec, prompt: str, opts: RunOptions) -> Attempt:
    adapter = ADAPTERS[spec.kind]
    started = time.time()
    where = shutil.which(spec.bin) if spec.bin else None
    if not where:
        status = SKIPPED if spec.optional else CONFIG_ERROR
        hint = "" if spec.optional else " (install it, or set agents.%s.bin)" % spec.name
        return Attempt(spec.name, status, None, 0.0, detail="`%s` not found on PATH%s" % (spec.bin, hint))
    env, missing = build_env(spec)
    if missing:
        status = SKIPPED if spec.optional else CONFIG_ERROR
        return Attempt(spec.name, status, None, 0.0,
                       detail="env not set: %s (referenced by agents.%s.env)" % (", ".join(sorted(set(missing))), spec.name))

    model = model_override(opts.model, spec) or spec.model
    effort = opts.effort or spec.effort
    run_spec = AgentSpec(**{**spec.__dict__, "bin": where, "model": model, "effort": effort})
    timeout = spec.timeout if spec.timeout is not None else opts.timeout
    cwd = os.path.abspath(opts.cwd)
    tmp = tempfile.mkdtemp(prefix="baton-")
    try:
        argv, last_file = adapter.build(run_spec, prompt, opts.mode, cwd, tmp)
        out_path, err_path = os.path.join(tmp, "stdout"), os.path.join(tmp, "stderr")
        extra = tuple(adapter.patterns) + tuple(spec.patterns)
        with open(out_path, "w") as out_f, open(err_path, "w") as err_f:
            try:
                # stdin is closed on purpose: `codex exec` waits on a non-tty stdin forever.
                proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                        stdout=out_f, stderr=err_f, start_new_session=True)
            except OSError as exc:
                return Attempt(spec.name, CONFIG_ERROR, None, time.time() - started,
                               detail="cannot start %s: %s" % (where, exc))
            stopped = ""
            while True:
                try:
                    proc.wait(timeout=POLL_SECONDS)
                    break
                except subprocess.TimeoutExpired:
                    pass
                elapsed = time.time() - started
                if timeout and elapsed >= timeout:
                    stopped = "timeout after %ds" % timeout
                    kill_tree(proc)
                    break
                if adapter.watch_live:
                    banner = match_banner(_read(out_path) + "\n" + _read(err_path), prompt, extra)
                    if banner:
                        stopped = banner
                        kill_tree(proc)
                        break
            code = proc.wait()
        stdout, stderr = _read(out_path), _read(err_path)
        if code < 0:
            code = 128 - code
        seconds = time.time() - started
        tail = (stdout + ("\n" + stderr if stderr.strip() else "")).strip()
        if stopped.startswith("timeout"):
            return Attempt(spec.name, UNAVAILABLE, code, seconds, detail=stopped, tail=tail)
        answer, is_error, note = adapter.parse(stdout) if adapter.parse else (stdout, False, "")
        if last_file and os.path.exists(last_file) and _read(last_file).strip():
            answer = _read(last_file)
        answer = answer.strip()
        if code == 0 and not stopped and not is_error:
            for pattern in adapter.fail_patterns:
                if re.search(pattern, stdout + "\n" + stderr, re.IGNORECASE | re.MULTILINE):
                    return Attempt(spec.name, FAILED, 1, seconds, output=answer, tail=tail,
                                   detail=note or "%s was denied a tool it needs in %s mode; try --mode edit"
                                   % (spec.name, opts.mode))
            if not answer:
                # Exit 0 with nothing to show is not a success anyone can use.
                return Attempt(spec.name, FAILED, 1, seconds, tail=tail,
                               detail=note or "exited 0 without an answer")
            return Attempt(spec.name, OK, 0, seconds, output=answer, tail=tail)
        if code in (126, 127, EX_CONFIG):
            return Attempt(spec.name, CONFIG_ERROR, code, seconds,
                           detail="exit %d: the agent could not run here" % code, tail=tail)
        banner = stopped or match_banner(stdout + "\n" + stderr, prompt, extra)
        if banner:
            return Attempt(spec.name, UNAVAILABLE, code, seconds, detail=banner, tail=tail)
        return Attempt(spec.name, FAILED, code if code else 1, seconds,
                       output=answer, detail="exit %d" % (code if code else 1), tail=tail)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def log_line(opts: RunOptions, message: str) -> None:
    if not opts.log_path:
        return
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    with open(os.path.expanduser(opts.log_path), "a", encoding="utf-8") as f:
        f.write("%s baton[%s] %s\n" % (stamp, opts.job, message))


def say(opts: RunOptions, message: str) -> None:
    if not opts.quiet:
        sys.stderr.write("baton ▸ %s\n" % message)
        sys.stderr.flush()


def notify(opts: RunOptions, title: str, body: str) -> None:
    if not opts.notify:
        return
    cmd = list(opts.notify_cmd) or shlex.split(os.environ.get("BATON_NOTIFY_CMD", ""))
    try:
        if cmd:
            if any("{title}" in c or "{body}" in c for c in cmd):
                argv = [c.replace("{title}", title).replace("{body}", body) for c in cmd]
            else:
                argv = cmd + [title, body]
        elif sys.platform == "darwin":
            argv = ["osascript", "-e", "on run argv", "-e",
                    'display notification (item 2 of argv) with title (item 1 of argv) sound name "Basso"',
                    "-e", "end run", title, body]
        elif shutil.which("notify-send"):
            argv = ["notify-send", "-u", "critical", title, body]
        else:
            return
        subprocess.run(argv, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL, timeout=15)
    except (OSError, subprocess.SubprocessError):
        pass


def run_chain(chain: List[AgentSpec], prompt: str, opts: RunOptions) -> Tuple[int, List[Attempt]]:
    attempts: List[Attempt] = []
    log_line(opts, "start cwd=%s chain=%s mode=%s" % (os.path.abspath(opts.cwd),
                                                      ",".join(s.name for s in chain), opts.mode))
    for index, spec in enumerate(chain):
        log_line(opts, "provider=%s status=start" % spec.name)
        if not ADAPTERS[spec.kind].enforces_mode and not (spec.kind == "custom" and spec.mode_args):
            say(opts, "%s has no headless permission flags; --mode %s is not enforced" % (spec.name, opts.mode))
        attempt = run_attempt(spec, prompt, opts)
        attempts.append(attempt)
        if attempt.tail and opts.log_path:
            with open(os.path.expanduser(opts.log_path), "a", encoding="utf-8") as f:
                f.write(attempt.tail + "\n")
        nxt = chain[index + 1].name if index + 1 < len(chain) else ""
        detail = (" (%s)" % attempt.detail) if attempt.detail else ""
        if attempt.status == OK:
            log_line(opts, "provider=%s status=success" % spec.name)
            say(opts, "%s ✓ ok · %.1fs" % (spec.name, attempt.seconds))
            return 0, attempts
        if attempt.status == CONFIG_ERROR:
            log_line(opts, "provider=%s status=config_error fallback=no%s" % (spec.name, detail))
            say(opts, "%s ✗ config error%s, not falling back" % (spec.name, detail))
            notify(opts, "baton: %s is misconfigured" % spec.name,
                   "%s did not run: %s. Fix the setup; nothing fell back." % (opts.job, attempt.detail))
            return EX_CONFIG, attempts
        if attempt.status == FAILED:
            log_line(opts, "provider=%s status=failed exit=%s fallback=no" % (spec.name, attempt.exit_code))
            say(opts, "%s ✗ failed%s · %.1fs, not falling back" % (spec.name, detail, attempt.seconds))
            code = attempt.exit_code or 1
            return (1 if code in (EX_UNAVAILABLE, EX_CONFIG) else code), attempts
        verb = "skipped" if attempt.status == SKIPPED else "unavailable"
        if nxt:
            log_line(opts, "provider=%s status=%s fallback=%s%s" % (spec.name, verb, nxt, detail))
            say(opts, "%s ⤳ %s%s → handing the baton to %s" % (spec.name, verb, detail, nxt))
            if opts.notify_on_fallback and attempt.status == UNAVAILABLE:
                notify(opts, "baton: %s fell back to %s" % (spec.name, nxt),
                       "%s: %s was unavailable%s" % (opts.job, spec.name, detail))
        else:
            log_line(opts, "provider=%s status=%s final=failed%s" % (spec.name, verb, detail))
            say(opts, "%s ⤳ %s%s, and no agent is left" % (spec.name, verb, detail))
    notify(opts, "baton: every agent was unavailable",
           "%s did not run: %s" % (opts.job, "; ".join("%s %s" % (a.agent, a.detail or a.status) for a in attempts)))
    return EX_UNAVAILABLE, attempts


def run_fanout(targets: List[str], cfg: Config, prompt: str, opts: RunOptions):
    results: List[Optional[Tuple[int, List[Attempt]]]] = [None] * len(targets)

    def worker(i, target):
        try:
            results[i] = run_chain(resolve_chain(cfg, target), prompt, opts)
        except UsageError as exc:
            results[i] = (EX_USAGE, [Attempt(target, CONFIG_ERROR, None, 0.0, detail=str(exc))])

    threads = [threading.Thread(target=worker, args=(i, t), daemon=True) for i, t in enumerate(targets)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    return [(targets[i], r[0], r[1]) for i, r in enumerate(results) if r is not None]


# --------------------------------------------------------------------------- inspection

def agent_version(spec: AgentSpec) -> str:
    where = shutil.which(spec.bin) if spec.bin else None
    if not where:
        return ""
    args = ADAPTERS[spec.kind].version_args if spec.kind != "custom" else ("--version",)
    try:
        out = subprocess.run([where, *args], capture_output=True, text=True, timeout=15,
                             stdin=subprocess.DEVNULL)
        text = (out.stdout or out.stderr).strip().splitlines()
        return text[0][:60] if text else "?"
    except (OSError, subprocess.SubprocessError):
        return "?"


def describe_agents(cfg: Config) -> List[dict]:
    rows = []
    for name, spec in cfg.agents.items():
        where = shutil.which(spec.bin) if spec.bin else None
        rows.append({"name": name, "kind": spec.kind, "label": ADAPTERS[spec.kind].label,
                     "bin": where or spec.bin, "installed": bool(where),
                     "version": agent_version(spec) if where else "", "model": spec.model})
    return rows


# --------------------------------------------------------------------------- MCP server

MCP_TOOLS = [
    {"name": "list_agents",
     "description": "List the coding agents baton can hand work to, with install status and version.",
     "inputSchema": {"type": "object", "properties": {}}},
    {"name": "ask_agent",
     "description": ("Hand one task to another coding agent CLI (claude, codex, agy, grok, kimi, or a "
                     "configured one) and return its final answer. `agent` may be a comma-separated "
                     "fallback chain such as 'claude,codex'. Write a self-contained prompt: the other "
                     "agent sees nothing of this conversation."),
     "inputSchema": {"type": "object", "required": ["agent", "prompt"], "properties": {
         "agent": {"type": "string"},
         "prompt": {"type": "string"},
         "cwd": {"type": "string", "description": "Working directory, default: the server's cwd"},
         "mode": {"type": "string", "enum": list(MODES), "default": "read"},
         "model": {"type": "string"},
         "timeout": {"type": "integer", "description": "Seconds, 0 = no limit"}}}},
    {"name": "ask_agents",
     "description": ("Send the same prompt to several agents in parallel and return every answer, "
                     "for second opinions and cross-checks."),
     "inputSchema": {"type": "object", "required": ["agents", "prompt"], "properties": {
         "agents": {"type": "array", "items": {"type": "string"}},
         "prompt": {"type": "string"},
         "cwd": {"type": "string"},
         "mode": {"type": "string", "enum": list(MODES), "default": "read"},
         "timeout": {"type": "integer"}}}},
]


def _format_attempts(target: str, code: int, attempts: List[Attempt]) -> str:
    final = attempts[-1] if attempts else None
    lines = ["## %s · %s" % (target, final.status if final else "no attempt")]
    for a in attempts[:-1]:
        lines.append("- %s %s %s" % (a.agent, a.status, a.detail))
    if final:
        if final.status == OK:
            lines += ["(answered by %s in %.1fs)" % (final.agent, final.seconds), "", final.output]
        else:
            lines += ["%s: %s" % (final.agent, final.detail), "", final.tail[-3000:]]
    return "\n".join(lines).strip()


def mcp_serve(cfg: Config) -> int:
    lock = threading.Lock()

    def send(obj):
        with lock:
            sys.stdout.write(json.dumps(obj, ensure_ascii=False) + "\n")
            sys.stdout.flush()

    def opts_from(args: dict) -> RunOptions:
        mode = args.get("mode") or cfg.mode
        if mode not in MODES:
            raise UsageError("mode must be one of %s" % ", ".join(MODES))
        timeout = args.get("timeout")
        return RunOptions(mode=mode, cwd=os.path.expanduser(args.get("cwd") or os.getcwd()),
                          timeout=cfg.timeout if timeout is None else int(timeout),
                          model=args.get("model") or "", quiet=True, job="mcp",
                          notify=cfg.notify, notify_cmd=cfg.notify_cmd)

    def call(msg_id, name, args):
        try:
            if name == "list_agents":
                rows = describe_agents(cfg)
                text = "\n".join("%-14s %-24s %s %s" % (r["name"], r["label"],
                                                        "installed " + r["version"] if r["installed"] else "missing",
                                                        ("model=" + r["model"]) if r["model"] else "")
                                 for r in rows)
                result, is_error = text, False
            elif name == "ask_agent":
                code, attempts = run_chain(resolve_chain(cfg, args["agent"]), args["prompt"], opts_from(args))
                result, is_error = _format_attempts(args["agent"], code, attempts), code != 0
            elif name == "ask_agents":
                runs = run_fanout(list(args["agents"]), cfg, args["prompt"], opts_from(args))
                result = "\n\n".join(_format_attempts(t, c, a) for t, c, a in runs)
                is_error = all(c != 0 for _, c, _ in runs)
            else:
                send({"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32602, "message": "unknown tool " + name}})
                return
        except (UsageError, KeyError) as exc:
            result, is_error = "baton: %s" % exc, True
        send({"jsonrpc": "2.0", "id": msg_id,
              "result": {"content": [{"type": "text", "text": result}], "isError": is_error}})

    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            msg = json.loads(line)
        except ValueError:
            send({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "parse error"}})
            continue
        method, msg_id = msg.get("method"), msg.get("id")
        if method == "initialize":
            requested = (msg.get("params") or {}).get("protocolVersion") or "2025-06-18"
            send({"jsonrpc": "2.0", "id": msg_id, "result": {
                "protocolVersion": requested, "capabilities": {"tools": {}},
                "serverInfo": {"name": "baton", "version": VERSION}}})
        elif method == "tools/list":
            send({"jsonrpc": "2.0", "id": msg_id, "result": {"tools": MCP_TOOLS}})
        elif method == "tools/call":
            params = msg.get("params") or {}
            threading.Thread(target=call, args=(msg_id, params.get("name"), params.get("arguments") or {}),
                             daemon=True).start()
        elif method == "ping":
            send({"jsonrpc": "2.0", "id": msg_id, "result": {}})
        elif msg_id is not None:
            send({"jsonrpc": "2.0", "id": msg_id, "error": {"code": -32601, "message": "method not found"}})
    return 0


# --------------------------------------------------------------------------- CLI

def read_prompt(args) -> str:
    if args.prompt_file:
        if args.prompt_file == "-":
            return sys.stdin.read()
        with open(os.path.expanduser(args.prompt_file), encoding="utf-8") as f:
            return f.read()
    if args.prompt and args.prompt != ["-"]:
        return " ".join(args.prompt)
    if args.prompt == ["-"] or not sys.stdin.isatty():
        return sys.stdin.read()
    return ""


def add_run_flags(p: argparse.ArgumentParser) -> None:
    p.add_argument("prompt", nargs="*", help="the task; omit to read -f FILE or stdin")
    p.add_argument("-f", "--prompt-file", help="read the task from FILE (- for stdin)")
    p.add_argument("-C", "--cwd", default=".", help="working directory for the agent")
    p.add_argument("-m", "--mode", choices=MODES, help="read (default): no edits; edit: workspace edits; "
                                                       "yolo: skip every permission prompt")
    p.add_argument("--model", default="", help="model id for every agent, or per agent: agy=ID,codex=ID")
    p.add_argument("--effort", default="", help="reasoning effort, where the agent supports it")
    p.add_argument("-t", "--timeout", type=int, help="seconds per attempt, 0 = no limit (default 1800)")
    p.add_argument("--json", action="store_true", help="print a JSON result instead of the answer")
    p.add_argument("-q", "--quiet", action="store_true", help="no progress lines on stderr")
    p.add_argument("--log", default="", help="append status lines and raw output to FILE")
    p.add_argument("--job", default="baton", help="job name used in logs and alerts")
    p.add_argument("--notify", action="store_true", help="desktop alert on config errors and total outage")
    p.add_argument("--notify-on-fallback", action="store_true", help="also alert whenever a fallback happens")


def make_opts(args, cfg: Config) -> RunOptions:
    return RunOptions(mode=args.mode or cfg.mode, cwd=args.cwd,
                      timeout=cfg.timeout if args.timeout is None else args.timeout,
                      model=args.model, effort=args.effort, log_path=args.log, job=args.job,
                      quiet=args.quiet, notify=args.notify or args.notify_on_fallback or cfg.notify
                      or os.environ.get("BATON_NOTIFY") == "1",
                      notify_on_fallback=args.notify_on_fallback, notify_cmd=cfg.notify_cmd)


def cmd_run(args, cfg: Config) -> int:
    prompt = read_prompt(args)
    if not prompt.strip():
        raise UsageError("empty prompt: pass it as an argument, with -f FILE, or on stdin")
    if not os.path.isdir(args.cwd):
        raise UsageError("cwd does not exist: %s" % args.cwd)
    opts = make_opts(args, cfg)
    code, attempts = run_chain(resolve_chain(cfg, args.agent), prompt, opts)
    final = attempts[-1]
    if args.json:
        print(json.dumps({"status": final.status, "exit_code": code, "agent": final.agent,
                          "output": final.output, "attempts": [a.to_dict() for a in attempts]},
                         ensure_ascii=False, indent=2))
    elif final.status == OK:
        print(final.output)
    elif final.tail:
        sys.stderr.write(final.tail[-4000:] + "\n")
    return code


def cmd_fanout(args, cfg: Config) -> int:
    prompt = read_prompt(args)
    if not prompt.strip():
        raise UsageError("empty prompt")
    targets = [t.strip() for t in args.agents.split(",") if t.strip()]
    runs = run_fanout(targets, cfg, prompt, make_opts(args, cfg))
    if args.json:
        print(json.dumps([{"target": t, "exit_code": c, "status": a[-1].status, "agent": a[-1].agent,
                           "output": a[-1].output, "attempts": [x.to_dict() for x in a]}
                          for t, c, a in runs], ensure_ascii=False, indent=2))
    else:
        for target, code, attempts in runs:
            final = attempts[-1]
            head = "━━ %s · %s · %.1fs " % (final.agent, final.status, final.seconds)
            print(head + "━" * max(3, 60 - len(head)))
            print(final.output if final.status == OK else (final.detail + "\n" + final.tail[-2000:]).strip())
            print()
    return 0 if any(c == 0 for _, c, _ in runs) else max(c for _, c, _ in runs)


def cmd_agents(args, cfg: Config) -> int:
    rows = describe_agents(cfg)
    if args.ping:
        names = [r["name"] for r in rows if r["installed"]]
        opts = RunOptions(mode="read", cwd=tempfile.mkdtemp(prefix="baton-ping-"), timeout=args.timeout,
                          quiet=True)
        runs = run_fanout(names, cfg, "Reply with exactly one word: pong", opts)
        shutil.rmtree(opts.cwd, ignore_errors=True)
        pings = {t: a[-1] for t, _, a in runs}
        for r in rows:
            p = pings.get(r["name"])
            r["ping"] = ("%s %.1fs" % (p.status, p.seconds) + ("" if p.status == OK else " · " + p.detail)) if p else ""
    if args.json:
        print(json.dumps(rows, ensure_ascii=False, indent=2))
        return 0
    print("%-14s %-24s %-28s %s" % ("AGENT", "CLI", "VERSION", "PING" if args.ping else "MODEL"))
    for r in rows:
        version = r["version"] if r["installed"] else "✗ not installed"
        print("%-14s %-24s %-28s %s" % (r["name"], r["label"], version[:28],
                                         r.get("ping", "") if args.ping else (r["model"] or "-")))
    if cfg.chains:
        print()
        for name, members in cfg.chains.items():
            print("chain %-8s %s" % (name, " → ".join(members)))
    print("\nconfig: %s" % (cfg.path or "none (built-in defaults)"))
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="baton", description=__doc__.split("\n\n")[0],
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("-V", "--version", action="version", version="baton " + VERSION)
    parser.add_argument("--config", help="config file (default ~/.config/baton/config.toml)")
    sub = parser.add_subparsers(dest="command")
    p_run = sub.add_parser("run", help="hand a task to one agent or a fallback chain")
    p_run.add_argument("agent", help="agent name, chain name, or a,b,c fallback chain")
    add_run_flags(p_run)
    p_fan = sub.add_parser("fanout", help="send one task to several agents in parallel")
    p_fan.add_argument("agents", help="comma-separated agents, e.g. claude,codex,agy")
    add_run_flags(p_fan)
    p_ag = sub.add_parser("agents", help="list agents, versions and config")
    p_ag.add_argument("--ping", action="store_true", help="send each installed agent a one-word prompt")
    p_ag.add_argument("--json", action="store_true")
    p_ag.add_argument("-t", "--timeout", type=int, default=180)
    sub.add_parser("mcp", help="serve list_agents / ask_agent / ask_agents over MCP stdio")
    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    # Python < 3.12 cannot put a nargs="*" positional after options ("run codex --mode edit fix it"),
    # so leftover words are folded back into the prompt; leftover flags are still errors.
    args, extra = parser.parse_known_args(argv)
    if extra:
        flags = [e for e in extra if re.match(r"^--?[A-Za-z][\w-]*(=.*)?$", e)]
        if flags or args.command not in ("run", "fanout"):
            parser.error("unrecognized arguments: %s" % " ".join(flags or extra))
        args.prompt = list(args.prompt or []) + extra
    if not args.command:
        parser.print_help()
        return EX_USAGE
    try:
        if args.command in ("run", "fanout") and current_depth() >= MAX_DEPTH:
            raise UsageError("refusing to nest deeper than BATON_MAX_DEPTH=%d (an agent called baton "
                             "which called an agent which called baton...)" % MAX_DEPTH)
        cfg = load_config(os.path.expanduser(args.config) if args.config else None)
        if args.command == "run":
            return cmd_run(args, cfg)
        if args.command == "fanout":
            return cmd_fanout(args, cfg)
        if args.command == "agents":
            return cmd_agents(args, cfg)
        if args.command == "mcp":
            return mcp_serve(cfg)
    except UsageError as exc:
        sys.stderr.write("baton: %s\n" % exc)
        return EX_USAGE
    except KeyboardInterrupt:
        return 130
    return EX_USAGE


if __name__ == "__main__":
    sys.exit(main())
