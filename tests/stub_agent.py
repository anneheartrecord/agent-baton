#!/usr/bin/env python3
"""A fake agent CLI for the test suite.

Behaviour comes from the JSON file named by $STUB_SPEC, keyed by $STUB_NAME:

    {"claude": {"stdout": "...", "exit": 0, "hang": false, "when_env": {...}, ...}}

Keys: stdout, stderr, exit, sleep, hang, spawn_child (pid file path), json_result,
echo_prompt, last_message, record (path: argv and env are appended as JSON lines),
when_env ({"VAR": "value", "then": {...overrides}}).
"""
import json
import os
import subprocess
import sys
import time


def main():
    with open(os.environ["STUB_SPEC"]) as f:
        spec = json.load(f).get(os.environ.get("STUB_NAME", ""), {})
    cond = spec.get("when_env")
    if cond:
        then = cond.get("then", {})
        if all(os.environ.get(k) == v for k, v in cond.items() if k != "then"):
            spec = {**spec, **then}
    argv = sys.argv[1:]
    if spec.get("record"):
        with open(spec["record"], "a") as f:
            f.write(json.dumps({"argv": argv, "env": dict(os.environ)}) + "\n")
    if spec.get("echo_prompt"):
        print("user\n" + argv[-1], flush=True)
    if "last_message" in spec and "-o" in argv:
        with open(argv[argv.index("-o") + 1], "w") as f:
            f.write(spec["last_message"])
    if spec.get("spawn_child"):
        child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
        with open(spec["spawn_child"], "w") as f:
            f.write(str(child.pid))
    if "json_result" in spec:
        print(json.dumps({"type": "result", "result": spec["json_result"],
                          "is_error": spec.get("is_error", False)}), flush=True)
    if spec.get("stdout"):
        print(spec["stdout"], flush=True)
    if spec.get("stderr"):
        print(spec["stderr"], file=sys.stderr, flush=True)
    if spec.get("sleep"):
        time.sleep(spec["sleep"])
    if spec.get("hang"):
        time.sleep(600)
    sys.exit(spec.get("exit", 0))


if __name__ == "__main__":
    main()
