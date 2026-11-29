"""Second round of tests for the time limit and the output limit.

test_e2e_setup_*   the overall time limit also applies to the setup calls before the README steps
test_e2e_wall_*    a check that hits the limit during setup does not keep waiting on later setup calls
test_e2e_floor_*   no README step starts with less than 5 s left
test_e2e_note_*    a timed-out step reports the timeout it really had
test_e2e_errline_* the error line kept in the result is short
test_unit_peak_*   the bounded reader never holds much more than the limit in memory
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import tracemalloc
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "readme_check.py")
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

URL = "https://github.com/openai/baselines"

# A fake Daytona CLI. It logs every call, prints the README for the README read,
# and sleeps or prints according to environment values set by each test.
FAKE = r'''
import json, os, sys, time
argv = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps(argv) + "\n")
if not argv or argv[0] != "exec":
    sys.exit(0)
cmd = argv[-1]
if "cat $(ls README" in cmd:
    time.sleep(float(os.environ.get("FAKE_README_SLEEP", "0")))
    with open(os.environ["FAKE_README"], encoding="utf-8") as f:
        sys.stdout.write(f.read())
    sys.exit(0)
if " clone --depth" in cmd or "git clone" in cmd:
    sys.exit(0)
if "apt.conf" in cmd or "git -C" in cmd or "mkdir -p" in cmd:
    time.sleep(float(os.environ.get("FAKE_SETUP_SLEEP", "0")))
    sys.exit(0)
time.sleep(float(os.environ.get("FAKE_STEP_SLEEP", "0")))
text = os.environ.get("FAKE_STEP_TEXT", "")
if os.environ.get("FAKE_STEP_LONG_LINE"):
    text = "E" * int(os.environ["FAKE_STEP_LONG_LINE"])
sys.stderr.write(text)
sys.exit(int(os.environ.get("FAKE_STEP_RC", "0")))
'''


def readme(n):
    letters = "abcdefghij"
    return "\n".join(["# T", "", "```bash"] + [f"pip install {letters[i]}" for i in range(n)] + ["```", ""])


class Run:
    def __init__(self, tmp, readme_text, env_extra, args_extra, limit):
        fake = os.path.join(tmp, "daytona")
        with open(fake, "w", encoding="utf-8") as f:
            f.write("#!" + sys.executable + "\n" + FAKE)
        os.chmod(fake, 0o755)
        rd = os.path.join(tmp, "README.md")
        with open(rd, "w", encoding="utf-8") as f:
            f.write(readme_text)
        self.log = os.path.join(tmp, "calls.jsonl")
        self.out = os.path.join(tmp, "out")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("README_CHECK_", "FAKE_"))}
        env.pop("NOSANA_URL", None)
        env.update({"DAYTONA_BIN": fake, "FAKE_LOG": self.log, "FAKE_README": rd})
        env.update({k: str(v) for k, v in (env_extra or {}).items()})
        t0 = time.time()
        self.proc = subprocess.run([sys.executable, "-B", SCRIPT, URL, "--out", self.out] + (args_extra or []),
                                   capture_output=True, text=True, env=env, timeout=limit, cwd=tmp)
        self.elapsed = time.time() - t0
        path = os.path.join(self.out, "result.json")
        self.result = None
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                self.result = json.load(f)
        self.calls = []
        if os.path.exists(self.log):
            with open(self.log, encoding="utf-8") as f:
                self.calls = [json.loads(line) for line in f]

    def why(self):
        return f"rc={self.proc.returncode} elapsed={self.elapsed:.1f} stderr={self.proc.stderr[-400:]!r}"


class Base(unittest.TestCase):
    def run_check(self, readme_text, env_extra=None, args_extra=None, limit=60):
        tmp = tempfile.mkdtemp(prefix="rc-hard-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        return Run(tmp, readme_text, env_extra, args_extra, limit)

    def step_runs(self, r):
        return [c for c in r.calls if c and c[0] == "exec" and "pip install" in c[-1]]


class SetupPastDeadline(Base):
    """Setup calls take 3 s each, the README read hangs, and the limit is 6 s.
    The old code then waited on the README read, got nothing, extracted 0 steps and said "passed"."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.mkdtemp(prefix="rc-hard-")
        cls.r = Run(cls.tmp, readme(2), {"FAKE_SETUP_SLEEP": 3, "FAKE_README_SLEEP": 1000}, ["--deadline", "6"], 90)

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_e2e_setup_past_deadline_status_incomplete(self):
        self.assertIsNotNone(self.r.result, self.r.why())
        self.assertEqual(self.r.result.get("status"), "incomplete", self.r.why())

    def test_e2e_setup_past_deadline_hit_true(self):
        self.assertIsNotNone(self.r.result, self.r.why())
        self.assertIs(self.r.result.get("deadline_hit"), True, self.r.why())

    def test_e2e_setup_past_deadline_no_step_ran(self):
        self.assertEqual(self.step_runs(self.r), [], self.r.why())

    def test_e2e_setup_past_deadline_sandbox_deleted(self):
        self.assertTrue(self.r.calls and self.r.calls[-1][0] == "delete", self.r.calls)

    def test_e2e_setup_past_deadline_stops_soon(self):
        # one setup call may still be finishing when the limit passes; no further one may start
        self.assertLess(self.r.elapsed, 6 + 3 + 3, self.r.why())


