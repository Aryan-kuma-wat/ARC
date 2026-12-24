"""The W12 reliability count must not make bad runs look good."""

import unittest

from tests_live.measure_workflows import summarize


def rows(count=20, **changed):
    made = [{"workflow": f"test_wf{number}_x", "good": True, "steps": ["done"], "wrong_targets": [], "problems": [],
             "seconds": 1.0} for number in range(1, 11) for _ in range(count)]
    made[0].update(changed)
    return made


class TestSummarize(unittest.TestCase):
    def test_all_good_meets_the_gate(self):
        self.assertTrue(summarize(rows(), 20)[1])

    def test_one_failure_in_twenty_is_the_limit(self):
        made = rows(good=False, problems=["Traceback\nAssertionError: no window"])
        text, met = summarize(made, 20)
        self.assertTrue(met)
        self.assertIn("1x test_wf1_x: `AssertionError: no window`", text)
        made[1]["good"] = False
        self.assertFalse(summarize(made, 20)[1])

    def test_a_single_wrong_target_fails_the_gate(self):
        self.assertFalse(summarize(rows(wrong_targets=["file changed: x"]), 20)[1])

    def test_missing_runs_or_workflows_fail_the_gate(self):
        self.assertFalse(summarize(rows()[1:], 20)[1])
        self.assertFalse(summarize(rows()[20:], 20)[1])
        self.assertFalse(summarize([], 20)[1])


if __name__ == "__main__":
    unittest.main()
