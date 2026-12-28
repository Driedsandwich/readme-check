"""The checker and the report agree on the boundaries of Markdown code blocks."""
import tempfile
import unittest

import render_report
import test_not_verified


class MarkdownFence(unittest.TestCase):
    def check_readme(self, fixture):
        with tempfile.TemporaryDirectory() as tmp:
            run = test_not_verified.Run(tmp, fixture, args_extra=None, stdin_text=None)
        self.assertIsNotNone(run.result, run.why())
        return run.result

    def test_long_non_shell_fence_does_not_execute_markdown_examples(self):
        fixture = (
            "````markdown\npip install bad\n````\n"
            "```bash\npip install ok\n```\n"
        )
        result = self.check_readme(fixture)
        self.assertEqual(result["status"], "passed", result)
        self.assertEqual([(step["line"], step["cmd"]) for step in result["steps"]], [(5, "pip install ok")])

    def test_shorter_fence_in_console_output_does_not_hide_failing_step(self):
        fixture = "~~~~console\n$ pip install ok\n~~~\n$ pip install bad\n~~~~~\t\n"
        result = self.check_readme(fixture)
        self.assertEqual(result["status"], "failed", result)
        self.assertEqual(result["first_failure"]["line"], 4)
        self.assertTrue('id="focus" data-line="4"' in render_report.build(result))

    def test_fence_with_trailing_text_is_console_output(self):
        fixture = "```console\n$ pip install ok\n``` package list\n$ pip install bad\n```\n"
        result = self.check_readme(fixture)
        self.assertEqual(result["status"], "failed", result)
        self.assertEqual(result["first_failure"]["line"], 4)

    def test_shell_fence_ends_at_the_next_list_item(self):
        fixture = (
            "1. Prepare\n   ```bash\n   pip install ok\n"
            "2. Documentation\n   ````markdown\n   pip install bad\n   ````\n"
        )
        result = self.check_readme(fixture)
        self.assertEqual(result["status"], "passed", result)
        self.assertEqual([(s["line"], s["cmd"]) for s in result["steps"]], [(3, "pip install ok")])
        self.assertIn('class="mk">2.</span>Documentation', render_report.build(result))

    def test_shell_language_with_an_attached_annotation_is_still_supported(self):
        result = self.check_readme("```bash{1}\npip install ok\n```\n")
        self.assertEqual([(step["line"], step["cmd"]) for step in result["steps"]], [(2, "pip install ok")])

    def test_saved_step_outside_new_fence_boundaries_keeps_its_badge(self):
        result = {
            "status": "passed",
            "readme": "```console\n``` details\n```\npip install ok\n```\n",
            "steps": [{"line": 4, "cmd": "pip install ok", "status": "pass", "exit_code": 0}],
        }
        self.assertIn('id="focus" data-line="4" title="line 4: passed"', render_report.build(result))

    def test_saved_step_newly_inside_a_comment_keeps_its_badge(self):
        result = {
            "status": "passed",
            "readme": "```console\n``` details\n```\n<!-- details\npip install ok\n```\n",
            "steps": [{"line": 5, "cmd": "pip install ok", "status": "pass", "exit_code": 0}],
        }
        self.assertIn('id="focus" data-line="5" title="line 5: passed"', render_report.build(result))
