import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(REPO, "readme_check.py")

STUB = """#!/usr/bin/env python3
import json, os, sys
with open(os.environ["FAKE_DAYTONA_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
sys.exit(0)
"""


class UrlBoundaryTest(unittest.TestCase):
    def run_check(self, url):
        tmp = tempfile.mkdtemp(prefix="rc-test-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        stub = os.path.join(tmp, "daytona")
        with open(stub, "w", encoding="utf-8") as f:
            f.write(STUB)
        os.chmod(stub, 0o755)
        log = os.path.join(tmp, "calls.jsonl")
        env = dict(os.environ)
        env["DAYTONA_BIN"] = stub
        env["FAKE_DAYTONA_LOG"] = log
        env["README_CHECK_STEP_TIMEOUT"] = "1"
        proc = subprocess.run(
            [sys.executable, SCRIPT, url, "--out", os.path.join(tmp, "out")],
            capture_output=True, text=True, env=env, timeout=60,
        )
        calls = []
        if os.path.exists(log):
            with open(log, encoding="utf-8") as f:
                calls = [json.loads(line) for line in f if line.strip()]
        return proc, calls

    def assert_no_sandbox(self, url):
        proc, calls = self.run_check(url)
        verbs = [c[0] for c in calls if c]
        self.assertNotIn("create", verbs, msg=url)
        self.assertNotIn("exec", verbs, msg=url)
        self.assertNotEqual(proc.returncode, 0, msg=url)

    def test_file_url_is_rejected(self):
        self.assert_no_sandbox("file:///tmp/example-repo")

    def test_non_github_host_is_rejected(self):
        self.assert_no_sandbox("https://gitlab.com/example/repo")

    def test_scp_style_url_is_rejected(self):
        self.assert_no_sandbox("git@github.com:example/repo.git")


if __name__ == "__main__":
    unittest.main()
