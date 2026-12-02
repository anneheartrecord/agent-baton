"""Behaviour tests for baton. Real agent CLIs are replaced by tests/stub_agent.py.

Run: python3 -m unittest discover -s tests -v
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
BATON = os.path.join(ROOT, "baton.py")
STUB = os.path.join(HERE, "stub_agent.py")
sys.path.insert(0, ROOT)
import baton  # noqa: E402


class BatonCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="baton-test-")
        os.chmod(STUB, 0o755)
        self.spec = {}
        self.env_file = os.path.join(self.tmp, "secrets.env")
        with open(self.env_file, "w") as f:
            f.write('export RELAY_TOKEN="relay-secret"\nexport UNRELATED_SECRET="do-not-leak"\n')
        self.notify_file = os.path.join(self.tmp, "notified.txt")
        notifier = os.path.join(self.tmp, "notify.sh")
        with open(notifier, "w") as f:
            f.write('#!/bin/sh\nprintf "%%s | %%s\\n" "$1" "$2" >> "%s"\n' % self.notify_file)
        os.chmod(notifier, 0o755)
        self.config = {
            "defaults": {"notify_cmd": [notifier, "{title}", "{body}"]},
            "agents": {
                name: {"bin": STUB, "env": {"STUB_NAME": name}}
                for name in ("claude", "codex", "agy", "grok", "kimi")
            },
        }
        self.config["agents"]["claude-relay"] = {
            "use": "claude", "bin": STUB, "optional": True, "env_file": self.env_file,
            "env": {"STUB_NAME": "claude-relay", "ANTHROPIC_AUTH_TOKEN": "${RELAY_TOKEN}"},
            "unset_env": ["ANTHROPIC_API_KEY"]}

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def record(self, name):
        return os.path.join(self.tmp, "%s.calls" % name)

    def calls(self, name):
        path = self.record(name)
        if not os.path.exists(path):
            return []
        with open(path) as f:
            return [json.loads(line) for line in f]

    def stub(self, name, **behaviour):
        behaviour.setdefault("record", self.record(name))
        self.spec[name] = behaviour

    def baton(self, *args, env=None, timeout=60):
        spec_path = os.path.join(self.tmp, "spec.json")
        cfg_path = os.path.join(self.tmp, "config.json")
        with open(spec_path, "w") as f:
            json.dump(self.spec, f)
        with open(cfg_path, "w") as f:
            json.dump(self.config, f)
        full_env = {**os.environ, "STUB_SPEC": spec_path, "BATON_POLL_SECONDS": "0.1"}
        full_env.pop("BATON_DEPTH", None)
        full_env.update(env or {})
        return subprocess.run([sys.executable, BATON, "--config", cfg_path, *args], cwd=self.tmp,
                              env=full_env, capture_output=True, text=True, timeout=timeout,
                              stdin=subprocess.DEVNULL)

    def notified(self):
        if not os.path.exists(self.notify_file):
            return ""
        with open(self.notify_file) as f:
            return f.read()


class ChainTests(BatonCase):
    def test_success_prints_answer_and_stops(self):
        self.stub("claude", json_result="hello from claude")
        self.stub("codex", last_message="never")
        r = self.baton("run", "claude,codex", "say hi")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "hello from claude")
        self.assertEqual(self.calls("codex"), [])

    def test_quota_banner_hands_off_to_next_agent(self):
        self.stub("claude", stdout="You've hit your weekly limit · resets Mon", exit=1)
        self.stub("codex", last_message="codex did it")
        r = self.baton("run", "claude,codex", "task")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "codex did it")
        self.assertIn("handing the baton to codex", r.stderr)

    def test_session_limit_banner_hands_off(self):
        self.stub("claude", stdout="You've hit your session limit · resets 11:50pm", exit=1)
        self.stub("codex", last_message="ok")
        r = self.baton("run", "claude,codex", "task")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.calls("codex")), 1)

    def test_session_limit_quoted_from_an_issue_is_a_task_failure(self):
        self.stub("claude", stdout="The issue says: You've hit your session limit. I could not fix it.", exit=1)
        self.stub("codex", last_message="should not run")
        r = self.baton("run", "claude,codex", "task")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.calls("codex"), [])

    def test_bare_outage_words_in_a_failure_do_not_hand_off(self):
        self.stub("claude", stdout="quota rate limit authentication overloaded 429 in the issue", exit=1)
        self.stub("codex", last_message="should not run")
        r = self.baton("run", "claude,codex", "task")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.calls("codex"), [])

    def test_bare_outage_words_in_a_success_are_just_an_answer(self):
        self.stub("claude", json_result="fixed the rate limit and quota handling")
        r = self.baton("run", "claude,codex", "task")
        self.assertEqual(r.returncode, 0)
        self.assertIn("rate limit", r.stdout)

    def test_agy_quota_hands_off(self):
        self.stub("agy", stdout=json.dumps({"status": "ERROR", "response": "",
                                            "error": "Individual quota reached. Resets in 1h14m30s."}),
                  stderr='AGY_ERROR: {"short_error":"RESOURCE_EXHAUSTED (code 429): Individual quota reached."}',
                  exit=3)
        self.stub("claude", json_result="claude took over")
        r = self.baton("run", "agy,claude", "task")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "claude took over")

    def test_connection_drop_hands_off(self):
        self.stub("claude", stderr="API Error: Connection closed mid-response", exit=1)
        self.stub("codex", last_message="ok")
        r = self.baton("run", "claude,codex", "task")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_task_failure_passes_the_exit_code_through(self):
        self.stub("agy", stdout="tests are red", exit=3)
        self.stub("claude", json_result="should not run")
        r = self.baton("run", "agy,claude", "task")
        self.assertEqual(r.returncode, 3)
        self.assertEqual(self.calls("claude"), [])

    def test_prompt_echo_is_not_read_as_an_outage(self):
        prompt = "Fix the bug where users see 'usage limit reached' too early"
        self.stub("codex", echo_prompt=True, stdout="could not reproduce", exit=2)
        self.stub("claude", json_result="should not run")
        r = self.baton("run", "codex,claude", prompt)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertEqual(self.calls("claude"), [])

    def test_everything_unavailable_exits_75_and_alerts(self):
        self.stub("claude", stdout="Claude AI usage limit reached", exit=1)
        self.stub("codex", stderr="stream disconnected before completion", exit=1)
        r = self.baton("run", "claude,codex", "--notify", "task")
        self.assertEqual(r.returncode, baton.EX_UNAVAILABLE, r.stderr)
        self.assertIn("every agent was unavailable", self.notified())


class ConfigErrorTests(BatonCase):
    def test_missing_binary_is_loud_and_never_falls_back(self):
        self.config["agents"]["claude"]["bin"] = "/nonexistent/claude"
        self.stub("codex", last_message="codex is healthy but must not be used")
        r = self.baton("run", "claude,codex", "--notify", "task")
        self.assertEqual(r.returncode, baton.EX_CONFIG)
        self.assertEqual(self.calls("codex"), [])
        self.assertIn("misconfigured", self.notified())

    def test_exit_127_from_the_agent_is_a_config_error(self):
        self.stub("claude", stderr="env: node: No such file or directory", exit=127)
        self.stub("codex", last_message="must not run")
        r = self.baton("run", "claude,codex", "task")
        self.assertEqual(r.returncode, baton.EX_CONFIG)
        self.assertEqual(self.calls("codex"), [])

    def test_unknown_agent_is_a_usage_error(self):
        r = self.baton("run", "nope", "task")
        self.assertEqual(r.returncode, baton.EX_USAGE)
        self.assertIn("unknown agent", r.stderr)

    def test_nesting_guard(self):
        r = self.baton("run", "claude", "task", env={"BATON_DEPTH": "2"})
        self.assertEqual(r.returncode, baton.EX_USAGE)
        self.assertIn("nest", r.stderr)

    def test_child_sees_depth(self):
        self.stub("claude", json_result="ok")
        self.baton("run", "claude", "task")
        self.assertEqual(self.calls("claude")[0]["env"]["BATON_DEPTH"], "1")


class RelayTests(BatonCase):
    def test_official_down_relay_answers(self):
        self.stub("claude", stdout="You've hit your session limit · resets 9pm", exit=1)
        self.stub("claude-relay", json_result="relay answer")
        self.stub("codex", last_message="should not run")
        r = self.baton("run", "claude,claude-relay,codex", "task")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "relay answer")
        self.assertEqual(self.calls("codex"), [])
        relay_env = self.calls("claude-relay")[0]["env"]
        self.assertEqual(relay_env["ANTHROPIC_AUTH_TOKEN"], "relay-secret")

    def test_official_and_relay_down_codex_answers(self):
        self.stub("claude", stdout="You've hit your usage limit", exit=1)
        self.stub("claude-relay", stdout="API Error: 503 No available channel", exit=1)
        self.stub("codex", last_message="last line of defence")
        r = self.baton("run", "claude,claude-relay,codex", "task")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "last line of defence")

    def test_optional_relay_without_token_is_skipped(self):
        with open(self.env_file, "w") as f:
            f.write("export SOMETHING_ELSE=1\n")
        self.stub("claude", stdout="You've hit your daily limit", exit=1)
        self.stub("claude-relay", json_result="must not run")
        self.stub("codex", last_message="ok")
        r = self.baton("run", "claude,claude-relay,codex", "task", env={"RELAY_TOKEN": ""})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls("claude-relay"), [])
        self.assertIn("skipped", r.stderr)

    def test_env_file_values_stay_out_of_other_agents(self):
        self.stub("claude", stdout="You've hit your weekly limit", exit=1)
        self.stub("claude-relay", stdout="API Error: 500", exit=1)
        self.stub("codex", last_message="ok")
        self.baton("run", "claude,claude-relay,codex", "task")
        self.assertNotIn("UNRELATED_SECRET", self.calls("codex")[0]["env"])
        self.assertNotIn("UNRELATED_SECRET", self.calls("claude-relay")[0]["env"])

    def test_unset_env_is_removed(self):
        self.stub("claude", stdout="usage limit reached", exit=1)
        self.stub("claude-relay", json_result="ok")
        self.baton("run", "claude,claude-relay", "task", env={"ANTHROPIC_API_KEY": "official"})
        self.assertEqual(self.calls("claude")[0]["env"].get("ANTHROPIC_API_KEY"), "official")
        self.assertNotIn("ANTHROPIC_API_KEY", self.calls("claude-relay")[0]["env"])


class ProcessTests(BatonCase):
    def test_banner_on_a_hung_agent_stops_it_early(self):
        self.stub("claude", stdout="You've hit your weekly limit", hang=True)
        self.stub("codex", last_message="ok")
        start = time.time()
        r = self.baton("run", "claude,codex", "-t", "120", "task")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertLess(time.time() - start, 20)

    def test_timeout_kills_the_whole_tree_and_hands_off(self):
        pid_file = os.path.join(self.tmp, "child.pid")
        self.stub("claude", spawn_child=pid_file, hang=True)
        self.stub("codex", last_message="ok")
        r = self.baton("run", "claude,codex", "-t", "2", "task")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("timeout", r.stderr)
        with open(pid_file) as f:
            child = int(f.read())
        time.sleep(0.5)
        alive = subprocess.run(["ps", "-o", "stat=", "-p", str(child)], capture_output=True, text=True).stdout.strip()
        self.assertTrue(alive == "" or alive.startswith("Z"), "child %d still running: %r" % (child, alive))

    def test_fanout_runs_in_parallel(self):
        self.stub("claude", json_result="A", sleep=1.5)
        self.stub("codex", last_message="B", sleep=1.5)
        self.stub("agy", stdout="C broke", exit=1, sleep=1.5)
        start = time.time()
        r = self.baton("fanout", "claude,codex,agy", "question")
        elapsed = time.time() - start
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertLess(elapsed, 4.0)
        for text in ("━━ claude · ok", "━━ codex · ok", "━━ agy · failed"):
            self.assertIn(text, r.stdout)

    def test_agy_permission_refusal_is_not_an_answer(self):
        self.stub("agy", stdout='jetski: no output produced — a tool required the "command" permission')
        r = self.baton("run", "agy", "task")
        self.assertEqual(r.returncode, 1)
        self.assertIn("--mode edit", r.stderr)

    def test_agy_json_answer_and_denied_tools(self):
        self.stub("agy", stdout=json.dumps({"status": "SUCCESS", "response": "agy says hi"}))
        r = self.baton("run", "agy", "task")
        self.assertEqual((r.returncode, r.stdout.strip()), (0, "agy says hi"))
        self.stub("agy", stdout=json.dumps({"status": "SUCCESS", "response": "",
                                            "denied_actions": [{"action": "command", "display_name": "Bash"}]}),
                  stderr="jetski: no output produced")
        r = self.baton("run", "agy", "task")
        self.assertEqual(r.returncode, 1)
        self.assertIn("denied Bash", r.stderr)

    def test_exit_zero_without_an_answer_is_a_failure(self):
        self.stub("codex", stdout="")
        r = self.baton("run", "codex", "task")
        self.assertEqual(r.returncode, 1)
        self.assertIn("without an answer", r.stderr)

    def test_per_agent_model_override(self):
        self.stub("claude", stdout="usage limit reached", exit=1)
        self.stub("codex", last_message="ok")
        self.baton("run", "claude,codex", "--model", "codex=gpt-x,agy=gem", "task")
        self.assertNotIn("--model", self.calls("claude")[0]["argv"])
        argv = self.calls("codex")[0]["argv"]
        self.assertEqual(argv[argv.index("-m") + 1], "gpt-x")

    def test_json_output(self):
        self.stub("claude", stdout="usage limit reached", exit=1)
        self.stub("codex", last_message="fine")
        r = self.baton("run", "claude,codex", "--json", "task")
        data = json.loads(r.stdout)
        self.assertEqual(data["status"], "ok")
        self.assertEqual(data["agent"], "codex")
        self.assertEqual([a["status"] for a in data["attempts"]], ["unavailable", "ok"])

    def test_log_file_lines(self):
        log = os.path.join(self.tmp, "run.log")
        self.stub("claude", stdout="usage limit reached", exit=1)
        self.stub("codex", last_message="fine")
        self.baton("run", "claude,codex", "--log", log, "--job", "nightly", "task")
        with open(log) as f:
            text = f.read()
        self.assertIn("baton[nightly] provider=claude status=unavailable fallback=codex", text)
        self.assertIn("baton[nightly] provider=codex status=success", text)

    def test_prompt_from_file_and_named_chain(self):
        self.config["chains"] = {"nightly": ["claude", "codex"]}
        task = os.path.join(self.tmp, "task.md")
        with open(task, "w") as f:
            f.write("--flag-looking task")
        self.stub("claude", stdout="usage limit reached", exit=1)
        self.stub("codex", last_message="done")
        r = self.baton("run", "nightly", "-f", task)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.calls("codex")[0]["argv"][-1], " --flag-looking task")


class McpTests(BatonCase):
    def test_initialize_list_and_call(self):
        self.stub("claude", json_result="answer via mcp")
        spec_path = os.path.join(self.tmp, "spec.json")
        cfg_path = os.path.join(self.tmp, "config.json")
        with open(spec_path, "w") as f:
            json.dump(self.spec, f)
        with open(cfg_path, "w") as f:
            json.dump(self.config, f)
        env = {**os.environ, "STUB_SPEC": spec_path, "BATON_POLL_SECONDS": "0.1"}
        msgs = [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2025-06-18"}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call",
             "params": {"name": "ask_agent", "arguments": {"agent": "claude", "prompt": "hi", "cwd": self.tmp}}},
        ]
        proc = subprocess.Popen([sys.executable, BATON, "--config", cfg_path, "mcp"], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, text=True, env=env)
        for m in msgs:
            proc.stdin.write(json.dumps(m) + "\n")
        proc.stdin.flush()
        replies = {}
        while len(replies) < 3:
            line = proc.stdout.readline()
            if not line:
                break
            msg = json.loads(line)
            replies[msg["id"]] = msg
        proc.stdin.close()
        proc.wait(timeout=10)
        proc.stdout.close()
        self.assertEqual(replies[1]["result"]["serverInfo"]["name"], "baton")
        self.assertEqual({t["name"] for t in replies[2]["result"]["tools"]},
                         {"list_agents", "ask_agent", "ask_agents"})
        self.assertIn("answer via mcp", replies[3]["result"]["content"][0]["text"])
        self.assertFalse(replies[3]["result"]["isError"])


class AdapterTests(unittest.TestCase):
    def argv(self, kind, mode="read", model="", effort="", prompt="do it", **extra):
        spec = baton.AgentSpec(name=kind, kind=kind, bin=kind, model=model, effort=effort, **extra)
        argv, last = baton.ADAPTERS[kind].build(spec, prompt, mode, "/work", tempfile.gettempdir())
        return argv, last

    def test_claude_modes(self):
        self.assertIn("plan", self.argv("claude")[0])
        self.assertIn("acceptEdits", self.argv("claude", "edit")[0])
        self.assertIn("--dangerously-skip-permissions", self.argv("claude", "yolo")[0])
        argv = self.argv("claude", model="opus", effort="high")[0]
        self.assertEqual(argv[argv.index("--model") + 1], "opus")
        self.assertIn("json", argv)

    def test_codex_shape(self):
        argv, last = self.argv("codex", model="gpt-x", effort="high")
        self.assertEqual(argv[1], "exec")
        self.assertEqual(argv[-1], "do it")
        self.assertEqual(argv[argv.index("--sandbox") + 1], "read-only")
        self.assertEqual(argv[argv.index("-o") + 1], last)
        self.assertIn('model_reasoning_effort="high"', argv)
        self.assertIn("--dangerously-bypass-approvals-and-sandbox", self.argv("codex", "yolo")[0])

    def test_agy_read_mode_denies_writes_without_plan_mode(self):
        argv = self.argv("agy")[0]
        self.assertNotIn("--mode", argv)
        rules = json.loads(argv[argv.index("--settings") + 1])["permissions"]
        self.assertEqual(rules["deny"], ["write_file(*)"])
        self.assertIn("command(git diff)", rules["allow"])
        self.assertEqual(argv[argv.index("--output-format") + 1], "json")
        self.assertEqual(self.argv("agy", "edit")[0][-2:], ["--mode", "accept-edits"])

    def test_grok_and_kimi(self):
        self.assertIn("--always-approve", self.argv("grok", "yolo")[0])
        self.assertEqual(self.argv("kimi", "yolo")[0], ["kimi", "-p", "do it"])

    def test_custom_template_drops_empty_placeholders(self):
        spec = baton.AgentSpec(name="x", kind="custom", bin="tool",
                               command=["tool", "--model", "{model}", "--msg", "{prompt}"],
                               mode_args={"yolo": ["--yes"]})
        argv, _ = baton.ADAPTERS["custom"].build(spec, "hello", "yolo", "/w", tempfile.gettempdir())
        self.assertEqual(argv, ["tool", "--yes", "--msg", "hello"])

    def test_dash_prompt_is_not_a_flag(self):
        self.assertEqual(self.argv("claude", prompt="-rf")[0][2], " -rf")

    def test_banner_matcher(self):
        self.assertTrue(baton.match_banner("x\nAPI Error: 529 overloaded", ""))
        self.assertFalse(baton.match_banner("the rate limit and the quota", ""))
        self.assertFalse(baton.match_banner("echo: usage limit reached", "usage limit reached"))


if __name__ == "__main__":
    unittest.main()
