"""Steps run where a reader would run them, and nothing unchecked counts as passed.

The fake `daytona exec` runs the step in a real bash inside a temp folder, so `cd` and exit codes are real.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
import readme_check  # noqa: E402

URL = "https://github.com/openai/baselines"
FAKE = r'''
import os, subprocess, sys
argv = sys.argv[1:]
if not argv or argv[0] != "exec":
    sys.exit(0)
box, cmd = os.environ["FAKE_BOX"], argv[-1]
if "cat $(ls README" in cmd:
    sys.stdout.write(open(os.environ["FAKE_README"], encoding="utf-8").read())
    sys.exit(0)
cmd = cmd.replace("/home/daytona", box)
stubs = 'make() { pwd -P >> "$FAKE_BOX/ran"; [ -e Makefile ]; }; pip() { echo "pip $*" >> "$FAKE_BOX/ran"; [ "$2" != bad ] && [ $# -gt 1 ]; }; git() { echo "git $PWD" >> "$FAKE_BOX/ran"; mkdir -p baselines; }; '
sys.exit(subprocess.run(["bash", "-c", stubs + cmd]).returncode)
'''


class Base(unittest.TestCase):
    def run_check(self, lines, args=()):
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="rc-acc-"))
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        box = os.path.join(tmp, "box")
        repo = readme_check.REPO_DIR.replace("/home/daytona", box)
        os.makedirs(os.path.join(repo, "src"))
        open(os.path.join(repo, "src", "Makefile"), "w").close()
        fake, readme, out = (os.path.join(tmp, n) for n in ("daytona", "readme", "out"))
        with open(fake, "w", encoding="utf-8") as f:
            f.write("#!" + sys.executable + "\n" + FAKE)
        os.chmod(fake, 0o755)
        with open(readme, "w", encoding="utf-8") as f:
            f.write("# T\n\n```bash\n" + "\n".join(lines) + "\n```\n")
        env = {k: v for k, v in os.environ.items() if not k.startswith(("README_CHECK_", "FAKE_"))}
        env.update({"DAYTONA_BIN": fake, "FAKE_BOX": box, "FAKE_README": readme})
        proc = subprocess.run([sys.executable, "-B", os.path.join(ROOT, "readme_check.py"), URL, "--out", out, *args],
                              capture_output=True, text=True, env=env, timeout=60, cwd=tmp)
        ran = os.path.join(box, "ran")
        self.ran = [x.replace(repo, "REPO") for x in open(ran, encoding="utf-8").read().splitlines() if not x.startswith("git ")] if os.path.exists(ran) else []
        self.assertTrue(os.path.exists(os.path.join(out, "result.json")), proc.stderr)
        with open(os.path.join(out, "result.json"), encoding="utf-8") as f:
            self.out = out
            return json.load(f)


class WorkingFolder(Base):
    def test_chained_directory_changes_do_not_verify_an_install(self):
        r = self.run_check(["cd src ; cd .. && cd src"])
        self.assertEqual((r["status"], r["verified_steps"]), ("not_verified", 0))

    def test_command_after_cd_on_one_line_is_run(self):
        r = self.run_check(["cd src && make install"])
        self.assertEqual(self.ran, ["REPO/src"])
        self.assertEqual((r["status"], r["verified_steps"]), ("passed", 1))

    def test_failing_command_after_cd_is_reported(self):
        r = self.run_check(["cd src && pip install bad"])
        self.assertEqual(r["status"], "failed")

    def test_later_steps_follow_the_folder(self):
        self.run_check(["cd src && make install", "make install"])
        self.assertEqual(self.ran, ["REPO/src", "REPO/src"])

    def test_going_back_on_the_same_line(self):
        self.run_check(["cd src && make install && cd ..", "cd src", "make install"])
        self.assertEqual(self.ran, ["REPO/src", "REPO/src"])

    def test_missing_folder_is_unknown_not_passed_or_failed(self):
        for lines in (["cd build", "pip install a"], ["cd build && pip install a"]):
            r = self.run_check(lines)
            self.assertEqual(self.ran, [], lines)  # never run in some other folder
            self.assertEqual(r["status"], "not_verified", lines)
            self.assertIsNone(r.get("first_failure"), lines)


class Extraction(Base):
    def test_backslash_in_comment_does_not_swallow_the_next_step(self):
        r = self.run_check(["pip install 'ok#tag' # path: C:\\work\\", "make install"])
        self.assertEqual(self.ran, ["pip install ok#tag", "REPO"])
        self.assertEqual((r["status"], r.get("first_failure", {}).get("line")), ("failed", 5))

    def test_install_in_a_comment_does_not_select_a_command(self):
        r = self.run_check(["pip list # install is above # example", "pip install ok"])
        self.assertEqual((r["status"], self.ran), ("passed", ["pip install ok"]))

    def test_standalone_make_uninstall_is_not_an_install_step(self):
        steps = readme_check.extract_steps("~~~sh\nmake all\nmake uninstall DESTDIR=./staging # cleanup\n"
                                          "make uninstall && make install\nmake install PREFIX=/opt/example\n~~~\n")
        self.assertEqual([s["line"] for s in steps], [2, 4, 5])

    def test_continued_line_is_one_step(self):
        steps = readme_check.extract_steps("```bash\npip install \\\n    requests \\\n    flask\npip install b\n```\n")
        self.assertEqual([(s["line"], s["cmd"]) for s in steps], [(2, "pip install requests flask"), (5, "pip install b")])

    def test_steps_over_the_limit_are_not_passed(self):
        r = self.run_check(["pip install a", "pip install b", "pip install bad"], ["--max-steps", "2"])
        self.assertEqual((r["status"], r["steps_over_limit"]), ("incomplete", 1))
        page = subprocess.run([sys.executable, "-B", os.path.join(ROOT, "render_report.py"), os.path.join(self.out, "result.json")],
                              capture_output=True, text=True, cwd=self.out)
        self.assertEqual(page.returncode, 0, page.stderr)

    def test_steps_at_the_limit_pass(self):
        r = self.run_check(["pip install a", "pip install b"], ["--max-steps", "2"])
        self.assertEqual(r["status"], "passed")
        self.assertNotIn("steps_over_limit", r)

    def test_clone_of_itself_with_options(self):
        for line in (f"git clone --depth 1 {URL}", f"git clone -b main {URL}.git", f"git clone {URL}"):
            r = self.run_check([line, "pip install a"])
            self.assertEqual(r["start_dir"], "/home/daytona/work", line)
        self.assertNotEqual(self.run_check(["git clone --depth 1 https://github.com/a/other"])["start_dir"], "/home/daytona/work")


class ShortInstallCommands(unittest.TestCase):
    def commands(self, text):
        import readme_check
        return [s["cmd"] for s in readme_check.extract_steps("```bash\n" + text + "\n```\n")]

    def test_lockfile_and_short_installs_are_checked(self):
        for line in ("npm ci", "npm ci --omit=dev", "npm clean-install", "npm i", "npm i -D vite", "pnpm i",
                     "yarn", "yarn --frozen-lockfile", "npm --version && yarn", "npm install"):
            self.assertEqual(self.commands(line), [line])

    def test_other_package_commands_stay_out(self):
        for line in ("npm run ci", "npm init", "npm run i18n", "npm test", "npx ci", "yarn dev", "yarn build --watch", "pnpm init"):
            self.assertEqual(self.commands(line), [], line)


class Explain(unittest.TestCase):
    def test_failed_write_keeps_the_result(self):
        import explain
        with tempfile.TemporaryDirectory() as d:
            path = os.path.join(d, "result.json")
            before = json.dumps({"first_failure": {"line": 1, "cmd": "x", "exit_code": 1, "error_line": "e"}, "steps": []})
            with open(path, "w", encoding="utf-8") as f:
                f.write(before)
            real, argv = json.dump, sys.argv
            def broken(obj, f, **kw):
                f.write("{")
                raise OSError("disk full")
            os.environ.pop("NOSANA_URL", None)
            explain.json.dump, sys.argv = broken, ["explain.py", path]
            try:
                with self.assertRaises(OSError):
                    explain.main()
            finally:
                explain.json.dump, sys.argv = real, argv
            with open(path, encoding="utf-8") as f:
                self.assertEqual(f.read(), before)
            self.assertEqual(os.listdir(d), ["result.json"])


if __name__ == "__main__":
    unittest.main()
