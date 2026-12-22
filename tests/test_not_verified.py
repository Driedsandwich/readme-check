"""`passed` means a real install command was checked; otherwise the run is `not_verified`.

test_e2e_status_*   the run status from readme_check.py (passed / not_verified / failed / incomplete / no_steps)
test_e2e_count_*    verified_steps in result.json and in the one-line summary
test_e2e_stdin_*    sandbox commands never read the caller's stdin
test_mcp_*          mcp_server passes the new status and count on, and starts its child without stdin
test_render_*       the report page says NOT VERIFIED (never ALL PASSED) for not_verified
test_docs_*         the user-facing texts name the new status
"""
import contextlib
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SCRIPT = os.path.join(ROOT, "readme_check.py")
RENDER = os.path.join(ROOT, "render_report.py")
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

URL = "https://github.com/openai/baselines"

# A stand-in for the Daytona CLI. README steps decide their own outcome by the package name:
#   ok  -> exit 0          net -> sandbox network limit (box_limit)
#   slow -> step timeout   bad -> a real failure
FAKE = r'''
import json, os, sys
argv = sys.argv[1:]
data = sys.stdin.read() if not sys.stdin.closed else ""
with open(os.environ["FAKE_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps({"argv": argv, "stdin": data}) + "\n")
if not argv or argv[0] != "exec":
    sys.exit(0)
cmd = argv[-1]
if "cat $(ls README" in cmd:
    with open(os.environ["FAKE_README"], encoding="utf-8") as f:
        sys.stdout.write(f.read())
    sys.exit(0)
if " clone --depth" in cmd or "apt.conf" in cmd or "git -C" in cmd or "mkdir -p" in cmd:
    sys.exit(0)
if "install net" in cmd:
    sys.stderr.write("Could not resolve host: pypi.org\n")
    sys.exit(1)
if "install slow" in cmd:
    sys.stderr.write("PROCESS_EXECUTION_TIMEOUT\n")
    sys.exit(1)
if "install bad" in cmd:
    sys.stderr.write("ERROR: boom\n")
    sys.exit(1)
sys.exit(0)
'''


def readme(lines):
    return "\n".join(["# T", "", "```bash"] + list(lines) + ["```", ""])


class Run:
    def __init__(self, tmp, readme_text, args_extra, stdin_text):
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
        self.proc = subprocess.run([sys.executable, "-B", SCRIPT, URL, "--out", self.out] + (args_extra or []),
                                   capture_output=True, text=True, env=env, timeout=60, cwd=tmp,
                                   input=stdin_text if stdin_text is not None else "")
        self.result = None
        path = os.path.join(self.out, "result.json")
        if os.path.exists(path):
            with open(path, encoding="utf-8") as f:
                self.result = json.load(f)
        self.calls = []
        if os.path.exists(self.log):
            with open(self.log, encoding="utf-8") as f:
                self.calls = [json.loads(line) for line in f]
        lines = [l for l in self.proc.stdout.splitlines() if l.strip().startswith("{")]
        self.summary = json.loads(lines[-1]) if lines else None

    def why(self):
        return f"rc={self.proc.returncode} stderr={self.proc.stderr[-400:]!r} result={self.result!r}"


