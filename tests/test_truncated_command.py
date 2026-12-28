"""Only complete commands can be checked when the README exceeds the output limit."""
import test_round3


class TruncatedCommand(test_round3.Base):
    def test_command_cut_mid_argument_is_never_run(self):
        fixture = "# 日本語 📦\n\n```bash\npip install real-project\n```\n"
        cap = len(fixture[:fixture.index("-project")].encode("utf-8"))
        run = self.run_check(fixture, {
            "README_CHECK_MAX_OUTPUT": cap, "FAKE_STEP_RC": 1, "FAKE_STEP_TEXT": "ERROR: no such package",
        })
        self.assertEqual(run.result["status"], "incomplete", run.result)
        self.assertEqual(run.result["steps"], [])
        self.assertTrue(run.result["readme_truncated"])
        self.assertFalse(any("pip install real" in call[-1] for call in run.calls if call))

    def test_backslash_continuation_cut_after_newline_is_never_run(self):
        prefix = "```bash\npip install first\npip install second \\"
        fixture = prefix + "\n    --no-deps\n```\n"
        run = self.run_check(fixture, {"README_CHECK_MAX_OUTPUT": len(prefix) + 1})
        self.assertEqual(run.result["status"], "incomplete", run.result)
        self.assertEqual([s["cmd"] for s in run.result["steps"]], ["pip install first"])
        self.assertEqual(run.result["verified_steps"], 1)

    def test_complete_command_ending_at_byte_limit_is_still_checked(self):
        prefix = "```bash\npip install first\n"
        run = self.run_check(prefix + "```\n", {"README_CHECK_MAX_OUTPUT": len(prefix)})
        self.assertEqual(run.result["status"], "incomplete", run.result)
        self.assertEqual([s["cmd"] for s in run.result["steps"]], ["pip install first"])
        self.assertEqual(run.result["verified_steps"], 1)

    def test_backslash_in_a_shell_comment_does_not_hide_a_complete_step(self):
        prefix = '```bash\npip install "example[extra]" # path: C:\\example\\\n'
        run = self.run_check(prefix + "pip install second\n```\n", {"README_CHECK_MAX_OUTPUT": len(prefix) + 3})
        self.assertEqual(run.result["status"], "incomplete", run.result)
        self.assertEqual([s["cmd"] for s in run.result["steps"]], [prefix.splitlines()[-1]])
        self.assertEqual(run.result["verified_steps"], 1)

    def test_hash_inside_a_quoted_argument_does_not_complete_a_continuation(self):
        prefix = '```bash\npip install "example # part\\\n'
        run = self.run_check(prefix + 'two"\n```\n', {"README_CHECK_MAX_OUTPUT": len(prefix) + 1})
        self.assertEqual(run.result["status"], "incomplete", run.result)
        self.assertEqual(run.result["steps"], [])
