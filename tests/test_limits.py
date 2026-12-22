"""Tests for the overall time limit and the output size limit (readme_check.py, mcp_server.py).

Standard library only, no network. A fake `daytona` binary is written into a temp folder.
Test groups (kind is the name prefix):
  test_e2e_*      readme_check.py run as a child process against the fake daytona
  test_mcp_*      mcp_server.check_readme with subprocess / os.killpg replaced
  test_harness_*  the fake daytona and the mcp stand-ins, checked on their own (not about the SPEC)
test_unit_* is not written: the SPEC names no function for the bounded reader.
"""
import contextlib
import importlib
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
READMECHECK = os.path.join(ROOT, "readme_check.py")
URL = "https://github.com/openai/baselines"
SKIP_NOTE = "not run (overall time limit)"
FAKE_PID = 424242

if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

FAKE_DAYTONA_PY = r'''
import json, os, sys, time

argv = sys.argv[1:]
log = os.environ.get("FAKE_DAYTONA_LOG")
if log:
    with open(log, "a") as f:
        f.write(json.dumps(argv) + "\n")
cmd = argv[0] if argv else ""
if cmd in ("create", "delete"):
    sys.exit(0)
if cmd != "exec":
    sys.exit(0)
command = argv[-1]
if "cat $(ls README" in command:
    sys.stderr.write("w" * int(os.environ.get("FAKE_README_ERR_BYTES", "0")))
    path = os.environ.get("FAKE_README")
    if path:
        with open(path, "rb") as f:
            while True:
                chunk = f.read(8192)
                if not chunk:
                    break
                try:
                    sys.stdout.buffer.write(chunk)
                    sys.stdout.buffer.flush()
                except BrokenPipeError:
                    break
    sys.exit(0)
if "git -C" in command or "git clone" in command or " clone --depth" in command or "apt.conf" in command:
    print("ok fake setup line")
    sys.exit(0)
# a README step
time.sleep(float(os.environ.get("FAKE_STEP_SLEEP", "0")))
n_out = int(os.environ.get("FAKE_STEP_BYTES", "0"))
n_err = int(os.environ.get("FAKE_STEP_ERR_BYTES", "0"))
tail = os.environ.get("FAKE_STEP_TAIL") == "1"
rc = int(os.environ.get("FAKE_STEP_RC", "0"))
left_o, left_e = n_out, n_err
try:
    sys.stdout.write(os.environ.get("FAKE_STEP_OUT_PREFIX", ""))
    sys.stderr.write(os.environ.get("FAKE_STEP_ERR_PREFIX", ""))
    while left_o > 0 or left_e > 0:
        if left_o > 0:
            k = min(4096, left_o)
            sys.stdout.write("x" * k)
            sys.stdout.flush()
            left_o -= k
        if left_e > 0:
            k = min(4096, left_e)
            sys.stderr.write("y" * k)
            sys.stderr.flush()
            left_e -= k
    if tail and n_out:
        sys.stdout.write("\nOUT_END_MARK\n")
        sys.stdout.flush()
    if tail and n_err:
        sys.stderr.write("\nERR_END_MARK\n")
        sys.stderr.flush()
except BrokenPipeError:
    pass
sys.exit(rc)
'''


def steps_readme(n):
    letters = "abcdefghijklmnopqrstuvwxyz"
    lines = ["# Title", "", "```bash"] + [f"pip install {letters[i]}" for i in range(n)] + ["```", ""]
    return "\n".join(lines)


class Run:
    """Result of one readme_check.py run."""

    def __init__(self):
        self.rc = None
        self.stdout = ""
        self.stderr = ""
        self.wall = None
        self.timed_out = False
        self.log = []
        self.result = None

    def why(self):
        return f"rc={self.rc} timed_out={self.timed_out} stderr_tail={self.stderr[-400:]!r}"

    def need_result(self, tc):
        tc.assertIsNotNone(self.result, "result.json was not written: " + self.why())
        return self.result


def make_fake(tmp):
    py = os.path.join(tmp, "fake_daytona.py")
    with open(py, "w") as f:
        f.write(FAKE_DAYTONA_PY)
    sh = os.path.join(tmp, "daytona")
    with open(sh, "w") as f:
        f.write('#!/bin/sh\nexec "%s" "%s" "$@"\n' % (sys.executable, py))
    os.chmod(sh, 0o755)
    return sh


def base_env(tmp, fake, readme_path, extra):
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("README_CHECK_") and not k.startswith("FAKE_") and k not in ("DAYTONA_BIN", "NOSANA_URL")}
    env["DAYTONA_BIN"] = fake
    env["FAKE_DAYTONA_LOG"] = os.path.join(tmp, "daytona.log")
    if readme_path:
        env["FAKE_README"] = readme_path
    env.update({k: str(v) for k, v in extra.items()})
    return env


