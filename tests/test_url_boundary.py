"""Tests for the GitHub URL boundary (SPEC v1) of readme_check.py and mcp_server.py.

Standard library only, no network. Three kinds of tests, told apart by the name prefix:
  test_unit_  call readme_check.normalize_github_url directly
  test_e2e_   run readme_check.py as a subprocess with a fake daytona binary
  test_mcp_   call mcp_server.check_readme with a stub `mcp` package and a patched subprocess.run

Unit tests are generated from the tables below (one named test per sample, no subTest).
"""
import importlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
import warnings
from unittest import mock

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if REPO not in sys.path:
    sys.path.insert(0, REPO)

import readme_check  # importing must not run main (it has a __main__ guard)

SCRIPT = os.path.join(REPO, "readme_check.py")
BASELINES = "https://github.com/openai/baselines"
EXPECTED_FORM = "https://github.com/<owner>/<repo>"
EXPECTED_CLONE = (
    "git -c protocol.allow=never -c protocol.https.allow=always "
    "clone --depth 1 -- https://github.com/openai/baselines /home/daytona/repo"
)

# --------------------------------------------------------------------------
# Unit samples. (test name suffix, input, expected return)  /  (suffix, input)
# --------------------------------------------------------------------------
ACCEPTED = [
    ("plain", "https://github.com/openai/baselines", BASELINES),
    ("owner_case_kept", "https://github.com/Textualize/rich", "https://github.com/Textualize/rich"),
    ("dot_git_removed", "https://github.com/openai/baselines.git", BASELINES),
    ("trailing_slash_removed", "https://github.com/openai/baselines/", BASELINES),
    ("dot_git_and_trailing_slash_removed", "https://github.com/openai/baselines.git/", BASELINES),
    ("host_mixed_case_lowered", "https://GitHub.com/openai/baselines", BASELINES),
    ("host_upper_case_lowered", "https://GITHUB.COM/openai/baselines", BASELINES),
    ("surrounding_spaces_stripped", "  https://github.com/openai/baselines  ", BASELINES),
    ("surrounding_tabs_stripped", "\thttps://github.com/openai/baselines\t", BASELINES),
    ("surrounding_spaces_and_tabs_stripped", " \t https://github.com/openai/baselines \t ", BASELINES),
    ("repo_punctuation", "https://github.com/a-b/c.d_e-f", "https://github.com/a-b/c.d_e-f"),
    # real repos whose names start with a dot
    ("repo_leading_dot", "https://github.com/gpakosz/.tmux", "https://github.com/gpakosz/.tmux"),
    ("repo_dot_github", "https://github.com/github/.github", "https://github.com/github/.github"),
    ("repo_leading_dot_with_dot_git", "https://github.com/holman/.dotfiles.git", "https://github.com/holman/.dotfiles"),
    ("repo_case_kept", "https://github.com/openai/BaseLines", "https://github.com/openai/BaseLines"),
    ("one_char_owner_and_repo", "https://github.com/a/b", "https://github.com/a/b"),
    ("owner_with_digits", "https://github.com/user123/repo9", "https://github.com/user123/repo9"),
    ("owner_39_chars", "https://github.com/" + "a" * 39 + "/repo", "https://github.com/" + "a" * 39 + "/repo"),
    ("repo_100_chars", "https://github.com/example/" + "r" * 100, "https://github.com/example/" + "r" * 100),
    # ".git" is removed BEFORE the repo is checked, so 100 chars + ".git" is still fine.
    ("repo_100_chars_with_dot_git", "https://github.com/example/" + "r" * 100 + ".git",
     "https://github.com/example/" + "r" * 100),
    ("repo_ending_in_git_word", "https://github.com/example/legit", "https://github.com/example/legit"),
    ("repo_starting_with_digit_and_underscore", "https://github.com/example/1_x", "https://github.com/example/1_x"),
]

