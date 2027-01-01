"""A CLI recheck cannot leave an earlier verdict at the current result path."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

import test_round3


CREATE = r'''
import os, sys, time
from pathlib import Path

if sys.argv[1] == "create":
    Path(os.environ["FAKE_CREATE"]).write_text("called", encoding="utf-8")
    if os.environ.get("FAKE_CHECK_CURRENT"):
        assert not os.path.lexists(os.environ["FAKE_CHECK_CURRENT"])
    if os.environ.get("FAKE_CREATE_SLEEP"):
        time.sleep(10)
    if os.environ.get("FAKE_CREATE_FAIL"):
        sys.stderr.write("create refused\nsecond diagnostic line\n")
        sys.exit(17)
if sys.argv[1] == "delete" and os.environ.get("FAKE_USER_RESULT"):
    Path(os.environ["FAKE_USER_RESULT"]).write_bytes(b"user file")
'''

BROKEN_WRITER = """
import errno, json, runpy, sys

def broken_dump(result, file, **kwargs):
    file.write('{"status":')
    raise OSError(errno.ENOSPC, "disk full")

json.dump = broken_dump
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""

NO_LINKS = """
import errno, os, runpy, sys

def no_link(*args, **kwargs):
    raise OSError(errno.ENOTSUP, "Operation not supported")

os.link = no_link
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""

NO_LINKS_LATE_FILE = """
import builtins, errno, os, runpy, sys

real_open, real_rename = open, os.rename

def no_link(*args, **kwargs):
    raise OSError(errno.ENOTSUP, "Operation not supported")

def late_file(target):
    if os.path.basename(str(target)) == 'result.json' and not os.path.lexists(target):
        with real_open(target, 'w') as f:
            f.write('another check')

def rename(source, target):
    late_file(target)
    real_rename(source, target)

def late_open(file, mode='r', *args, **kwargs):
    if 'x' in mode:
        late_file(file)
    return real_open(file, mode, *args, **kwargs)

os.link, os.rename, builtins.open = no_link, rename, late_open
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""

CONCURRENT_RECHECK = """
import os, runpy, subprocess, sys

popen = subprocess.Popen
replace = os.replace
other_started = False

def run_other_check():
    global other_started
    if other_started:
        return
    other_started = True
    other = subprocess.run([sys.executable, '-B', *sys.argv], capture_output=True,
                           env=dict(os.environ, FAKE_CREATE_FAIL='1'), timeout=10)
    assert other.returncode == 2 and b'create refused' in other.stderr, other

def replace_after_other_check(source, target):
    if os.path.basename(source) == 'result.json':
        run_other_check()
    replace(source, target)

def create_after_other_check(args, *more, **kwargs):
    if args[1:2] == ['create']:
        run_other_check()
    return popen(args, *more, **kwargs)

subprocess.Popen = create_after_other_check
os.replace = replace_after_other_check
sys.argv = sys.argv[1:]
runpy.run_path(sys.argv[0], run_name="__main__")
"""