def run_check(tmp, readme_text, env_extra=None, args_extra=None, limit=25):
    """Run readme_check.py in a child process. cwd, --out and the log all live under tmp."""
    os.makedirs(tmp, exist_ok=True)
    fake = make_fake(tmp)
    readme_path = os.path.join(tmp, "FAKE_README.txt")
    with open(readme_path, "w") as f:
        f.write(readme_text)
    out = os.path.join(tmp, "out")
    env = base_env(tmp, fake, readme_path, env_extra or {})
    r = Run()
    t0 = time.time()
    try:
        p = subprocess.run([sys.executable, "-B", READMECHECK, URL, "--out", out] + list(args_extra or []),
                           cwd=tmp, env=env, capture_output=True, text=True, timeout=limit)
        r.rc, r.stdout, r.stderr = p.returncode, p.stdout, p.stderr
    except subprocess.TimeoutExpired as e:
        r.timed_out = True
        r.stderr = (e.stderr or b"").decode("utf-8", "replace") if isinstance(e.stderr, bytes) else (e.stderr or "")
    r.wall = time.time() - t0
    log_path = os.path.join(tmp, "daytona.log")
    if os.path.exists(log_path):
        with open(log_path) as f:
            r.log = [json.loads(l) for l in f if l.strip()]
    rp = os.path.join(out, "result.json")
    if os.path.exists(rp):
        try:
            with open(rp) as f:
                r.result = json.load(f)
        except ValueError:
            r.result = None
    return r


class TmpMixin:
    @classmethod
    def mk(cls, name):
        if not hasattr(cls, "_tmps"):
            cls._tmps = []
        d = tempfile.mkdtemp(prefix="rc-test-")
        cls._tmps.append(d)
        return os.path.join(d, name)

    @classmethod
    def tearDownClass(cls):
        for d in getattr(cls, "_tmps", []):
            shutil.rmtree(d, ignore_errors=True)


def joined_log_tail(step):
    t = step.get("log_tail")
    if isinstance(t, list):
        return "\n".join(t)
    return t or ""


# ---------------------------------------------------------------- deadline

class E2EDeadline(TmpMixin, unittest.TestCase):
    """--deadline 6, step timeout 2, each step sleeps 1.5 s, 10 install steps."""

    @classmethod
    def setUpClass(cls):
        cls.run_ = run_check(cls.mk("deadline"), steps_readme(10),
                             {"README_CHECK_STEP_TIMEOUT": 2, "FAKE_STEP_SLEEP": 1.5}, ["--deadline", "6"])

    def test_e2e_deadline_finishes_within_30s(self):
        self.run_.need_result(self)  # a run that dies at once (bad option) must not count as quick
        self.assertFalse(self.run_.timed_out, self.run_.why())
        self.assertLess(self.run_.wall, 30, self.run_.why())

    def test_e2e_deadline_log_ends_with_delete(self):
        self.run_.need_result(self)
        self.assertTrue(self.run_.log, "fake daytona log is empty: " + self.run_.why())
        self.assertEqual(self.run_.log[-1][0], "delete", self.run_.log[-3:])

    def test_e2e_deadline_status_incomplete(self):
        self.assertEqual(self.run_.need_result(self).get("status"), "incomplete", self.run_.why())

    def test_e2e_deadline_hit_true(self):
        self.assertIs(self.run_.need_result(self).get("deadline_hit"), True, self.run_.why())

    def test_e2e_deadline_seconds_recorded(self):
        self.assertEqual(self.run_.need_result(self).get("deadline_seconds"), 6, self.run_.why())

    def test_e2e_deadline_skipped_step_has_note(self):
        steps = self.run_.need_result(self).get("steps", [])
        notes = [s.get("note") for s in steps]
        self.assertIn(SKIP_NOTE, notes, notes)

    def test_e2e_deadline_skipped_steps_have_status_skip(self):
        steps = [s for s in self.run_.need_result(self).get("steps", []) if s.get("note") == SKIP_NOTE]
        self.assertTrue(steps, "no step carries the overall-limit note")
        self.assertTrue(all(s.get("status") == "skip" for s in steps), steps)

    def test_e2e_deadline_skipped_steps_keep_line_and_cmd(self):
        steps = [s for s in self.run_.need_result(self).get("steps", []) if s.get("note") == SKIP_NOTE]
        self.assertTrue(steps, "no step carries the overall-limit note")
        self.assertTrue(all(s.get("cmd", "").startswith("pip install ") and isinstance(s.get("line"), int)
                            for s in steps), steps)

    def test_e2e_deadline_all_steps_are_reported(self):
        self.assertEqual(len(self.run_.need_result(self).get("steps", [])), 10)


class E2EDeadlineControl(TmpMixin, unittest.TestCase):
    """Same README, steps do not sleep. A fix that always stops early fails these."""

    @classmethod
    def setUpClass(cls):
        env = {"README_CHECK_STEP_TIMEOUT": 2, "FAKE_STEP_SLEEP": 0}
        cls.no_flag = run_check(cls.mk("ctl_noflag"), steps_readme(10), env)
        # 60 s leaves room on a slow machine (6 s minus the 5 s step floor left about 1 s for 10 steps)
        cls.with_flag = run_check(cls.mk("ctl_flag"), steps_readme(10), env, ["--deadline", "60"])

    # control: passes with the current code (no flag is used)
    def test_e2e_deadline_control_no_flag_status_passed(self):
        self.assertEqual(self.no_flag.need_result(self).get("status"), "passed", self.no_flag.why())

    def test_e2e_deadline_control_no_flag_hit_not_true(self):
        self.assertFalse(self.no_flag.need_result(self).get("deadline_hit", False))

    def test_e2e_deadline_control_no_flag_all_steps_ran(self):
        steps = self.no_flag.need_result(self).get("steps", [])
        self.assertEqual([s.get("status") for s in steps], ["pass"] * 10)

    # new behaviour: the flag exists and does not stop a quick run
    def test_e2e_deadline_control_flag_status_passed(self):
        self.assertEqual(self.with_flag.need_result(self).get("status"), "passed", self.with_flag.why())

    def test_e2e_deadline_control_flag_hit_not_true(self):
        self.assertFalse(self.with_flag.need_result(self).get("deadline_hit", False), self.with_flag.why())

    def test_e2e_deadline_control_flag_no_skipped_step(self):
        steps = self.with_flag.need_result(self).get("steps", [])
        self.assertTrue(steps, self.with_flag.why())
        self.assertFalse([s for s in steps if s.get("note") == SKIP_NOTE], steps)