REJECTED = [
    # spec section 3 samples
    ("file_scheme", "file:///tmp/example-repo"),
    ("other_host_gitlab", "https://gitlab.com/example/repo"),
    ("scp_style", "git@github.com:example/repo.git"),
    ("ssh_scheme_with_userinfo", "ssh://git@github.com/example/repo"),
    ("git_scheme", "git://github.com/example/repo"),
    ("http_scheme", "http://github.com/example/repo"),
    ("host_suffix", "https://github.com.example.net/example/repo"),
    ("github_in_path_on_other_host", "https://example.net/github.com/example/repo"),
    ("userinfo_that_changes_the_host", "https://github.com@example.net/example/repo"),
    ("userinfo", "https://user@github.com/example/repo"),
    ("port", "https://github.com:443/example/repo"),
    ("www_host", "https://www.github.com/example/repo"),
    ("gist_host", "https://gist.github.com/example/repo"),
    ("missing_repo", "https://github.com/example"),
    ("extra_path", "https://github.com/example/repo/tree/main"),
    ("query", "https://github.com/example/repo?x=1"),
    ("fragment", "https://github.com/example/repo#readme"),
    ("dot_segments", "https://github.com/example/../repo"),
    ("percent_encoded_dot_dot", "https://github.com/example/%2e%2e"),
    ("owner_leading_dash", "https://github.com/-example/repo"),
    ("repo_leading_dash", "https://github.com/example/-repo"),
    ("repo_single_dot", "https://github.com/example/."),
    ("repo_double_dot", "https://github.com/example/.."),
    ("leading_dash_option", "--upload-pack=touch"),
    ("ext_transport", "ext::sh -c touch"),
    ("trailing_newline", "https://github.com/example/repo\n"),
    ("space_inside", "https://github.com/exa mple/repo"),
    ("empty", ""),
    # scheme and host
    ("scheme_upper_case", "HTTPS://github.com/example/repo"),
    ("scheme_missing_slashes", "https:/github.com/example/repo"),
    ("scheme_prefixed", "git+https://github.com/example/repo"),
    ("no_scheme", "github.com/example/repo"),
    ("host_trailing_dot", "https://github.com./example/repo"),
    ("empty_port", "https://github.com:/example/repo"),
    ("host_prefix_only", "https://github.community/example/repo"),
    ("userinfo_with_password", "https://user:pass@github.com/example/repo"),
    ("backslash_separators", "https://github.com\\example\\repo"),
    # path shape
    ("owner_missing", "https://github.com//repo"),
    ("double_slash_before_repo", "https://github.com/example//repo"),
    ("double_trailing_slash", "https://github.com/example/repo//"),
    ("dot_git_double_trailing_slash", "https://github.com/example/repo.git//"),
    ("slash_dot_git_as_segment", "https://github.com/example/repo/.git"),
    ("slash_dot_segment_after_repo", "https://github.com/example/repo/."),
    ("only_dot_git_as_repo", "https://github.com/example/.git"),
    ("owner_only_with_trailing_slash", "https://github.com/example/"),
    ("host_only", "https://github.com"),
    ("host_only_with_slash", "https://github.com/"),
    # owner rules
    ("owner_trailing_dash", "https://github.com/example-/repo"),
    ("owner_40_chars", "https://github.com/" + "a" * 40 + "/repo"),
    ("owner_underscore", "https://github.com/ex_ample/repo"),
    ("owner_dot", "https://github.com/ex.ample/repo"),
    ("owner_non_ascii_letter", "https://github.com/exämple/repo"),
    ("owner_non_ascii_digit", "https://github.com/ex٣mple/repo"),
    # repo rules
    ("repo_101_chars", "https://github.com/example/" + "r" * 101),
    ("repo_101_chars_with_dot_git", "https://github.com/example/" + "r" * 101 + ".git"),
    ("repo_non_ascii_letter", "https://github.com/example/répo"),
    ("repo_non_ascii_digit", "https://github.com/example/re٣po"),
    ("repo_plus_sign", "https://github.com/example/re+po"),
    ("repo_tilde", "https://github.com/example/re~po"),
    ("repo_colon", "https://github.com/example/re:po"),
    # percent and other URL syntax
    ("percent_encoded_letter", "https://github.com/exam%70le/repo"),
    ("percent_sign_alone", "https://github.com/example/re%po"),
    ("query_after_dot_git", "https://github.com/example/repo.git?x=1"),
    ("fragment_after_slash", "https://github.com/example/repo/#readme"),
    ("empty_query", "https://github.com/example/repo?"),
    ("empty_fragment", "https://github.com/example/repo#"),
    ("semicolon_params", "https://github.com/example/repo;x=1"),
    # control characters and whitespace
    ("newline_inside", "https://github.com/exa\nmple/repo"),
    ("newline_leading", "\nhttps://github.com/example/repo"),
    ("carriage_return_end", "https://github.com/example/repo\r"),
    ("crlf_end", "https://github.com/example/repo\r\n"),
    ("tab_inside", "https://github.com/exa\tmple/repo"),
    ("nul_inside", "https://github.com/exa\x00mple/repo"),
    ("nul_at_end", "https://github.com/example/repo\x00"),
    ("delete_inside", "https://github.com/exa\x7fmple/repo"),
    ("escape_inside", "https://github.com/exa\x1bmple/repo"),
    ("space_inside_repo", "https://github.com/example/re po"),
    ("space_after_dot_git", "https://github.com/example/repo.git extra"),
    ("non_breaking_space_at_end", "https://github.com/example/repo "),
    ("unicode_space_at_start", " https://github.com/example/repo"),
    ("newline_after_valid_url_with_trailing_text", "https://github.com/example/repo\nrm -rf /"),
    # not a URL at all, or empty after strip
    ("only_spaces", "   "),
    ("only_tab", "\t"),
    ("option_with_url", "--upload-pack=touch https://github.com/example/repo"),
    ("single_dash", "-"),
    ("ext_transport_with_url_shape", "ext::https://github.com/example/repo"),
    ("local_path", "/tmp/example-repo"),
    ("dot_path", "."),
]