class SetupControl(Base):
    """Control: quick setup, same limit. A fix that always stops early fails this."""

    def test_e2e_setup_control_passes(self):
        r = self.run_check(readme(2), {"FAKE_SETUP_SLEEP": 0}, ["--deadline", "60"])
        self.assertIsNotNone(r.result, r.why())
        self.assertEqual(r.result.get("status"), "passed", r.why())
        self.assertFalse(r.result.get("deadline_hit", False), r.why())
        self.assertEqual(len(self.step_runs(r)), 2, r.why())


class WallClockBound(Base):
    """A setup call hangs. After it is cut off, no later setup call may start."""

    def test_e2e_wall_hanging_setup_bounded(self):
        # the first setup call gets --timeout 8 at most and the host waits that plus a fixed grace (30 s);
        # the old behavior then started 2 more setup calls, each waited on for about 31 s
        r = self.run_check(readme(1), {"FAKE_SETUP_SLEEP": 1000, "FAKE_README_SLEEP": 1000}, ["--deadline", "8"], limit=180)
        self.assertLess(r.elapsed, 8 + 30 + 15, r.why())
        self.assertTrue(r.calls and r.calls[-1][0] == "delete", r.calls)
        self.assertIsNotNone(r.result, r.why())
        self.assertEqual(r.result.get("status"), "incomplete", r.why())


class ReadmeReadRunsOut(Base):
    """Only the README read hangs. It is cut off with nothing read; the result must not say "passed"."""

    def test_e2e_setup_readme_read_out_of_time_is_incomplete(self):
        # 8 s: the setup before the README read is quick, so the README read starts with about 8 s left
        r = self.run_check(readme(1), {"FAKE_README_SLEEP": 1000}, ["--deadline", "8"], limit=180)
        self.assertIsNotNone(r.result, r.why())
        self.assertEqual(r.result.get("status"), "incomplete", r.why())
        self.assertIs(r.result.get("deadline_hit"), True, r.why())
        self.assertTrue(r.calls and r.calls[-1][0] == "delete", r.calls)


class StepFloor(Base):
    """Steps sleep 2.5 s and the limit is 7 s: step 1 starts with about 7 s left, step 2 with about 4 s."""

    def test_e2e_floor_second_step_not_started(self):
        r = self.run_check(readme(3), {"FAKE_STEP_SLEEP": 2.5}, ["--deadline", "7"])
        self.assertEqual(len(self.step_runs(r)), 1, r.why())
        self.assertEqual(r.result.get("status"), "incomplete", r.why())


class TimeoutNote(Base):
    """A step whose run is cut by the sandbox. Its note must use the timeout it really had (capped by the limit)."""

    def test_e2e_note_uses_capped_timeout(self):
        r = self.run_check(readme(1), {"FAKE_STEP_TEXT": "PROCESS_EXECUTION_TIMEOUT", "FAKE_STEP_RC": 1,
                                       "README_CHECK_STEP_TIMEOUT": 240}, ["--deadline", "30"])
        self.assertIsNotNone(r.result, r.why())
        step = r.result["steps"][0]
        self.assertEqual(step.get("status"), "timeout", step)
        self.assertNotIn("240", step.get("note", ""), step)
        seconds = int("".join(ch for ch in step["note"] if ch.isdigit()))
        self.assertLessEqual(seconds, 30, step)
        self.assertGreaterEqual(seconds, 20, step)


class ErrorLineShort(Base):
    """A failing step prints one 200000-character line. The error line kept in the result stays short."""

    def test_e2e_errline_bounded(self):
        r = self.run_check(readme(1), {"FAKE_STEP_LONG_LINE": 200000, "FAKE_STEP_RC": 1})
        self.assertIsNotNone(r.result, r.why())
        self.assertEqual(r.result.get("status"), "failed", r.why())
        self.assertLessEqual(len(r.result["first_failure"]["error_line"]), 1000)
        self.assertLessEqual(len(r.result["steps"][0]["error_line"]), 1000)

    def test_e2e_errline_control_short_line_kept(self):
        r = self.run_check(readme(1), {"FAKE_STEP_TEXT": "ERROR: No matching distribution", "FAKE_STEP_RC": 1})
        self.assertEqual(r.result["first_failure"]["error_line"], "ERROR: No matching distribution")


class MemoryPeak(unittest.TestCase):
    """run_bounded reads 20 MB with a 1000-byte limit; the Python memory peak must stay far below 20 MB."""

    def peak(self, head):
        import readme_check
        saved = readme_check.MAX_OUTPUT
        readme_check.MAX_OUTPUT = 1000
        code = "import sys\nfor _ in range(320): sys.stdout.buffer.write(b'x' * 65536)\nsys.stderr.buffer.write(b'y' * 65536 * 320)"
        try:
            tracemalloc.start()
            rc, out, err, truncated = readme_check.run_bounded([sys.executable, "-c", code], timeout=60, head=head)
            _, peak = tracemalloc.get_traced_memory()
        finally:
            tracemalloc.stop()
            readme_check.MAX_OUTPUT = saved
        return rc, out, err, truncated, peak

    def test_unit_peak_tail_mode(self):
        rc, out, err, truncated, peak = self.peak(head=False)
        self.assertEqual(rc, 0)
        self.assertTrue(truncated)
        self.assertLessEqual(len(out), 1000)
        self.assertLess(peak, 2_000_000)

    def test_unit_peak_head_mode(self):
        rc, out, err, truncated, peak = self.peak(head=True)
        self.assertEqual(rc, 0)
        self.assertTrue(truncated)
        self.assertLessEqual(len(out), 1000)
        self.assertLess(peak, 2_000_000)


if __name__ == "__main__":
    unittest.main()
