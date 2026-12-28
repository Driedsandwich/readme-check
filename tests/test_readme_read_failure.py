"""An interrupted README transfer cannot produce an install verdict."""
import json

import render_report
import test_round3


class ReadmeReadFailure(test_round3.Base):
    def test_failed_read_with_stdout_cannot_pass(self):
        run = self.run_check(test_round3.readme(["pip install a"]), {"FAKE_README_RC": 1})
        self.assertEqual(run.result["status"], "no_steps", run.result)
        self.assertEqual(run.result["steps"], [])
        self.assertEqual(run.result["verified_steps"], 0)
        self.assertEqual(run.result["readme_exit_code"], 1)
        summary = json.loads(run.proc.stdout)
        self.assertEqual(summary["status"], "no_steps")
        self.assertEqual(summary["readme_exit_code"], 1)
        self.assertTrue(run.result["sandbox_deleted"])

    def test_commands_from_failed_read_are_never_executed(self):
        run = self.run_check(test_round3.readme(["pip install a"]), {
            "FAKE_README_RC": 1, "FAKE_STEP_RC": 1, "FAKE_STEP_TEXT": "ERROR: no such package",
        })
        self.assertFalse(any("pip install a" in call[-1] for call in run.calls if call))
        self.assertNotIn("first_failure", run.result)

    def test_report_distinguishes_failed_read_from_empty_readme(self):
        run = self.run_check("", {"FAKE_README_RC": 1})
        self.assertTrue("README COULD NOT BE READ" in render_report.build(run.result))

    def test_report_shows_both_read_failure_and_output_limit(self):
        fixture = test_round3.readme(["pip install a"]) + "more text" * 20
        run = self.run_check(fixture, {"FAKE_README_RC": 19, "README_CHECK_MAX_OUTPUT": 50})
        self.assertEqual(run.result["status"], "incomplete", run.result)
        self.assertEqual(run.result["steps"], [])
        page = render_report.build(run.result)
        self.assertIn("exceeded the output limit", page)
        self.assertIn("The README read failed (exit 19)", page)