class NormalizeGithubUrlTest(unittest.TestCase):
    """The generated test_unit_accept_* and test_unit_reject_* methods are added below."""

    def test_unit_reject_error_message_names_expected_form_for_other_host(self):
        with self.assertRaises(ValueError) as raised:
            readme_check.normalize_github_url("https://gitlab.com/example/repo")
        self.assertIn(EXPECTED_FORM, str(raised.exception))

    def test_unit_reject_error_message_names_expected_form_for_empty(self):
        with self.assertRaises(ValueError) as raised:
            readme_check.normalize_github_url("")
        self.assertIn(EXPECTED_FORM, str(raised.exception))

    def test_unit_reject_error_message_names_expected_form_for_control_character(self):
        with self.assertRaises(ValueError) as raised:
            readme_check.normalize_github_url("https://github.com/example/repo\n")
        self.assertIn(EXPECTED_FORM, str(raised.exception))

    def test_unit_accept_returns_a_str(self):
        self.assertIs(type(readme_check.normalize_github_url(BASELINES + ".git/")), str)

    def test_unit_normalized_value_is_accepted_again_unchanged(self):
        once = readme_check.normalize_github_url("https://GitHub.com/openai/baselines.git/")
        self.assertEqual(readme_check.normalize_github_url(once), once)


def _make_accept_test(source, expected):
    def test(self):
        self.assertEqual(readme_check.normalize_github_url(source), expected)
    return test


def _make_reject_test(source):
    def test(self):
        with self.assertRaises(ValueError):
            readme_check.normalize_github_url(source)
    return test


for _suffix, _source, _expected in ACCEPTED:
    setattr(NormalizeGithubUrlTest, "test_unit_accept_" + _suffix, _make_accept_test(_source, _expected))
for _suffix, _source in REJECTED:
    setattr(NormalizeGithubUrlTest, "test_unit_reject_" + _suffix, _make_reject_test(_source))


# --------------------------------------------------------------------------
# End to end: readme_check.py as a subprocess with a fake daytona binary
# --------------------------------------------------------------------------
# The fake binary logs its argv as one JSON line and exits 0. When it is asked to
# `cat` the README it prints $FAKE_README (empty by default), so a run goes through
# create -> clone -> environment probes -> README read -> delete, all with exit code 0.
STUB = """#!/usr/bin/env python3
import json, os, sys
with open(os.environ["FAKE_DAYTONA_LOG"], "a", encoding="utf-8") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1:2] == ["exec"] and "cat $(ls README.md" in sys.argv[-1]:
    sys.stdout.write(os.environ.get("FAKE_README", ""))
sys.exit(0)
"""

E2E_REJECTED_ONE = "https://github.com@example.net/example/repo"


