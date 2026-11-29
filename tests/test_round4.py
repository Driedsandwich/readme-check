"""Fourth round: a timed-out create or delete still ends cleanly.

test_e2e_create_* a create that runs out of time is followed by a delete of that name, and the run exits 2
test_e2e_delete_* a delete that runs out of time is recorded as sandbox_deleted false in result.json
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "readme_check.py")
URL = "https://github.com/openai/baselines"

FAKE = r'''
import json, os, sys, time
argv = sys.argv[1:]
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps(argv) + "\n")
if argv and argv[0] == "create":
    time.sleep(float(os.environ.get("FAKE_CREATE_SLEEP", "0")))
    sys.exit(0)
if argv and argv[0] == "delete":
    time.sleep(float(os.environ.get("FAKE_DELETE_SLEEP", "0")))
    sys.exit(0)
cmd = argv[-1] if argv else ""
if "cat $(ls README" in cmd:
    sys.stdout.write("# T\n\n```bash\npip install a\n```\n")
sys.exit(0)
'''


class Base(unittest.TestCase):
    def run_check(self, env_extra, args_extra, limit=60):
        tmp = tempfile.mkdtemp(prefix="rc-r4-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        fake = os.path.join(tmp, "daytona")
        with open(fake, "w", encoding="utf-8") as f:
            f.write("#!" + sys.executable + "\n" + FAKE)
        os.chmod(fake, 0o755)
        log = os.path.join(tmp, "calls.jsonl")
        out = os.path.join(tmp, "out")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("README_CHECK_", "FAKE_"))}
        env.pop("NOSANA_URL", None)
        env.update({"DAYTONA_BIN": fake, "FAKE_LOG": log})
        env.update({k: str(v) for k, v in env_extra.items()})
        proc = subprocess.run([sys.executable, "-B", SCRIPT, URL, "--out", out] + args_extra,
                              capture_output=True, text=True, env=env, timeout=limit, cwd=tmp)
        calls = []
        if os.path.exists(log):
            with open(log, encoding="utf-8") as f:
                calls = [json.loads(line) for line in f]
        result = None
        path = os.path.join(out, "result.json")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                result = json.load(f)
        return proc, calls, result


class CreateTimeout(Base):
    @classmethod
    def setUpClass(cls):
        cls.case = Base("run_check")
        cls.proc, cls.calls, cls.result = cls.case.run_check({"FAKE_CREATE_SLEEP": 1000}, ["--deadline", "4"])

    @classmethod
    def tearDownClass(cls):
        cls.case.doCleanups()

    def test_e2e_create_timeout_deletes_that_name(self):
        verbs = [c[0] for c in self.calls if c]
        self.assertEqual(verbs[0], "create", self.calls)
        self.assertIn("delete", verbs, self.calls)
        name = self.calls[0][self.calls[0].index("--name") + 1]
        deletes = [c for c in self.calls if c and c[0] == "delete"]
        self.assertIn(name, deletes[0], self.calls)

    def test_e2e_create_timeout_exits_2_without_traceback(self):
        self.assertEqual(self.proc.returncode, 2, self.proc.stderr[-400:])
        self.assertNotIn("Traceback", self.proc.stderr)

    def test_e2e_create_timeout_runs_nothing_in_the_box(self):
        self.assertFalse([c for c in self.calls if c and c[0] == "exec"], self.calls)


class DeleteTimeout(Base):
    def test_e2e_delete_timeout_recorded(self):
        proc, calls, result = self.run_check({"FAKE_DELETE_SLEEP": 1000, "README_CHECK_DELETE_TIMEOUT": 2}, [])
        self.assertNotIn("Traceback", proc.stderr)
        self.assertIsNotNone(result, proc.stderr[-400:])
        self.assertIs(result.get("sandbox_deleted"), False, result)
        self.assertEqual(result.get("status"), "passed", result)

    def test_e2e_delete_control_quick_delete_recorded_true(self):
        proc, calls, result = self.run_check({"README_CHECK_DELETE_TIMEOUT": 30}, [])
        self.assertIsNotNone(result, proc.stderr[-400:])
        self.assertIs(result.get("sandbox_deleted"), True, result)


if __name__ == "__main__":
    unittest.main()
