"""Third round: no "passed" without a checked step, bounded matching, short commands, the report page.

test_e2e_nosteps_*   0 extracted install steps never give "passed"
test_e2e_cut_*       a step cut by the overall time limit makes the run incomplete
test_e2e_match_*     status matching on a very long output line stays fast
test_e2e_cmd_*       commands kept in the result are short; the sandbox still runs the full line
test_e2e_clone_*     clone error lines are short; a slow clone stops before any setup call
test_render_*        the report page says "ALL PASSED" only for status passed
test_unit_pipes_*    the bounded reader closes its pipes
"""
import gc
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
import warnings

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "readme_check.py")
RENDER = os.path.join(ROOT, "render_report.py")
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

URL = "https://github.com/openai/baselines"

FAKE = r'''
import json, os, sys, time
argv = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps(argv) + "\n")
if not argv or argv[0] != "exec":
    sys.exit(0)
cmd = argv[-1]
if "cat $(ls README" in cmd:
    with open(os.environ["FAKE_README"], encoding="utf-8") as f:
        sys.stdout.write(f.read())
    sys.exit(int(os.environ.get("FAKE_README_RC", "0")))
if " clone --depth" in cmd or "git clone" in cmd:
    time.sleep(float(os.environ.get("FAKE_CLONE_SLEEP", "0")))
    if os.environ.get("FAKE_CLONE_LONG_LINE"):
        sys.stderr.write("fatal: " + "C" * int(os.environ["FAKE_CLONE_LONG_LINE"]))
    sys.exit(int(os.environ.get("FAKE_CLONE_RC", "0")))
if "apt.conf" in cmd or "git -C" in cmd or "mkdir -p" in cmd:
    sys.exit(0)
text = os.environ.get("FAKE_STEP_TEXT", "")
if os.environ.get("FAKE_STEP_REPEAT"):
    text = text * int(os.environ["FAKE_STEP_REPEAT"])
sys.stderr.write(text)
sys.exit(int(os.environ.get("FAKE_STEP_RC", "0")))
'''