class EndToEndBase(unittest.TestCase):
    def run_check(self, url, readme=None):
        tmp = tempfile.mkdtemp(prefix="rc-url-boundary-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        stub = os.path.join(tmp, "daytona")
        with open(stub, "w", encoding="utf-8") as f:
            f.write(STUB)
        os.chmod(stub, 0o755)
        log = os.path.join(tmp, "calls.jsonl")
        out_dir = os.path.join(tmp, "out")
        env = dict(os.environ)
        env["DAYTONA_BIN"] = stub
        env["FAKE_DAYTONA_LOG"] = log
        env["README_CHECK_STEP_TIMEOUT"] = "1"
        if readme is not None:
            env["FAKE_README"] = readme
        # "--" before the URL so that an option-like input reaches the program as the URL
        # (without it argparse itself would stop the run with exit code 2 and hide the problem).
        proc = subprocess.run(
            [sys.executable, "-B", SCRIPT, "--out", out_dir, "--", url],
            capture_output=True, text=True, env=env, timeout=60,
        )
        calls = []
        if os.path.exists(log):
            with open(log, encoding="utf-8") as f:
                calls = [json.loads(line) for line in f if line.strip()]
        return proc, calls, out_dir

    @staticmethod
    def read_result(out_dir):
        with open(os.path.join(out_dir, "result.json"), encoding="utf-8") as f:
            return json.load(f)

    def clone_command(self, calls):
        verbs = [call[0] for call in calls if call]
        self.assertIn("create", verbs, msg="accepted URL never reached create (rejected everything?)")
        exec_calls = [call for call in calls if call and call[0] == "exec"]
        self.assertTrue(exec_calls, msg="accepted URL reached create but not any exec call")
        return exec_calls[0][-1]


class UrlBoundaryEndToEndTest(EndToEndBase):
    # ---- (b) accepted URLs: positive control, hardened clone ----
    # Today these get as far as create and the first exec, and fail on the clone string.

    def test_e2e_accepted_dot_git_and_slash_reaches_create_then_hardened_clone(self):
        _, calls, _ = self.run_check("https://github.com/openai/baselines.git/")
        self.assertIn(EXPECTED_CLONE, self.clone_command(calls))

    def test_e2e_accepted_mixed_case_host_reaches_create_then_hardened_clone(self):
        _, calls, _ = self.run_check("https://GitHub.com/openai/baselines")
        self.assertIn(EXPECTED_CLONE, self.clone_command(calls))

    def test_e2e_accepted_surrounding_spaces_reach_create_then_hardened_clone(self):
        _, calls, _ = self.run_check("  https://github.com/openai/baselines  ")
        self.assertIn(EXPECTED_CLONE, self.clone_command(calls))

    def test_e2e_clone_command_restricts_protocols_to_none_by_default(self):
        _, calls, _ = self.run_check("https://github.com/openai/baselines.git/")
        self.assertIn("git -c protocol.allow=never ", self.clone_command(calls))

    def test_e2e_clone_command_allows_only_https(self):
        _, calls, _ = self.run_check("https://github.com/openai/baselines.git/")
        self.assertIn(" -c protocol.https.allow=always clone ", self.clone_command(calls))

    def test_e2e_clone_command_has_double_dash_before_url(self):
        _, calls, _ = self.run_check("https://github.com/openai/baselines.git/")
        self.assertIn("clone --depth 1 -- https://github.com/openai/baselines ", self.clone_command(calls))

    def test_e2e_clone_command_uses_rebuilt_url_not_raw_dot_git_slash(self):
        _, calls, _ = self.run_check("https://github.com/openai/baselines.git/")
        self.assertNotIn("baselines.git", self.clone_command(calls))

    def test_e2e_clone_command_uses_rebuilt_url_not_raw_host_case(self):
        _, calls, _ = self.run_check("https://GitHub.com/openai/baselines")
        self.assertNotIn("GitHub.com", self.clone_command(calls))

    def test_e2e_clone_command_uses_rebuilt_url_not_raw_padding(self):
        _, calls, _ = self.run_check("  https://github.com/openai/baselines  ")
        self.assertNotIn("'  https", self.clone_command(calls))
        self.assertNotIn("baselines  ", self.clone_command(calls))

    def test_e2e_accepted_result_json_url_is_normalized_for_dot_git_and_slash(self):
        _, calls, out_dir = self.run_check("https://github.com/openai/baselines.git/")
        self.clone_command(calls)  # must have reached create and exec first
        self.assertEqual(self.read_result(out_dir)["url"], BASELINES)

    def test_e2e_accepted_result_json_url_is_normalized_for_mixed_case_host(self):
        _, calls, out_dir = self.run_check("https://GitHub.com/openai/baselines")
        self.clone_command(calls)
        self.assertEqual(self.read_result(out_dir)["url"], BASELINES)

    def test_e2e_accepted_stdout_url_is_normalized(self):
        proc, calls, _ = self.run_check("https://github.com/openai/baselines.git/")
        self.clone_command(calls)
        self.assertEqual(json.loads(proc.stdout.splitlines()[-1])["url"], BASELINES)

    def test_e2e_accepted_sandbox_name_slug_comes_from_normalized_url(self):
        # raw input would give "baselines-git" as the slug
        _, calls, _ = self.run_check("https://github.com/openai/baselines.git/")
        create = [call for call in calls if call and call[0] == "create"]
        self.assertTrue(create, msg="accepted URL never reached create")
        name = create[0][create[0].index("--name") + 1]
        self.assertRegex(name, r"^rc-baselines-\d{6}-\d+$")

    def test_e2e_accepted_url_exits_zero_with_fake_daytona(self):
        proc, calls, _ = self.run_check("https://github.com/openai/baselines.git/")
        self.clone_command(calls)
        self.assertEqual(proc.returncode, 0, msg=proc.stderr)

    def test_e2e_self_clone_step_in_readme_still_switches_to_work_dir(self):
        # regression guard for "use the normalized URL for the self-clone check"
        readme = "# x\n\n```bash\ngit clone https://github.com/openai/baselines.git\n```\n"
        _, calls, out_dir = self.run_check("https://github.com/openai/baselines.git/", readme=readme)
        self.clone_command(calls)
        self.assertEqual(self.read_result(out_dir)["start_dir"], "/home/daytona/work")

    # ---- (a) rejected URLs: nothing starts, exit 2, invalid_url ----

    def test_e2e_rejected_url_makes_no_daytona_call_for_userinfo_host_trick(self):
        _, calls, _ = self.run_check("https://github.com@example.net/example/repo")
        self.assertEqual(calls, [])

    def test_e2e_rejected_url_makes_no_daytona_call_for_host_suffix(self):
        _, calls, _ = self.run_check("https://github.com.example.net/example/repo")
        self.assertEqual(calls, [])

    def test_e2e_rejected_url_makes_no_daytona_call_for_http_scheme(self):
        _, calls, _ = self.run_check("http://github.com/example/repo")
        self.assertEqual(calls, [])

    def test_e2e_rejected_url_makes_no_daytona_call_for_file_scheme(self):
        _, calls, _ = self.run_check("file:///tmp/example-repo")
        self.assertEqual(calls, [])

    def test_e2e_rejected_url_makes_no_daytona_call_for_scp_style(self):
        _, calls, _ = self.run_check("git@github.com:example/repo.git")
        self.assertEqual(calls, [])

    def test_e2e_rejected_url_makes_no_daytona_call_for_leading_dash_option(self):
        _, calls, _ = self.run_check("--upload-pack=touch")
        self.assertEqual(calls, [])

    def test_e2e_rejected_url_makes_no_daytona_call_for_ext_transport(self):
        _, calls, _ = self.run_check("ext::sh -c touch")
        self.assertEqual(calls, [])

    def test_e2e_rejected_url_makes_no_daytona_call_for_trailing_newline(self):
        _, calls, _ = self.run_check("https://github.com/example/repo\n")
        self.assertEqual(calls, [])

    def test_e2e_rejected_url_makes_no_daytona_call_for_empty_string(self):
        _, calls, _ = self.run_check("")
        self.assertEqual(calls, [])

    def test_e2e_rejected_url_exits_with_code_2_for_userinfo_host_trick(self):
        proc, _, _ = self.run_check("https://github.com@example.net/example/repo")
        self.assertEqual(proc.returncode, 2, msg=proc.stderr)

    def test_e2e_rejected_url_exits_with_code_2_for_host_suffix(self):
        proc, _, _ = self.run_check("https://github.com.example.net/example/repo")
        self.assertEqual(proc.returncode, 2, msg=proc.stderr)

    def test_e2e_rejected_url_exits_with_code_2_for_leading_dash_option(self):
        proc, _, _ = self.run_check("--upload-pack=touch")
        self.assertEqual(proc.returncode, 2, msg=proc.stderr)

    def test_e2e_rejected_url_exits_with_code_2_for_empty_string(self):
        proc, _, _ = self.run_check("")
        self.assertEqual(proc.returncode, 2, msg=proc.stderr)

    def test_e2e_rejected_url_writes_result_json_with_invalid_url_status_for_userinfo_host_trick(self):
        _, _, out_dir = self.run_check("https://github.com@example.net/example/repo")
        self.assertEqual(self.read_result(out_dir)["status"], "invalid_url")

    def test_e2e_rejected_url_writes_result_json_with_invalid_url_status_for_host_suffix(self):
        _, _, out_dir = self.run_check("https://github.com.example.net/example/repo")
        self.assertEqual(self.read_result(out_dir)["status"], "invalid_url")

    def test_e2e_rejected_url_writes_result_json_with_invalid_url_status_for_http_scheme(self):
        _, _, out_dir = self.run_check("http://github.com/example/repo")
        self.assertEqual(self.read_result(out_dir)["status"], "invalid_url")

    def test_e2e_rejected_url_writes_result_json_with_invalid_url_status_for_leading_dash_option(self):
        _, _, out_dir = self.run_check("--upload-pack=touch")
        self.assertEqual(self.read_result(out_dir)["status"], "invalid_url")

    def test_e2e_rejected_url_result_json_keeps_the_input_url(self):
        _, calls, out_dir = self.run_check(E2E_REJECTED_ONE)
        self.assertEqual(calls, [], msg="precondition: the rejected URL must not start daytona")
        self.assertEqual(self.read_result(out_dir)["url"], E2E_REJECTED_ONE)

    def test_e2e_rejected_url_result_json_error_is_not_empty(self):
        _, calls, out_dir = self.run_check(E2E_REJECTED_ONE)
        self.assertEqual(calls, [], msg="precondition: the rejected URL must not start daytona")
        error = self.read_result(out_dir).get("error")
        self.assertIsInstance(error, str)
        self.assertTrue(error.strip())

    def test_e2e_rejected_url_result_json_steps_is_empty_list(self):
        _, calls, out_dir = self.run_check(E2E_REJECTED_ONE)
        self.assertEqual(calls, [], msg="precondition: the rejected URL must not start daytona")
        self.assertEqual(self.read_result(out_dir)["steps"], [])

    def test_e2e_rejected_url_stdout_is_exactly_one_line(self):
        proc, calls, _ = self.run_check(E2E_REJECTED_ONE)
        self.assertEqual(calls, [], msg="precondition: the rejected URL must not start daytona")
        self.assertEqual(len(proc.stdout.splitlines()), 1, msg=repr(proc.stdout))

    def test_e2e_rejected_url_stdout_json_status_is_invalid_url(self):
        proc, _, _ = self.run_check(E2E_REJECTED_ONE)
        lines = proc.stdout.splitlines()
        self.assertTrue(lines, msg="nothing on stdout")
        self.assertEqual(json.loads(lines[0])["status"], "invalid_url")

    def test_e2e_rejected_url_stdout_json_keeps_the_input_url(self):
        proc, calls, _ = self.run_check(E2E_REJECTED_ONE)
        self.assertEqual(calls, [], msg="precondition: the rejected URL must not start daytona")
        lines = proc.stdout.splitlines()
        self.assertTrue(lines, msg="nothing on stdout")
        self.assertEqual(json.loads(lines[0])["url"], E2E_REJECTED_ONE)

    def test_e2e_rejected_url_stdout_json_error_is_not_empty(self):
        proc, calls, _ = self.run_check(E2E_REJECTED_ONE)
        self.assertEqual(calls, [], msg="precondition: the rejected URL must not start daytona")
        lines = proc.stdout.splitlines()
        self.assertTrue(lines, msg="nothing on stdout")
        self.assertTrue(str(json.loads(lines[0]).get("error", "")).strip())


# --------------------------------------------------------------------------
# MCP server: stub `mcp` package, patched subprocess.run and subprocess.Popen
# --------------------------------------------------------------------------
class _FastMCP:
    def __init__(self, *args, **kwargs):
        pass

    def tool(self, *args, **kwargs):
        def decorator(function):
            return function
        return decorator

    def run(self, *args, **kwargs):
        pass


def _load_mcp_server():
    """Import a fresh mcp_server with the stub `mcp` package, then remove the stub again."""
    names = ("mcp", "mcp.server", "mcp.server.fastmcp", "mcp_server")
    saved = {name: sys.modules.get(name) for name in names}
    mcp_stub = types.ModuleType("mcp")
    mcp_stub.__path__ = []
    server_stub = types.ModuleType("mcp.server")
    server_stub.__path__ = []
    fastmcp_stub = types.ModuleType("mcp.server.fastmcp")
    fastmcp_stub.FastMCP = _FastMCP
    mcp_stub.server = server_stub
    server_stub.fastmcp = fastmcp_stub
    sys.modules["mcp"] = mcp_stub
    sys.modules["mcp.server"] = server_stub
    sys.modules["mcp.server.fastmcp"] = fastmcp_stub
    sys.modules.pop("mcp_server", None)
    try:
        return importlib.import_module("mcp_server")
    finally:
        for name, old in saved.items():
            if old is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = old


class McpUrlBoundaryTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # mcp_server.py opens result.json without closing it; that warning is not what these tests are about
        warnings.filterwarnings("ignore", category=ResourceWarning)
        cls.server = _load_mcp_server()

    @staticmethod
    def write_result(command, result):
        out_dir = command[command.index("--out") + 1]
        os.makedirs(out_dir, exist_ok=True)
        with open(os.path.join(out_dir, "result.json"), "w", encoding="utf-8") as f:
            json.dump(result, f)

    def call_check_readme(self, url):
        """Return (returned string, recorded subprocess commands)."""
        calls = []

        def fake_run(command, *args, **kwargs):
            calls.append(list(command))
            # If the code under test does start a process, give it a result that
            # can never be mistaken for the "invalid_url" answer.
            self.write_result(command, {"url": "(fake run)", "status": "fake_run_was_used", "steps": []})
            return subprocess.CompletedProcess(command, 0, "", "")

        test = self

        class FakePopen:
            """Stands in for subprocess.Popen in the same way fake_run stands in for subprocess.run."""
            pid = 424242
            returncode = 0

            def __init__(self, command, *args, **kwargs):
                calls.append(list(command))
                test.write_result(command, {"url": "(fake run)", "status": "fake_run_was_used", "steps": []})

            def communicate(self, *args, **kwargs):
                return "", ""

            def wait(self, *args, **kwargs):
                return 0

            def poll(self):
                return 0

            def kill(self):
                pass

            def terminate(self):
                pass

            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

        env = dict(os.environ)
        env.pop("NOSANA_URL", None)
        # never reach a real Daytona CLI from these tests, whichever way the code starts the child
        env["DAYTONA_BIN"] = "/usr/bin/false"
        # keep the temp folders that mcp_server.py creates inside a folder that is removed afterwards
        tmp = tempfile.mkdtemp(prefix="rc-mcp-test-")
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        with mock.patch.object(self.server.subprocess, "run", side_effect=fake_run), \
                mock.patch.object(self.server.subprocess, "Popen", FakePopen), \
                mock.patch.object(self.server.os, "killpg", lambda *a: None), \
                mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(tempfile, "tempdir", tmp):
            returned = self.server.check_readme(url)
        return returned, calls

    def readme_check_calls(self, calls):
        return [c for c in calls if any(os.path.basename(part) == "readme_check.py" for part in c)]

    # ---- rejected: JSON answer, no process ----

    def test_mcp_rejected_userinfo_host_trick_returns_invalid_url_status(self):
        returned, _ = self.call_check_readme("https://github.com@example.net/example/repo")
        self.assertEqual(json.loads(returned)["status"], "invalid_url")

    def test_mcp_rejected_userinfo_host_trick_starts_no_subprocess(self):
        _, calls = self.call_check_readme("https://github.com@example.net/example/repo")
        self.assertEqual(calls, [])

    def test_mcp_rejected_host_suffix_returns_invalid_url_status(self):
        returned, _ = self.call_check_readme("https://github.com.example.net/example/repo")
        self.assertEqual(json.loads(returned)["status"], "invalid_url")

    def test_mcp_rejected_host_suffix_starts_no_subprocess(self):
        _, calls = self.call_check_readme("https://github.com.example.net/example/repo")
        self.assertEqual(calls, [])

    def test_mcp_rejected_http_scheme_returns_invalid_url_status(self):
        returned, _ = self.call_check_readme("http://github.com/example/repo")
        self.assertEqual(json.loads(returned)["status"], "invalid_url")

    def test_mcp_rejected_http_scheme_starts_no_subprocess(self):
        _, calls = self.call_check_readme("http://github.com/example/repo")
        self.assertEqual(calls, [])

    def test_mcp_rejected_leading_dash_option_returns_invalid_url_status(self):
        returned, _ = self.call_check_readme("--upload-pack=touch")
        self.assertEqual(json.loads(returned)["status"], "invalid_url")

    def test_mcp_rejected_leading_dash_option_starts_no_subprocess(self):
        _, calls = self.call_check_readme("--upload-pack=touch")
        self.assertEqual(calls, [])

    def test_mcp_rejected_file_scheme_starts_no_subprocess(self):
        _, calls = self.call_check_readme("file:///tmp/example-repo")
        self.assertEqual(calls, [])

    def test_mcp_rejected_empty_string_starts_no_subprocess(self):
        _, calls = self.call_check_readme("")
        self.assertEqual(calls, [])

    def test_mcp_rejected_trailing_newline_starts_no_subprocess(self):
        _, calls = self.call_check_readme("https://github.com/example/repo\n")
        self.assertEqual(calls, [])

    def test_mcp_rejected_answer_keeps_the_input_url(self):
        url = "https://github.com@example.net/example/repo"
        returned, _ = self.call_check_readme(url)
        self.assertEqual(json.loads(returned)["url"], url)

    def test_mcp_rejected_answer_has_non_empty_error(self):
        returned, _ = self.call_check_readme("https://github.com@example.net/example/repo")
        error = json.loads(returned).get("error")
        self.assertIsInstance(error, str)
        self.assertTrue(error.strip())

    def test_mcp_rejected_answer_is_a_json_string(self):
        returned, calls = self.call_check_readme("https://github.com@example.net/example/repo")
        self.assertEqual(calls, [], msg="precondition: the rejected URL must not start a subprocess")
        self.assertIsInstance(returned, str)
        self.assertIsInstance(json.loads(returned), dict)

    # ---- accepted: one process, normalized URL ----

    def test_mcp_accepted_dot_git_starts_exactly_one_subprocess(self):
        _, calls = self.call_check_readme("https://github.com/openai/baselines.git")
        self.assertEqual(len(calls), 1)

    def test_mcp_accepted_dot_git_runs_readme_check_script(self):
        _, calls = self.call_check_readme("https://github.com/openai/baselines.git")
        self.assertEqual(len(self.readme_check_calls(calls)), 1)

    def test_mcp_accepted_dot_git_passes_normalized_url_after_script_path(self):
        _, calls = self.call_check_readme("https://github.com/openai/baselines.git")
        matching = self.readme_check_calls(calls)
        self.assertEqual(len(matching), 1)
        command = matching[0]
        script_index = [i for i, part in enumerate(command) if os.path.basename(part) == "readme_check.py"][0]
        self.assertEqual(command[script_index + 1], BASELINES)

    def test_mcp_accepted_mixed_case_host_and_slash_passes_normalized_url(self):
        _, calls = self.call_check_readme("https://GitHub.com/openai/baselines/")
        matching = self.readme_check_calls(calls)
        self.assertEqual(len(matching), 1)
        command = matching[0]
        script_index = [i for i, part in enumerate(command) if os.path.basename(part) == "readme_check.py"][0]
        self.assertEqual(command[script_index + 1], BASELINES)

    def test_mcp_accepted_padded_url_passes_normalized_url(self):
        _, calls = self.call_check_readme("  https://github.com/openai/baselines  ")
        matching = self.readme_check_calls(calls)
        self.assertEqual(len(matching), 1)
        command = matching[0]
        script_index = [i for i, part in enumerate(command) if os.path.basename(part) == "readme_check.py"][0]
        self.assertEqual(command[script_index + 1], BASELINES)

    def test_mcp_accepted_url_still_gets_out_folder_argument(self):
        _, calls = self.call_check_readme("https://github.com/openai/baselines.git")
        self.assertEqual(len(calls), 1)
        self.assertIn("--out", calls[0])

    def test_mcp_accepted_dot_git_answer_comes_from_result_json(self):
        returned, calls = self.call_check_readme("https://github.com/openai/baselines.git")
        self.assertEqual(len(calls), 1)
        self.assertEqual(json.loads(returned)["status"], "fake_run_was_used")


if __name__ == "__main__":
    unittest.main()