class E2EDeadlineCaps(TmpMixin, unittest.TestCase):
    """Per-call timeouts are capped by the time left (exec --timeout is read from the fake's log)."""

    @classmethod
    def setUpClass(cls):
        cls.run_ = run_check(cls.mk("caps"), steps_readme(1), {"FAKE_STEP_SLEEP": 0}, ["--deadline", "10"])

    def _exec_timeouts(self, only_step=False):
        vals = []
        for argv in self.run_.log:
            if argv[:1] != ["exec"] or "--timeout" not in argv:
                continue
            is_step = "pip install a" in argv[-1]
            if only_step and not is_step:
                continue
            vals.append(int(argv[argv.index("--timeout") + 1]))
        return vals

    def test_e2e_deadline_step_timeout_capped_by_remaining(self):
        self.run_.need_result(self)
        vals = self._exec_timeouts(only_step=True)
        self.assertTrue(vals, "the step was not run: " + self.run_.why())
        self.assertLessEqual(max(vals), 10, vals)

    def test_e2e_deadline_setup_timeouts_capped_by_remaining(self):
        self.run_.need_result(self)
        vals = self._exec_timeouts()
        self.assertGreaterEqual(len(vals), 4, vals)  # clone, apt, env, readme read, step
        self.assertLessEqual(max(vals), 10, vals)


# ---------------------------------------------------------------- output size

OUT_ENV = {"README_CHECK_MAX_OUTPUT": 1000, "FAKE_STEP_RC": 3}
BOUND = 2 * 1000 + 100


