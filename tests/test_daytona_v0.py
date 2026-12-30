"""Which Daytona CLI is called, and the step count on the NOT VERIFIED report.

test_e2e_bin_*     without DAYTONA_BIN, a `daytona-v0` on PATH (the 0.x line) is preferred over `daytona`
test_render_*      the NOT VERIFIED report counts only checked steps (cd steps are not counted)
test_docs_*        the README and the changelog say how to get a supported CLI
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
RENDER = os.path.join(ROOT, "render_report.py")
URL = "https://github.com/openai/baselines"

FAKE = r'''
import json, os, sys
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps({"bin": os.path.basename(sys.argv[0]), "argv": sys.argv[1:]}) + "\n")
argv = sys.argv[1:]
if argv and argv[0] == "exec" and "cat $(ls README" in argv[-1]:
    sys.stdout.write("# T\n\n```bash\npip install a\n```\n")
sys.exit(0)
'''


class Bin(unittest.TestCase):
    def run_with(self, names, daytona_bin=None):
        tmp = tempfile.mkdtemp(prefix="rc-v0-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        bindir = os.path.join(tmp, "bin")
        os.mkdir(bindir)
        for n in names:
            p = os.path.join(bindir, n)
            with open(p, "w", encoding="utf-8") as f:
                f.write("#!" + sys.executable + "\n" + FAKE)
            os.chmod(p, 0o755)
        log = os.path.join(tmp, "calls.jsonl")
        env = {k: v for k, v in os.environ.items()
               if not k.startswith(("README_CHECK_", "FAKE_")) and k not in ("DAYTONA_BIN", "NOSANA_URL")}
        env.update({"PATH": bindir + os.pathsep + "/usr/bin" + os.pathsep + "/bin", "FAKE_LOG": log})
        if daytona_bin:
            env["DAYTONA_BIN"] = os.path.join(bindir, daytona_bin)
        p = subprocess.run([sys.executable, "-B", SCRIPT, URL, "--out", os.path.join(tmp, "out")],
                           capture_output=True, text=True, env=env, timeout=60, cwd=tmp, stdin=subprocess.DEVNULL)
        calls = []
        if os.path.exists(log):
            with open(log, encoding="utf-8") as f:
                calls = [json.loads(line) for line in f]
        return p, calls

    def test_e2e_bin_prefers_daytona_v0(self):
        p, calls = self.run_with(["daytona", "daytona-v0"])
        self.assertTrue(calls, p.stderr[-400:])
        self.assertEqual({c["bin"] for c in calls}, {"daytona-v0"}, calls)

    def test_e2e_bin_control_only_daytona(self):
        p, calls = self.run_with(["daytona"])
        self.assertTrue(calls, p.stderr[-400:])
        self.assertEqual({c["bin"] for c in calls}, {"daytona"}, calls)

    def test_e2e_bin_control_env_wins(self):
        p, calls = self.run_with(["daytona", "daytona-v0", "my-daytona"], daytona_bin="my-daytona")
        self.assertTrue(calls, p.stderr[-400:])
        self.assertEqual({c["bin"] for c in calls}, {"my-daytona"}, calls)

    def test_e2e_bin_v0_gets_the_0x_command_forms(self):
        p, calls = self.run_with(["daytona-v0"])
        verbs = [c["argv"][0] for c in calls if c["argv"]]
        self.assertEqual(verbs[0], "create", calls)
        self.assertIn("--ttl", calls[0]["argv"], calls)
        self.assertEqual(verbs[-1], "delete", calls)


class Render(unittest.TestCase):
    def render(self, steps, lines):
        tmp = tempfile.mkdtemp(prefix="rc-v0-render-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        res = {"url": URL, "status": "not_verified", "steps": steps, "sandbox_deleted": True,
               "readme": "\n".join(["# T", "", "```bash"] + lines + ["```", ""])}
        src = os.path.join(tmp, "result.json")
        with open(src, "w", encoding="utf-8") as f:
            json.dump(res, f)
        out = os.path.join(tmp, "report.html")
        p = subprocess.run([sys.executable, "-B", RENDER, src, "-o", out], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr[-400:])
        with open(out, encoding="utf-8") as f:
            return f.read()

    def test_render_cd_and_box_limit_counts_zero(self):
        page = self.render([{"line": 4, "cmd": "cd docs", "status": "pass", "exit_code": 0, "note": "cd"},
                            {"line": 5, "cmd": "pip install b", "status": "box_limit", "exit_code": 1}],
                           ["cd docs", "pip install b"])
        self.assertIn("NOT VERIFIED", page)
        self.assertIn("0 of 2 install steps", page)
        self.assertNotIn("1 of 2 install steps", page)

    def test_render_control_pass_and_box_limit_counts_one(self):
        page = self.render([{"line": 4, "cmd": "pip install a", "status": "pass", "exit_code": 0},
                            {"line": 5, "cmd": "pip install b", "status": "box_limit", "exit_code": 1}],
                           ["pip install a", "pip install b"])
        self.assertIn("1 of 2 install steps", page)


def read(name):
    with open(os.path.join(ROOT, name), encoding="utf-8") as f:
        return f.read()


class Docs(unittest.TestCase):
    def test_docs_readme_installs_daytona_v0(self):
        self.assertIn("daytonaio/cli/daytona-v0", read("README.md"))

    def test_docs_changelog_names_daytona_v0(self):
        self.assertIn("daytona-v0", read("CHANGELOG.md"))

    def test_docs_explain_command_can_be_copied_without_an_endpoint(self):
        example = next(line for line in read("README.md").splitlines()
                       if "python3 explain.py out/baselines/result.json" in line)
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copy(os.path.join(ROOT, "explain.py"), tmp)
            result = os.path.join(tmp, "out", "baselines", "result.json")
            os.makedirs(os.path.dirname(result))
            with open(result, "w", encoding="utf-8") as f:
                json.dump({"first_failure": {"line": 3, "cmd": "make", "exit_code": 1,
                                            "error_line": "missing toolchain"}, "steps": []}, f)
            p = subprocess.run(["bash", "-c", example], cwd=tmp, env=dict(os.environ, NOSANA_URL=""),
                               capture_output=True, text=True, timeout=20)
            self.assertEqual(p.returncode, 0, p.stderr)
            with open(result, encoding="utf-8") as f:
                self.assertEqual(json.load(f)["reason"], "missing toolchain")


if __name__ == "__main__":
    unittest.main()