def readme(lines):
    return "\n".join(["# T", "", "```bash"] + list(lines) + ["```", ""])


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
        tmp = tempfile.mkdtemp(prefix="rc-r3-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        r = Run(tmp, readme_text, env_extra, args_extra, limit)
        self.assertIsNotNone(r.result, r.why())
        return r


class NoSteps(Base):
    def test_e2e_nosteps_readme_without_install_lines(self):
        r = self.run_check(readme(["python demo.py"]))
        self.assertEqual(r.result.get("extracted"), 0, r.why())
        self.assertEqual(r.result.get("status"), "no_steps", r.why())

    def test_e2e_nosteps_readme_read_failed(self):
        r = self.run_check("", {"FAKE_README_RC": 1})
        self.assertEqual(r.result.get("status"), "no_steps", r.why())
        self.assertEqual(r.result.get("readme_exit_code"), 1, r.why())

    def test_e2e_nosteps_control_one_step_passes(self):
        r = self.run_check(readme(["pip install a"]))
        self.assertEqual(r.result.get("status"), "passed", r.why())
        self.assertNotIn("readme_exit_code", r.result)


class CutByLimit(Base):
    def test_e2e_cut_last_step_makes_incomplete(self):
        r = self.run_check(readme(["pip install a"]), {"FAKE_STEP_TEXT": "PROCESS_EXECUTION_TIMEOUT", "FAKE_STEP_RC": 1,
                                                       "README_CHECK_STEP_TIMEOUT": 240}, ["--deadline", "12"])
        self.assertEqual(r.result["steps"][0].get("status"), "timeout", r.result["steps"])
        self.assertEqual(r.result.get("status"), "incomplete", r.why())
        self.assertIs(r.result.get("deadline_hit"), True, r.why())

    def test_e2e_cut_control_own_timeout_is_not_incomplete(self):
        # the step used its normal timeout (not cut by the overall limit): timeout stays "unknown",
        # so the run is not_verified (it was "passed" before not_verified existed), and not incomplete
        r = self.run_check(readme(["pip install a"]), {"FAKE_STEP_TEXT": "PROCESS_EXECUTION_TIMEOUT", "FAKE_STEP_RC": 1,
                                                       "README_CHECK_STEP_TIMEOUT": 5}, ["--deadline", "60"])
        self.assertEqual(r.result["steps"][0].get("status"), "timeout", r.result["steps"])
        self.assertEqual(r.result.get("status"), "not_verified", r.why())
        self.assertFalse(r.result.get("deadline_hit", False), r.why())


class BoundedMatching(Base):
    def test_e2e_match_long_line_is_fast(self):
        # about 1 MB on one line; matching it whole took minutes
        r = self.run_check(readme(["pip install a"]), {"FAKE_STEP_TEXT": "403 Forbidden ", "FAKE_STEP_REPEAT": 70000,
                                                       "FAKE_STEP_RC": 1}, limit=120)
        self.assertLess(r.elapsed, 20, r.why())
        self.assertEqual(r.result.get("status"), "failed", r.why())

    def test_e2e_match_log_tail_lines_short(self):
        r = self.run_check(readme(["pip install a"]), {"FAKE_STEP_TEXT": "x", "FAKE_STEP_REPEAT": 300000,
                                                       "FAKE_STEP_RC": 1}, limit=120)
        for line in r.result["steps"][0]["log_tail"]:
            self.assertLessEqual(len(line), 2000)

    def test_e2e_match_control_proxy_line_is_box_limit(self):
        r = self.run_check(readme(["pip install a"]), {"FAKE_STEP_TEXT": "ERROR: 403 Forbidden from the proxy\n",
                                                       "FAKE_STEP_RC": 1})
        self.assertEqual(r.result["steps"][0].get("status"), "box_limit", r.result["steps"])

    def test_e2e_match_control_timeout_mark_at_end(self):
        r = self.run_check(readme(["pip install a"]), {"FAKE_STEP_TEXT": "x" * 5000 + "\ncommand execution timeout\n",
                                                       "FAKE_STEP_RC": 1})
        self.assertEqual(r.result["steps"][0].get("status"), "timeout", r.result["steps"])


class ShortCommands(Base):
    @classmethod
    def setUpClass(cls):
        cls.long_cmd = "pip install " + "a" * 80000

    def test_e2e_cmd_kept_short_in_steps_and_first_failure(self):
        r = self.run_check(readme([self.long_cmd]), {"FAKE_STEP_RC": 1})
        self.assertEqual(r.result.get("status"), "failed", r.why())
        self.assertLessEqual(len(r.result["steps"][0]["cmd"]), 1000)
        self.assertLessEqual(len(r.result["first_failure"]["cmd"]), 1000)

    def test_e2e_cmd_sandbox_runs_full_line(self):
        r = self.run_check(readme([self.long_cmd]), {"FAKE_STEP_RC": 1})
        runs = [c for c in r.calls if c and c[0] == "exec" and "pip install" in c[-1]]
        self.assertEqual(len(runs), 1, r.calls)
        self.assertIn(self.long_cmd, runs[0][-1])


class Clone(Base):
    def test_e2e_clone_error_line_short(self):
        r = self.run_check(readme(["pip install a"]), {"FAKE_CLONE_RC": 128, "FAKE_CLONE_LONG_LINE": 200000})
        self.assertEqual(r.result.get("status"), "clone_failed", r.why())
        self.assertLessEqual(len(r.result.get("error_line", "")), 1000)

    def test_e2e_clone_slow_stops_before_setup(self):
        # the clone leaves about 3 s of an 8 s limit: no setup call may start after it
        r = self.run_check(readme(["pip install a"]), {"FAKE_CLONE_SLEEP": 5}, ["--deadline", "8"])
        self.assertEqual(r.result.get("status"), "incomplete", r.why())
        self.assertFalse([c for c in r.calls if c and c[0] == "exec" and "apt.conf" in c[-1]], r.calls)
        self.assertEqual(r.calls[-1][0], "delete", r.calls)


class Render(unittest.TestCase):
    def render(self, result):
        tmp = tempfile.mkdtemp(prefix="rc-r3-render-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        src = os.path.join(tmp, "result.json")
        with open(src, "w", encoding="utf-8") as f:
            json.dump(result, f)
        out = os.path.join(tmp, "report.html")
        p = subprocess.run([sys.executable, "-B", RENDER, src, "-o", out], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr[-400:])
        with open(out, encoding="utf-8") as f:
            return f.read()

    def base(self, status, steps):
        return {"url": URL, "status": status, "readme": readme(["pip install a", "pip install b"]),
                "steps": steps, "box_python": "Python 3.12", "last_commit": "2020-01-31", "sandbox_deleted": True}

    def test_render_incomplete_not_all_passed(self):
        steps = [{"line": 4, "cmd": "pip install a", "status": "pass", "exit_code": 0},
                 {"line": 5, "cmd": "pip install b", "status": "skip", "note": "not run (overall time limit)"}]
        page = self.render({**self.base("incomplete", steps), "deadline_hit": True})
        self.assertNotIn("ALL PASSED", page)
        self.assertIn("NOT FINISHED", page)

    def test_render_incomplete_describes_unread_readme(self):
        steps = [{"line": 4, "cmd": "pip install a", "status": "pass", "exit_code": 0}]
        page = self.render({**self.base("incomplete", steps), "readme_truncated": True})
        self.assertIn("Part of the README was not read", page)
        self.assertNotIn("ALL PASSED", page)
        self.assertNotIn("The overall time limit was reached", page)

    def test_render_invalid_url_not_checked(self):
        page = self.render({"url": "file:///x", "status": "invalid_url", "error": "not an accepted GitHub repo URL",
                            "steps": []})
        self.assertNotIn("ALL PASSED", page)
        self.assertIn("NOT CHECKED", page)
        self.assertIn("not an accepted GitHub repo URL", page)

    def test_render_error_not_checked(self):
        page = self.render({"url": URL, "status": "error", "error": "no result from readme_check", "steps": []})
        self.assertNotIn("ALL PASSED", page)
        self.assertIn("NOT CHECKED", page)

    def test_render_no_steps_panel(self):
        page = self.render(self.base("no_steps", []))
        self.assertNotIn("ALL PASSED", page)
        self.assertIn("NO STEPS", page)

    def test_render_control_passed_is_all_passed(self):
        steps = [{"line": 4, "cmd": "pip install a", "status": "pass", "exit_code": 0},
                 {"line": 5, "cmd": "pip install b", "status": "pass", "exit_code": 0}]
        page = self.render(self.base("passed", steps))
        self.assertIn("ALL PASSED", page)


class Pipes(unittest.TestCase):
    def test_unit_pipes_closed(self):
        import readme_check
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            readme_check.run_bounded([sys.executable, "-c", "print('hello')"], timeout=30)
            gc.collect()
        self.assertFalse([w for w in caught if issubclass(w.category, ResourceWarning)],
                         [str(w.message) for w in caught])


if __name__ == "__main__":
    unittest.main()