class E2EOutput(TmpMixin, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        both = dict(OUT_ENV, FAKE_STEP_BYTES=200000, FAKE_STEP_ERR_BYTES=200000)
        cls.both = run_check(cls.mk("o_both"), steps_readme(1), both)
        cls.only_out = run_check(cls.mk("o_out"), steps_readme(1), dict(OUT_ENV, FAKE_STEP_BYTES=200000))
        cls.only_err = run_check(cls.mk("o_err"), steps_readme(1), dict(OUT_ENV, FAKE_STEP_ERR_BYTES=200000))
        cls.tail = run_check(cls.mk("o_tail"), steps_readme(1),
                             dict(OUT_ENV, FAKE_STEP_BYTES=200000, FAKE_STEP_TAIL=1))
        small = {"README_CHECK_MAX_OUTPUT": 1000, "FAKE_STEP_RC": 0, "FAKE_STEP_BYTES": 10, "FAKE_STEP_ERR_BYTES": 10}
        cls.small = run_check(cls.mk("o_small"), steps_readme(1), small)

    def step(self, run):
        steps = run.need_result(self).get("steps", [])
        self.assertTrue(steps, "no step in result.json: " + run.why())
        return steps[0]

    # new behaviour: the kept text is bounded
    def test_e2e_output_both_streams_bounded(self):
        self.assertLessEqual(len(joined_log_tail(self.step(self.both))), BOUND)

    def test_e2e_output_stdout_only_bounded(self):
        self.assertLessEqual(len(joined_log_tail(self.step(self.only_out))), BOUND)

    def test_e2e_output_stderr_only_bounded(self):
        self.assertLessEqual(len(joined_log_tail(self.step(self.only_err))), BOUND)

    def test_e2e_output_error_line_bounded(self):
        self.assertLessEqual(len(self.step(self.both).get("error_line", "")), BOUND)

    # guards against wrong fixes (pass with the current code and must pass after the fix)
    def test_e2e_output_exit_code_is_real_exit_code(self):
        self.assertEqual(self.step(self.both).get("exit_code"), 3, self.both.why())

    def test_e2e_output_exit_code_real_with_stdout_only(self):
        self.assertEqual(self.step(self.only_out).get("exit_code"), 3, self.only_out.why())

    def test_e2e_output_status_failed(self):
        self.assertEqual(self.both.need_result(self).get("status"), "failed", self.both.why())

    def test_e2e_output_step_status_fail(self):
        self.assertEqual(self.step(self.both).get("status"), "fail")

    def test_e2e_output_keeps_tail_not_head(self):
        self.assertIn("OUT_END_MARK", joined_log_tail(self.step(self.tail)))

    # control
    def test_e2e_output_control_small_exit_code_zero(self):
        self.assertEqual(self.step(self.small).get("exit_code"), 0, self.small.why())

    def test_e2e_output_control_small_status_passed(self):
        self.assertEqual(self.small.need_result(self).get("status"), "passed", self.small.why())

    def test_e2e_output_classifies_network_diagnostic_before_log_tail(self):
        env = dict(OUT_ENV, FAKE_STEP_OUT_PREFIX="Could not resolve host: packages.example\n" + "progress\n" * 20)
        run = run_check(self.mk("o_network_lines"), steps_readme(1), env)
        step = self.step(run)
        self.assertEqual(len(step["log_tail"]), 15)
        self.assertNotIn("Could not resolve host", joined_log_tail(step))
        self.assertEqual(step["status"], "box_limit")
        self.assertEqual(run.result["status"], "not_verified")

    def test_e2e_output_classifies_network_diagnostic_before_retained_bytes(self):
        env = dict(OUT_ENV, FAKE_STEP_ERR_PREFIX="Could not resolve host: packages.example\n",
                   FAKE_STEP_ERR_BYTES=200000, FAKE_STEP_TAIL=1)
        run = run_check(self.mk("o_network_bytes"), steps_readme(1), env)
        step = self.step(run)
        self.assertIn("ERR_END_MARK", joined_log_tail(step))
        self.assertLessEqual(len(joined_log_tail(step)), 1000)
        self.assertEqual(step["status"], "box_limit")
        self.assertEqual(run.result["status"], "not_verified")

    def test_e2e_output_network_diagnostic_and_package_error_is_unknown(self):
        # The two causes cannot be told apart, so the README is neither blamed nor passed.
        env = dict(OUT_ENV, FAKE_STEP_ERR_PREFIX="WARNING: Retrying after Connection timed out\n"
                                                "ERROR: No matching distribution found\n")
        run = run_check(self.mk("o_network_then_package"), steps_readme(1), env)
        step = self.step(run)
        self.assertEqual(step["status"], "box_limit")
        self.assertIn("may also be wrong", step["note"])
        self.assertEqual(run.result["status"], "not_verified")

    def test_e2e_output_package_error_remains_a_failure(self):
        env = dict(OUT_ENV, FAKE_STEP_ERR_PREFIX="403 Forbidden\rproxy configuration loaded\n"
                                                "ERROR: No matching distribution found\n")
        run = run_check(self.mk("o_package_error"), steps_readme(1), env)
        step = self.step(run)
        self.assertEqual(step["status"], "fail")
        self.assertEqual(run.result["first_failure"]["error_line"], "ERROR: No matching distribution found")


# ---------------------------------------------------------------- README size

BIG_README = "```bash\npip install a\n```\n" + ("z" * 79 + "\n") * 6330 + "ENDOFREADME\n"  # > 500000 chars


class E2EReadme(TmpMixin, unittest.TestCase):
    big: Run
    short: Run

    @classmethod
    def setUpClass(cls):
        env = {"README_CHECK_MAX_OUTPUT": 2000}
        cls.big = run_check(cls.mk("r_big"), BIG_README, env)
        cls.short = run_check(cls.mk("r_short"), steps_readme(1), env)

    def test_e2e_readme_complete_with_long_stderr_is_passed(self):
        run = run_check(self.mk("r_stderr"), steps_readme(1),
                        {"README_CHECK_MAX_OUTPUT": 2000, "FAKE_README_ERR_BYTES": 5000})
        r = run.need_result(self)
        self.assertNotIn("readme_truncated", r)
        self.assertEqual(r["status"], "passed")

    def test_e2e_readme_bigger_than_500000_chars_input(self):
        self.assertGreater(len(BIG_README), 500000)

    def test_e2e_readme_length_bounded(self):
        r = self.big.need_result(self)
        self.assertLessEqual(len(r.get("readme", "")), 2000)

    def test_e2e_readme_truncated_flag_true(self):
        self.assertIs(self.big.need_result(self).get("readme_truncated"), True)

    def test_e2e_readme_truncated_with_passing_step_is_incomplete(self):
        r = self.big.need_result(self)
        self.assertEqual(r["verified_steps"], 1)
        self.assertEqual(r["status"], "incomplete")
        self.assertNotIn("deadline_hit", r)

    def test_e2e_readme_summary_reports_truncation(self):
        summary = json.loads(self.big.stdout)
        self.assertIs(summary.get("readme_truncated"), True)
        self.assertEqual(summary["status"], "incomplete")

    def test_e2e_readme_truncated_without_steps_is_incomplete(self):
        run = run_check(self.mk("r_no_visible_steps"), "# Title\n" + ("text\n" * 300) + steps_readme(1),
                        {"README_CHECK_MAX_OUTPUT": 1000})
        r = run.need_result(self)
        self.assertEqual(r["steps"], [])
        self.assertEqual(r["status"], "incomplete")

    def test_e2e_readme_truncated_preserves_failure(self):
        run = run_check(self.mk("r_failed"), BIG_README, dict(OUT_ENV))
        r = run.need_result(self)
        self.assertIs(r["readme_truncated"], True)
        self.assertEqual(r["status"], "failed")
        self.assertEqual(r["first_failure"]["cmd"], "pip install a")

    def test_e2e_readme_head_kept_not_tail(self):
        r = self.big.need_result(self)
        self.assertIn("pip install a", r.get("readme", ""))
        self.assertNotIn("ENDOFREADME", r.get("readme", ""))

    def test_e2e_readme_step_still_extracted(self):
        r = self.big.need_result(self)
        self.assertIn("pip install a", [s.get("cmd") for s in r.get("steps", [])], r.get("steps"))

    # control
    def test_e2e_readme_control_short_not_truncated(self):
        self.assertFalse(self.short.need_result(self).get("readme_truncated", False))

    def test_e2e_readme_control_whole_readme_passes(self):
        self.assertEqual(self.short.need_result(self)["status"], "passed")
        self.assertEqual(json.loads(self.short.stdout)["status"], "passed")

    def test_e2e_readme_control_short_kept_whole(self):
        self.assertIn("pip install a", self.short.need_result(self).get("readme", ""))


# ---------------------------------------------------------------- mcp_server

class FakeChild:
    """Stand-in for subprocess.Popen that also works for the run() path."""

    def __init__(self, harness, args, kwargs):
        self.h = harness
        self.args = args
        self.kwargs = kwargs
        self.pid = FAKE_PID
        self.returncode = None
        self.killed = False
        self.stdout = None
        self.stderr = None
        self.stdin = None
        self._done = False

    def _finish(self):
        if not self._done:
            self._done = True
            self.h.write_result(self.args)
            self.returncode = -9 if self.killed else 0

    def _hangs(self):
        return self.h.scenario == "hang" and not self.killed and self.h.is_check(self.args)

    def _wait_core(self, timeout):
        if timeout is not None:
            self.h.timeouts.append(timeout)
        if self._hangs():
            if timeout is None:
                raise AssertionError("waited without a timeout on a child that never finishes")
            raise subprocess.TimeoutExpired(self.args, timeout)
        self._finish()

    def communicate(self, input=None, timeout=None):
        self._wait_core(timeout)
        return ("", "")

    def wait(self, timeout=None):
        self._wait_core(timeout)
        return self.returncode

    def poll(self):
        if self._hangs():
            return None
        self._finish()
        return self.returncode

    def kill(self):
        self.h.kill_calls.append(("kill", self.pid))
        self.killed = True

    def terminate(self):
        self.h.kill_calls.append(("terminate", self.pid))
        self.killed = True

    def send_signal(self, sig):
        self.h.kill_calls.append(("send_signal", self.pid))
        self.killed = True

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


class McpHarness:
    """Records how mcp_server starts the child, simulates what the child does, and never kills anything."""

    def __init__(self, scenario, result=None):
        self.scenario = scenario  # hang | nofile | badjson | result
        self.result = result
        self.popen_calls = []
        self.run_calls = []
        self.killpg_calls = []
        self.kill_calls = []
        self.timeouts = []
        self.children = []

    @staticmethod
    def is_check(args):
        return any(str(a).endswith("readme_check.py") for a in args)

    def write_result(self, args):
        if not self.is_check(args):
            return
        if "--out" not in args:
            return
        out = args[list(args).index("--out") + 1]
        os.makedirs(out, exist_ok=True)
        path = os.path.join(out, "result.json")
        if self.scenario == "badjson":
            with open(path, "w") as f:
                f.write("not json {")
        elif self.scenario == "result":
            with open(path, "w") as f:
                json.dump(self.result, f)

    # replacements
    def popen(self, args, *a, **kw):
        self.popen_calls.append((list(args), kw))
        c = FakeChild(self, list(args), kw)
        self.children.append(c)
        return c

    def run(self, args, *a, **kw):
        self.run_calls.append((list(args), kw))
        if "timeout" in kw and kw["timeout"] is not None:
            self.timeouts.append(kw["timeout"])
        if self.is_check(args) and self.scenario == "hang":
            if kw.get("timeout") is None:
                raise AssertionError("run() without a timeout on a child that never finishes")
            raise subprocess.TimeoutExpired(args, kw["timeout"])
        self.write_result(list(args))
        return subprocess.CompletedProcess(args, 0, "", "")

    def killpg(self, pgid, sig):
        self.killpg_calls.append((pgid, sig))
        for c in self.children:
            if c.pid == pgid:
                c.killed = True

    def getpgid(self, pid):
        return pid

    def kill(self, pid, sig):
        self.kill_calls.append(("os.kill", pid))

    # views
    def check_call(self):
        """(args, kwargs) of the call that starts readme_check.py, from Popen or run."""
        for args, kw in self.popen_calls + self.run_calls:
            if self.is_check(args):
                return args, kw
        return None, None


@contextlib.contextmanager
def mcp_env(scenario, result=None, env=None):
    """Import a fresh mcp_server with a stub `mcp` package; replace the process start-up pieces."""
    h = McpHarness(scenario, result)
    tmp = tempfile.mkdtemp(prefix="rc-mcp-test-")
    stub_fastmcp = types.ModuleType("mcp.server.fastmcp")

    class FastMCP:
        def __init__(self, *a, **k):
            pass

        def tool(self, *a, **k):
            return lambda f: f

        def run(self, *a, **k):
            pass

    stub_fastmcp.FastMCP = FastMCP
    stub_server = types.ModuleType("mcp.server")
    stub_server.fastmcp = stub_fastmcp
    stub_mcp = types.ModuleType("mcp")
    stub_mcp.server = stub_server
    new_env = {k: v for k, v in os.environ.items()
               if not k.startswith("README_CHECK_") and k not in ("NOSANA_URL", "DAYTONA_BIN")}
    new_env.update({k: str(v) for k, v in (env or {}).items()})
    try:
        with mock.patch.dict(sys.modules, {"mcp": stub_mcp, "mcp.server": stub_server,
                                            "mcp.server.fastmcp": stub_fastmcp}), \
                mock.patch.dict(os.environ, new_env, clear=True), \
                mock.patch.object(tempfile, "tempdir", tmp):
            sys.modules.pop("mcp_server", None)
            sys.modules.pop("readme_check", None)
            mod = importlib.import_module("mcp_server")
            with mock.patch.object(subprocess, "Popen", h.popen), \
                    mock.patch.object(subprocess, "run", h.run), \
                    mock.patch.object(os, "killpg", h.killpg), \
                    mock.patch.object(os, "getpgid", h.getpgid), \
                    mock.patch.object(os, "kill", h.kill):
                yield mod, h
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def call_check(mod, url=URL, limit=20):
    """Call check_readme in a thread so that a polling implementation cannot freeze the test run."""
    box = {}

    def target():
        try:
            box["ret"] = mod.check_readme(url)
        except BaseException as e:  # noqa
            box["exc"] = e

    t = threading.Thread(target=target, daemon=True)
    t.start()
    t.join(limit)
    return box, not t.is_alive()


VALID_RESULT = {
    "url": URL, "status": "passed", "extracted": 1, "box_python": "Python 3.11.0", "last_commit": "2026-01-01",
    "steps": [{"line": 3, "cmd": "pip install a", "status": "pass", "exit_code": 0}],
}
HIT_RESULT = {
    "url": URL, "status": "incomplete", "extracted": 2, "deadline_hit": True, "deadline_seconds": 6,
    "readme_truncated": True, "sandbox_deleted": True,
    "steps": [{"line": 3, "cmd": "pip install a", "status": "pass", "exit_code": 0},
              {"line": 4, "cmd": "pip install b", "status": "skip", "note": SKIP_NOTE}],
}


class McpTests(unittest.TestCase):
    def returned(self, mod, h):
        box, finished = call_check(mod)
        self.assertTrue(finished, "check_readme did not return within 20 s")
        self.assertNotIn("exc", box, f"check_readme raised {box.get('exc')!r}")
        try:
            return json.loads(box["ret"])
        except (ValueError, TypeError) as e:
            self.fail(f"check_readme did not return JSON: {box.get('ret')!r} ({e})")

    def assert_check_directory_removed(self, h):
        args, _ = h.check_call()
        out = args[args.index("--out") + 1]
        self.assertFalse(os.path.exists(out), out)

    def test_mcp_removes_directory_after_returning_result(self):
        with mcp_env("result") as (mod, h):
            def write_result(args):
                out = args[args.index("--out") + 1]
                h.result = {**VALID_RESULT, "result": os.path.join(out, "result.json")}
                McpHarness.write_result(h, args)

            with mock.patch.object(h, "write_result", write_result):
                r = self.returned(mod, h)
            self.assertEqual(r, {**VALID_RESULT, "verified_steps": None, "first_failure": None,
                                 "reason": None, "reason_by": None, "sandbox_deleted": None})
            self.assert_check_directory_removed(h)

    def test_mcp_removes_directory_without_a_usable_result(self):
        for scenario in ("nofile", "badjson"):
            with self.subTest(scenario=scenario), mcp_env(scenario) as (mod, h):
                self.assertEqual(self.returned(mod, h),
                                 {"url": URL, "status": "error", "error": "no result from readme_check"})
                self.assert_check_directory_removed(h)

    def test_mcp_removes_directory_after_timeout(self):
        with mcp_env("hang") as (mod, h):
            self.assertEqual(self.returned(mod, h),
                             {"url": URL, "status": "error", "error": "check did not finish in time"})
            self.assert_check_directory_removed(h)

    # --- the child never finishes
    def test_mcp_timeout_kills_process_group(self):
        with mcp_env("hang") as (mod, h):
            call_check(mod)
            self.assertTrue(h.killpg_calls, "os.killpg was not called; kill_calls=%r" % h.kill_calls)
            self.assertIn(FAKE_PID, [c[0] for c in h.killpg_calls])

    def test_mcp_timeout_kill_uses_a_kill_signal(self):
        with mcp_env("hang") as (mod, h):
            call_check(mod)
            self.assertTrue(h.killpg_calls, "os.killpg was not called")
            self.assertTrue(all(c[1] in (signal.SIGKILL, signal.SIGTERM) for c in h.killpg_calls), h.killpg_calls)

    def test_mcp_timeout_does_not_raise(self):
        with mcp_env("hang") as (mod, h):
            box, finished = call_check(mod)
            self.assertTrue(finished, "check_readme did not return within 20 s")
            self.assertNotIn("exc", box, f"check_readme raised {box.get('exc')!r}")

    def test_mcp_timeout_returns_status_error(self):
        with mcp_env("hang") as (mod, h):
            self.assertEqual(self.returned(mod, h).get("status"), "error")

    def test_mcp_timeout_returns_error_message(self):
        with mcp_env("hang") as (mod, h):
            self.assertEqual(self.returned(mod, h).get("error"), "check did not finish in time")

    def test_mcp_timeout_returns_url(self):
        with mcp_env("hang") as (mod, h):
            self.assertEqual(self.returned(mod, h).get("url"), URL)

    # --- the child exits but leaves no usable result.json
    def test_mcp_no_result_file_returns_status_error(self):
        with mcp_env("nofile") as (mod, h):
            self.assertEqual(self.returned(mod, h).get("status"), "error")

    def test_mcp_no_result_file_returns_error_message(self):
        with mcp_env("nofile") as (mod, h):
            self.assertEqual(self.returned(mod, h).get("error"), "no result from readme_check")

    def test_mcp_no_result_file_returns_url(self):
        with mcp_env("nofile") as (mod, h):
            self.assertEqual(self.returned(mod, h).get("url"), URL)

    def test_mcp_invalid_json_returns_status_error(self):
        with mcp_env("badjson") as (mod, h):
            self.assertEqual(self.returned(mod, h).get("status"), "error")

    def test_mcp_invalid_json_returns_error_message(self):
        with mcp_env("badjson") as (mod, h):
            self.assertEqual(self.returned(mod, h).get("error"), "no result from readme_check")

    # --- a valid result.json
    def test_mcp_keeps_deadline_hit(self):
        with mcp_env("result", HIT_RESULT) as (mod, h):
            self.assertIs(self.returned(mod, h).get("deadline_hit"), True)

    def test_mcp_keeps_readme_truncated(self):
        with mcp_env("result", HIT_RESULT) as (mod, h):
            self.assertIs(self.returned(mod, h).get("readme_truncated"), True)

    def test_mcp_keeps_incomplete_status(self):
        with mcp_env("result", HIT_RESULT) as (mod, h):
            self.assertEqual(self.returned(mod, h).get("status"), "incomplete")

    def test_mcp_control_valid_result_is_returned(self):
        with mcp_env("result", VALID_RESULT) as (mod, h):
            r = self.returned(mod, h)
            self.assertEqual((r.get("status"), r.get("extracted"), r.get("box_python")),
                             ("passed", 1, "Python 3.11.0"))

    def test_mcp_control_valid_result_has_no_deadline_hit(self):
        with mcp_env("result", VALID_RESULT) as (mod, h):
            self.assertFalse(self.returned(mod, h).get("deadline_hit", False))

    def test_mcp_control_valid_result_keeps_steps(self):
        with mcp_env("result", VALID_RESULT) as (mod, h):
            steps = self.returned(mod, h).get("steps")
            self.assertEqual([(s.get("cmd"), s.get("status"), s.get("exit_code")) for s in steps],
                             [("pip install a", "pass", 0)])

    def test_mcp_control_valid_result_does_not_kill(self):
        with mcp_env("result", VALID_RESULT) as (mod, h):
            self.returned(mod, h)
            self.assertEqual(h.killpg_calls, [])

    # --- how the child is started
    def test_mcp_starts_child_in_own_session(self):
        with mcp_env("result", VALID_RESULT) as (mod, h):
            self.returned(mod, h)
            args, kw = h.check_call()
            self.assertIsNotNone(args, "readme_check.py was not started")
            self.assertIs(kw.get("start_new_session"), True, kw)

    def test_mcp_passes_deadline_default(self):
        with mcp_env("result", VALID_RESULT) as (mod, h):
            self.returned(mod, h)
            args, _ = h.check_call()
            self.assertIsNotNone(args, "readme_check.py was not started")
            self.assertIn("--deadline", args)
            self.assertEqual(str(args[args.index("--deadline") + 1]), "1500")

    def test_mcp_passes_deadline_from_env(self):
        with mcp_env("result", VALID_RESULT, {"README_CHECK_DEADLINE": 100}) as (mod, h):
            self.returned(mod, h)
            args, _ = h.check_call()
            self.assertIsNotNone(args, "readme_check.py was not started")
            self.assertIn("--deadline", args)
            self.assertEqual(str(args[args.index("--deadline") + 1]), "100")

    def test_mcp_passes_normalized_url(self):
        with mcp_env("result", VALID_RESULT) as (mod, h):
            self.returned(mod, h)
            args, _ = h.check_call()
            self.assertIsNotNone(args, "readme_check.py was not started")
            self.assertIn(URL, args)

    def test_mcp_wait_timeout_is_deadline_plus_300_default(self):
        with mcp_env("result", VALID_RESULT) as (mod, h):
            self.returned(mod, h)
            self.assertIn(1800, h.timeouts, h.timeouts)

    def test_mcp_wait_timeout_is_deadline_plus_300_from_env(self):
        with mcp_env("result", VALID_RESULT, {"README_CHECK_DEADLINE": 100}) as (mod, h):
            self.returned(mod, h)
            self.assertIn(400, h.timeouts, h.timeouts)
            self.assertNotIn(1800, h.timeouts)


# ---------------------------------------------------------------- harness checks (not about the SPEC)

class HarnessTests(TmpMixin, unittest.TestCase):
    def call(self, tmp, argv, env_extra):
        fake = make_fake(tmp)
        env = base_env(tmp, fake, None, env_extra)
        p = subprocess.run([fake] + argv, env=env, capture_output=True, cwd=tmp, timeout=20)
        return p

    def test_harness_fake_step_writes_exact_bytes_and_rc(self):
        tmp = self.mk("h1")
        os.makedirs(tmp)
        p = self.call(tmp, ["exec", "box", "--timeout", "5", "--", "bash", "-lc", "pip install a"],
                      {"FAKE_STEP_BYTES": 12345, "FAKE_STEP_ERR_BYTES": 777, "FAKE_STEP_RC": 3})
        self.assertEqual((p.returncode, len(p.stdout), len(p.stderr)), (3, 12345, 777))
        self.assertEqual(set(p.stdout), {ord("x")})
        self.assertEqual(set(p.stderr), {ord("y")})

    def test_harness_fake_logs_one_json_line_per_call(self):
        tmp = self.mk("h2")
        os.makedirs(tmp)
        self.call(tmp, ["create", "--name", "n"], {})
        self.call(tmp, ["exec", "n", "--", "bash", "-lc", "git clone x y"], {})
        self.call(tmp, ["delete", "n"], {})
        with open(os.path.join(tmp, "daytona.log")) as f:
            lines = [json.loads(l) for l in f]
        self.assertEqual([l[0] for l in lines], ["create", "exec", "delete"])
        self.assertEqual(lines[1][-1], "git clone x y")

    def test_harness_fake_cat_prints_readme_file(self):
        tmp = self.mk("h3")
        os.makedirs(tmp)
        rp = os.path.join(tmp, "R.txt")
        with open(rp, "w") as f:
            f.write("hello readme\n")
        p = self.call(tmp, ["exec", "n", "--", "bash", "-lc", "cd /r && cat $(ls README.md 2>/dev/null | head -1)"],
                      {"FAKE_README": rp})
        self.assertEqual(p.stdout, b"hello readme\n")

    def test_harness_fake_sleep_is_honoured(self):
        tmp = self.mk("h4")
        os.makedirs(tmp)
        t0 = time.time()
        self.call(tmp, ["exec", "n", "--", "bash", "-lc", "pip install a"], {"FAKE_STEP_SLEEP": 0.6})
        self.assertGreaterEqual(time.time() - t0, 0.6)

    def test_harness_fake_tail_marker_is_last(self):
        tmp = self.mk("h5")
        os.makedirs(tmp)
        p = self.call(tmp, ["exec", "n", "--", "bash", "-lc", "pip install a"],
                      {"FAKE_STEP_BYTES": 50, "FAKE_STEP_TAIL": 1})
        self.assertTrue(p.stdout.endswith(b"OUT_END_MARK\n"))

    def test_harness_big_readme_fixture_is_large_and_bash_block_first(self):
        self.assertGreater(len(BIG_README), 500000)
        self.assertTrue(BIG_README.startswith("```bash\npip install a\n```\n"))
        self.assertTrue(BIG_README.rstrip().endswith("ENDOFREADME"))

    def test_harness_mcp_run_style_hang_raises_timeout(self):
        with mcp_env("hang") as (mod, h):
            with self.assertRaises(subprocess.TimeoutExpired):
                mod.subprocess.run([sys.executable, os.path.join(ROOT, "readme_check.py"), URL, "--out", "x"],
                                   timeout=5)
            self.assertEqual(h.timeouts, [5])

    def test_harness_mcp_popen_style_hang_then_killpg_releases(self):
        with mcp_env("hang") as (mod, h):
            p = mod.subprocess.Popen([sys.executable, os.path.join(ROOT, "readme_check.py"), URL, "--out", "x"],
                                     start_new_session=True)
            with self.assertRaises(subprocess.TimeoutExpired):
                p.communicate(timeout=7)
            mod.os.killpg(mod.os.getpgid(p.pid), signal.SIGKILL)
            self.assertEqual(p.communicate(), ("", ""))
            self.assertEqual(p.returncode, -9)
            self.assertEqual(h.killpg_calls, [(FAKE_PID, signal.SIGKILL)])
            self.assertEqual(h.popen_calls[0][1], {"start_new_session": True})

    def test_harness_mcp_popen_style_result_is_written_where_out_says(self):
        with mcp_env("result", VALID_RESULT) as (mod, h):
            out = tempfile.mkdtemp(prefix="rc-h-", dir=tempfile.tempdir)
            p = mod.subprocess.Popen([sys.executable, os.path.join(ROOT, "readme_check.py"), URL, "--out", out])
            p.communicate(timeout=5)
            with open(os.path.join(out, "result.json")) as f:
                self.assertEqual(json.load(f)["status"], "passed")

    def test_harness_mcp_run_style_result_is_written_where_out_says(self):
        with mcp_env("result", VALID_RESULT) as (mod, h):
            out = tempfile.mkdtemp(prefix="rc-h-", dir=tempfile.tempdir)
            mod.subprocess.run([sys.executable, os.path.join(ROOT, "readme_check.py"), URL, "--out", out], timeout=5)
            with open(os.path.join(out, "result.json")) as f:
                self.assertEqual(json.load(f)["status"], "passed")

    def test_harness_mcp_never_passes_kill_through(self):
        with mcp_env("hang") as (mod, h):
            mod.os.killpg(FAKE_PID, signal.SIGKILL)  # would raise ProcessLookupError or kill something if real
            mod.os.kill(FAKE_PID, signal.SIGKILL)
            self.assertEqual(h.killpg_calls, [(FAKE_PID, signal.SIGKILL)])
            self.assertEqual(h.kill_calls, [("os.kill", FAKE_PID)])


if __name__ == "__main__":
    unittest.main()