class Base(unittest.TestCase):
    def run_check(self, lines, args_extra=None, stdin_text=None):
        tmp = tempfile.mkdtemp(prefix="rc-nv-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        r = Run(tmp, readme(lines), args_extra, stdin_text)
        self.assertIsNotNone(r.result, r.why())
        return r

    def statuses(self, r):
        return [s.get("status") for s in r.result["steps"]]


class Status(Base):
    def test_e2e_status_cd_only_is_not_verified(self):
        r = self.run_check(["cd docs"])
        self.assertEqual(self.statuses(r), ["pass"], r.why())
        self.assertEqual(r.result.get("status"), "not_verified", r.why())

    def test_e2e_status_two_cd_only_is_not_verified(self):
        r = self.run_check(["cd docs", "cd .."])
        self.assertEqual(r.result.get("status"), "not_verified", r.why())

    def test_e2e_status_box_limit_only_is_not_verified(self):
        r = self.run_check(["pip install net"])
        self.assertEqual(self.statuses(r), ["box_limit"], r.why())
        self.assertEqual(r.result.get("status"), "not_verified", r.why())

    def test_e2e_status_timeout_only_is_not_verified(self):
        r = self.run_check(["pip install slow"])
        self.assertEqual(self.statuses(r), ["timeout"], r.why())
        self.assertEqual(r.result.get("status"), "not_verified", r.why())
        self.assertFalse(r.result.get("deadline_hit", False), r.why())

    def test_e2e_status_pass_and_box_limit_is_not_verified(self):
        r = self.run_check(["pip install ok", "pip install net"])
        self.assertEqual(self.statuses(r), ["pass", "box_limit"], r.why())
        self.assertEqual(r.result.get("status"), "not_verified", r.why())

    def test_e2e_status_pass_and_timeout_is_not_verified(self):
        r = self.run_check(["pip install ok", "pip install slow"])
        self.assertEqual(r.result.get("status"), "not_verified", r.why())

    def test_e2e_status_cd_and_box_limit_is_not_verified(self):
        r = self.run_check(["cd docs", "pip install net"])
        self.assertEqual(r.result.get("status"), "not_verified", r.why())

    # controls: real checked steps still give "passed", failures still win
    def test_e2e_status_control_one_real_pass_is_passed(self):
        r = self.run_check(["pip install ok"])
        self.assertEqual(r.result.get("status"), "passed", r.why())

    def test_e2e_status_control_cd_and_real_pass_is_passed(self):
        r = self.run_check(["cd docs", "pip install ok"])
        self.assertEqual(self.statuses(r), ["pass", "pass"], r.why())
        self.assertEqual(r.result.get("status"), "passed", r.why())

    def test_e2e_status_control_two_real_passes_is_passed(self):
        r = self.run_check(["pip install ok", "pip install ok2"])
        self.assertEqual(r.result.get("status"), "passed", r.why())

    def test_e2e_status_control_box_limit_then_fail_is_failed(self):
        r = self.run_check(["pip install net", "pip install bad"])
        self.assertEqual(r.result.get("status"), "failed", r.why())

    def test_e2e_status_control_timeout_then_fail_is_failed(self):
        r = self.run_check(["pip install slow", "pip install bad"])
        self.assertEqual(r.result.get("status"), "failed", r.why())

    def test_e2e_status_control_cd_then_fail_is_failed(self):
        r = self.run_check(["cd docs", "pip install bad"])
        self.assertEqual(r.result.get("status"), "failed", r.why())

    def test_e2e_status_control_no_steps_stays_no_steps(self):
        r = self.run_check(["echo hello"])
        self.assertEqual(r.result.get("extracted"), 0, r.why())
        self.assertEqual(r.result.get("status"), "no_steps", r.why())

    def test_e2e_status_control_deadline_stays_incomplete(self):
        # 1 second overall: the setup itself stops, the run is incomplete (never not_verified)
        r = self.run_check(["pip install ok"], ["--deadline", "1"])
        self.assertEqual(r.result.get("status"), "incomplete", r.why())


class Count(Base):
    def test_e2e_count_cd_only_is_zero(self):
        r = self.run_check(["cd docs"])
        self.assertEqual(r.result.get("verified_steps"), 0, r.why())

    def test_e2e_count_excludes_cd_and_amber(self):
        r = self.run_check(["cd docs", "pip install ok", "pip install net", "pip install ok2"])
        self.assertEqual(r.result.get("verified_steps"), 2, r.why())

    def test_e2e_count_failed_run_counts_passes_before_failure(self):
        r = self.run_check(["pip install ok", "cd docs", "pip install bad"])
        self.assertEqual(r.result.get("status"), "failed", r.why())
        self.assertEqual(r.result.get("verified_steps"), 1, r.why())

    def test_e2e_count_in_summary_line(self):
        r = self.run_check(["cd docs", "pip install ok"])
        self.assertIsNotNone(r.summary, r.proc.stdout[-400:])
        self.assertEqual(r.summary.get("status"), "passed", r.summary)
        self.assertEqual(r.summary.get("verified_steps"), 1, r.summary)
        self.assertEqual(r.summary.get("passed"), 2, r.summary)  # unchanged: counts every pass, cd included


class Stdin(Base):
    def test_e2e_stdin_not_passed_to_sandbox_commands(self):
        r = self.run_check(["pip install ok"], stdin_text="caller-line-1\ncaller-line-2\n")
        self.assertTrue(r.calls, r.why())
        seen = [c["stdin"] for c in r.calls if c["stdin"]]
        self.assertEqual(seen, [], r.calls)

    def test_e2e_stdin_control_status_still_passed(self):
        r = self.run_check(["pip install ok"], stdin_text="caller-line\n")
        self.assertEqual(r.result.get("status"), "passed", r.why())


# ---------------------------------------------------------------- mcp_server
class _FakeProc:
    def __init__(self, args, kwargs, result):
        self.args, self.kwargs, self.pid, self.returncode = args, kwargs, 424242, 0
        if result is not None:
            out = args[args.index("--out") + 1]
            with open(os.path.join(out, "result.json"), "w", encoding="utf-8") as f:
                json.dump(result, f)

    def wait(self, timeout=None):
        return 0

    def poll(self):
        return 0


@contextlib.contextmanager
def mcp_module(result):
    started = []
    tmp = tempfile.mkdtemp(prefix="rc-nv-mcp-")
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

    def popen(args, *a, **kwargs):
        p = _FakeProc(list(args), kwargs, result)
        started.append(p)
        return p

    def run(args, *a, **kwargs):
        started.append(_FakeProc(list(args), kwargs, None))
        return subprocess.CompletedProcess(args, 0, "", "")

    env = {k: v for k, v in os.environ.items()
           if not k.startswith("README_CHECK_") and k not in ("NOSANA_URL", "DAYTONA_BIN")}
    try:
        with mock.patch.dict(sys.modules, {"mcp": stub_mcp, "mcp.server": stub_server,
                                            "mcp.server.fastmcp": stub_fastmcp}), \
                mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(tempfile, "tempdir", tmp):
            sys.modules.pop("mcp_server", None)
            sys.modules.pop("readme_check", None)
            mod = importlib.import_module("mcp_server")
            with mock.patch.object(subprocess, "Popen", popen), mock.patch.object(subprocess, "run", run), \
                    mock.patch.object(os, "killpg", lambda *a: None):
                yield mod, started
    finally:
        sys.modules.pop("mcp_server", None)
        shutil.rmtree(tmp, ignore_errors=True)


NV_RESULT = {"url": URL, "status": "not_verified", "extracted": 1, "verified_steps": 0, "sandbox_deleted": True,
             "steps": [{"line": 4, "cmd": "pip install net", "status": "box_limit", "exit_code": 1}]}


class Mcp(unittest.TestCase):
    def test_mcp_passes_not_verified_on(self):
        with mcp_module(NV_RESULT) as (mod, started):
            out = json.loads(mod.check_readme(URL))
        self.assertEqual(out.get("status"), "not_verified", out)

    def test_mcp_passes_verified_steps_on(self):
        with mcp_module({**NV_RESULT, "status": "passed", "verified_steps": 3}) as (mod, started):
            out = json.loads(mod.check_readme(URL))
        self.assertEqual(out.get("verified_steps"), 3, out)

    def test_mcp_child_has_no_stdin(self):
        with mcp_module(NV_RESULT) as (mod, started):
            mod.check_readme(URL)
        self.assertTrue(started)
        self.assertEqual(started[0].kwargs.get("stdin"), subprocess.DEVNULL, started[0].kwargs)

    def test_mcp_explain_has_no_stdin(self):
        with mcp_module(NV_RESULT) as (mod, started):
            with mock.patch.dict(os.environ, {"NOSANA_URL": "http://127.0.0.1:9"}):
                mod.check_readme(URL)
        explain = [p for p in started if any(str(a).endswith("explain.py") for a in p.args)]
        self.assertTrue(explain, [p.args for p in started])
        self.assertEqual(explain[0].kwargs.get("stdin"), subprocess.DEVNULL, explain[0].kwargs)

    def test_mcp_docstring_names_not_verified(self):
        with mcp_module(NV_RESULT) as (mod, started):
            doc = mod.check_readme.__doc__ or ""
        self.assertIn("not_verified", doc)
        self.assertIn("verified_steps", doc)


# ---------------------------------------------------------------- report page
class Render(unittest.TestCase):
    def render(self, result):
        tmp = tempfile.mkdtemp(prefix="rc-nv-render-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        src = os.path.join(tmp, "result.json")
        with open(src, "w", encoding="utf-8") as f:
            json.dump(result, f)
        out = os.path.join(tmp, "report.html")
        p = subprocess.run([sys.executable, "-B", RENDER, src, "-o", out], capture_output=True, text=True, timeout=60)
        self.assertEqual(p.returncode, 0, p.stderr[-400:])
        with open(out, encoding="utf-8") as f:
            return f.read()

    def base(self, status, lines, steps):
        return {"url": URL, "status": status, "readme": readme(lines), "steps": steps,
                "box_python": "Python 3.12", "last_commit": "2020-01-31", "sandbox_deleted": True}

    def test_render_cd_only_not_verified(self):
        steps = [{"line": 4, "cmd": "cd docs", "status": "pass", "exit_code": 0, "note": "cd"}]
        page = self.render({**self.base("not_verified", ["cd docs"], steps), "verified_steps": 0})
        self.assertIn("NOT VERIFIED", page)
        self.assertNotIn("ALL PASSED", page)
        self.assertNotIn("NOT CHECKED", page)

    def test_render_box_limit_not_verified(self):
        steps = [{"line": 4, "cmd": "pip install a", "status": "pass", "exit_code": 0},
                 {"line": 5, "cmd": "pip install b", "status": "box_limit", "exit_code": 1,
                  "note": "likely a sandbox network limit; the README may also be wrong"}]
        page = self.render({**self.base("not_verified", ["pip install a", "pip install b"], steps), "verified_steps": 1})
        self.assertIn("NOT VERIFIED", page)
        self.assertNotIn("ALL PASSED", page)

    def test_render_control_passed_still_all_passed(self):
        steps = [{"line": 4, "cmd": "pip install a", "status": "pass", "exit_code": 0}]
        page = self.render({**self.base("passed", ["pip install a"], steps), "verified_steps": 1})
        self.assertIn("ALL PASSED", page)
        self.assertNotIn("NOT VERIFIED", page)


# ---------------------------------------------------------------- texts for users
def read(name):
    with open(os.path.join(ROOT, name), encoding="utf-8") as f:
        return f.read()


class Docs(unittest.TestCase):
    def test_docs_agents_names_not_verified(self):
        self.assertIn("`not_verified`", read("AGENTS.md"))

    def test_docs_agents_names_verified_steps(self):
        self.assertIn("`verified_steps`", read("AGENTS.md"))

    def test_docs_readme_names_not_verified(self):
        self.assertIn("not_verified", read("README.md"))

    def test_docs_changelog_names_not_verified(self):
        self.assertTrue(os.path.exists(os.path.join(ROOT, "CHANGELOG.md")))
        self.assertIn("not_verified", read("CHANGELOG.md"))


if __name__ == "__main__":
    unittest.main()