class ResultRecheck(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="rc-recheck-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.fake = self.root / "daytona"
        self.fake.write_text("#!" + sys.executable + "\n" + CREATE + test_round3.FAKE, encoding="utf-8")
        self.fake.chmod(0o755)
        self.readme = self.root / "README.md"
        self.readme.write_text(test_round3.readme(["pip install ok # 日本語"]), encoding="utf-8")
        self.create = self.root / "create-called"
        self.out = self.root / "再確認"
        self.current = self.out / "result.json"
        self.previous = self.out / "result.json.previous"

    def check(self, *args, url=test_round3.URL, wrapper=None, **options):
        self.create.unlink(missing_ok=True)
        env = {k: v for k, v in os.environ.items() if not k.startswith(("README_CHECK_", "FAKE_"))}
        env.update(DAYTONA_BIN=str(self.fake), FAKE_CREATE=str(self.create),
                   FAKE_README=str(self.readme), FAKE_LOG=str(self.root / "calls.jsonl"), **options)
        prefix = ["-c", wrapper] if wrapper else []
        return subprocess.run([sys.executable, "-B", *prefix, test_round3.SCRIPT, url, "--out", str(self.out), *args],
                              capture_output=True, text=True, encoding="utf-8", env=env, timeout=20)

    def assert_no_result(self, proc, detail, previous=None):
        self.assertNotEqual(proc.returncode, 0, proc)
        self.assertEqual(proc.stdout, "")
        self.assertFalse(os.path.lexists(self.current))
        self.assertEqual(len(proc.stderr.splitlines()), 1, proc.stderr)
        self.assertIn(detail, proc.stderr)
        self.assertIn("no current result", proc.stderr)
        self.assertIn(str(previous) if previous else "no previous result", proc.stderr)
        self.assertTrue(self.create.exists())

    def test_success_then_create_failure_archives_the_pass_before_create(self):
        first = self.check()
        self.assertEqual(first.returncode, 0, first)
        self.assertEqual(json.loads(first.stdout)["status"], "passed")
        saved = self.current.read_bytes()
        self.assertIn("日本語".encode(), saved)
        proc = self.check(FAKE_CREATE_FAIL="1", FAKE_CHECK_CURRENT=str(self.current))
        self.assert_no_result(proc, "create refused", self.previous)
        self.assertEqual(self.previous.read_bytes(), saved)

    @unittest.skipIf(os.name == "nt", "os.rename never replaces a file on Windows")
    def test_a_file_that_appears_while_publishing_without_links_is_kept(self):
        proc = self.check(wrapper=NO_LINKS_LATE_FILE)
        self.assertNotEqual(proc.returncode, 0, proc)
        self.assertEqual(self.current.read_text(), "another check")

    def test_create_failure_in_fresh_directory(self):
        proc = self.check(FAKE_CREATE_FAIL="1")
        self.assert_no_result(proc, "second diagnostic line")
        self.assertEqual(list(self.out.iterdir()), [])

    def test_create_timeout_archives_and_still_attempts_cleanup(self):
        self.out.mkdir()
        self.current.write_bytes(b'{"status":"passed"}')
        proc = self.check("--deadline", "1", FAKE_CREATE_SLEEP="1")
        self.assert_no_result(proc, "create timed out", self.previous)
        self.assertEqual(self.previous.read_bytes(), b'{"status":"passed"}')
        calls = (self.root / "calls.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual([json.loads(line)[0] for line in calls], ["delete"])

    def test_missing_daytona_archives_and_reports_once(self):
        self.check()
        saved = self.current.read_bytes()
        self.fake.unlink()
        proc = self.check()
        self.assertNotEqual(proc.returncode, 0, proc)
        self.assertEqual(proc.stdout, "")
        self.assertFalse(os.path.lexists(self.current))
        self.assertEqual(len(proc.stderr.splitlines()), 1, proc.stderr)
        self.assertIn("no current result", proc.stderr)
        self.assertIn(str(self.previous), proc.stderr)
        self.assertEqual(self.previous.read_bytes(), saved)

    def test_existing_backup_names_are_preserved_on_success_and_retry(self):
        self.out.mkdir()
        self.previous.write_bytes("利用者のファイル".encode())
        numbered = self.out / "result.json.previous.1"
        numbered.symlink_to(self.root / "missing")
        for index in range(2, 50):
            (self.out / f"result.json.previous.{index}").mkdir()
        old_result = Path(test_round3.ROOT) / "out" / "rich" / "result.json"
        self.current.write_bytes(old_result.read_bytes())
        proc = self.check(FAKE_CHECK_CURRENT=str(self.current))
        self.assertEqual(proc.returncode, 0, proc)
        self.assertEqual(json.loads(proc.stdout)["status"], "passed")
        self.assertEqual(json.loads(self.current.read_bytes())["verified_steps"], 1)
        self.assertEqual((self.out / "result.json.previous.50").read_bytes(), old_result.read_bytes())
        saved = self.current.read_bytes()
        proc = self.check(FAKE_CREATE_FAIL="1")
        backup = self.out / "result.json.previous.51"
        self.assert_no_result(proc, "create refused", backup)
        self.assertEqual(backup.read_bytes(), saved)
        self.assertEqual(self.previous.read_bytes(), "利用者のファイル".encode())
        self.assertTrue(numbered.is_symlink())
        self.assertTrue(all((self.out / f"result.json.previous.{i}").is_dir() for i in range(2, 50)))
        proc = self.check()
        self.assertEqual(proc.returncode, 0, proc)
        self.assertEqual(json.loads(proc.stdout)["status"], "passed")
        self.assertFalse((self.out / "result.json.previous.52").exists())

    def test_move_failure_stops_before_create(self):
        self.current.mkdir(parents=True)
        marker = self.current / "owned"
        marker.write_text("keep", encoding="utf-8")
        proc = self.check()
        self.assertNotEqual(proc.returncode, 0, proc)
        self.assertEqual(proc.stdout, "")
        self.assertEqual(len(proc.stderr.splitlines()), 1, proc.stderr)
        self.assertIn("could not archive", proc.stderr)
        self.assertFalse(self.create.exists())
        self.assertFalse(self.previous.exists())
        self.assertEqual(marker.read_text(encoding="utf-8"), "keep")

    def test_recheck_continues_when_another_check_already_archived_the_result(self):
        self.out.mkdir()
        saved = b'{"status":"failed"}'
        self.current.write_bytes(saved)
        self.current.chmod(0o600)
        proc = self.check(wrapper=CONCURRENT_RECHECK)
        self.assertEqual(proc.returncode, 0, proc)
        self.assertEqual(json.loads(self.current.read_bytes())["status"], "passed")
        if os.name == "posix":
            self.assertEqual(self.current.stat().st_mode & 0o777, 0o600)
        backups = list(self.out.glob("result.json.previous*"))
        self.assertEqual([path.read_bytes() for path in backups], [saved])

    def test_partial_write_never_publishes_a_result(self):
        self.out.mkdir()
        self.current.write_bytes(b'{"status":"passed"}')
        proc = self.check(wrapper=BROKEN_WRITER)
        self.assertNotEqual(proc.returncode, 0, proc)
        self.assertEqual(proc.stdout, "")
        self.assertIn("disk full", proc.stderr)
        self.assertEqual(list(self.out.iterdir()), [self.previous])
        self.assertEqual(self.previous.read_bytes(), b'{"status":"passed"}')

    def test_result_created_during_run_is_not_overwritten(self):
        proc = self.check(FAKE_USER_RESULT=str(self.current))
        self.assertNotEqual(proc.returncode, 0, proc)
        self.assertEqual(proc.stdout, "")
        self.assertEqual(self.current.read_bytes(), b"user file")
        self.assertEqual(list(self.out.iterdir()), [self.current])

    def test_result_is_written_where_hard_links_are_unsupported(self):
        for previous in (False, True):
            proc = self.check(wrapper=NO_LINKS)
            self.assertEqual(proc.returncode, 0, proc)
            self.assertEqual(json.loads(self.current.read_bytes())["status"], "passed")
            self.assertEqual(self.previous.exists(), previous)
        saved = self.current.read_bytes()
        proc = self.check(wrapper=NO_LINKS, FAKE_USER_RESULT=str(self.current))
        self.assertNotEqual(proc.returncode, 0, proc)
        self.assertEqual(self.current.read_bytes(), b"user file")
        self.assertEqual((self.out / "result.json.previous.1").read_bytes(), saved)

    @unittest.skipUnless(os.name == "posix", "POSIX file modes")
    def test_recheck_keeps_result_permissions(self):
        self.out.mkdir()
        self.current.write_bytes(b'{"status":"passed"}')
        self.current.chmod(0o600)
        proc = self.check()
        self.assertEqual(proc.returncode, 0, proc)
        self.assertEqual(self.current.stat().st_mode & 0o777, 0o600)
        self.assertTrue(self.previous.exists())
        self.assertEqual(self.previous.stat().st_mode & 0o777, 0o600)

    @unittest.skipUnless(os.name == "posix", "symbolic links without extra privileges")
    def test_recheck_updates_a_result_at_a_symbolic_link_target(self):
        self.out.mkdir()
        target = self.root / "shared.json"
        saved = b'{"status":"failed"}'
        target.write_bytes(saved)
        self.current.symlink_to(Path("..") / target.name)
        proc = self.check()
        self.assertEqual(proc.returncode, 0, proc)
        self.assertEqual(json.loads(proc.stdout)["result"], str(self.current))
        self.assertEqual(json.loads(target.read_bytes())["status"], "passed")
        self.assertTrue(self.current.is_symlink())
        self.assertEqual(target.with_suffix(".json.previous").read_bytes(), saved)

    def test_invalid_url_keeps_its_verdict_and_archives_an_empty_file(self):
        self.out.mkdir()
        self.current.touch()
        proc = self.check(url="https://example.org/team/repo")
        self.assertEqual(proc.returncode, 2, proc)
        self.assertEqual(json.loads(proc.stdout)["status"], "invalid_url")
        self.assertEqual(json.loads(self.current.read_bytes())["status"], "invalid_url")
        self.assertTrue(self.previous.exists())
        self.assertEqual(self.previous.read_bytes(), b"")
        self.assertFalse(self.create.exists())
