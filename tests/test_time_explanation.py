import unittest
from copy import deepcopy
from unittest.mock import Mock

from engineer_helper.process_draft import stage_instructions
from engineer_helper.route_totals import finalize
from engineer_helper.time_explanation import explain_results


class ExplanationTests(unittest.TestCase):
    def setUp(self):
        step = {"method": "timed", "count": 1}
        self.operation = {
            "number": "005",
            "kind": "inspection",
            "setups": [{"transitions": ["Контроль"]}],
            "calculation": {
                "fields": {"setups": [{"transitions": [step]}]},
                "setups": [{"transitions": [{}]}],
                "missing": ["Нет хронометража"],
            },
        }
        self.draft = finalize({"operations": [self.operation]})

    def test_comment_cannot_edit_the_result(self):
        ask = Mock(return_value={"005": "Нужен хронометраж.", "unit": 14})
        previous = deepcopy(self.draft)
        explain_results(ask, self.draft)
        self.assertEqual(self.operation["explanation"], "Нужен хронометраж.")
        task = ask.call_args.args[0]
        self.assertEqual(task["stage"], "explain")
        self.assertIsNone(task["operations"][0]["totals"]["unit"])
        self.assertEqual(finalize(self.draft), previous)

    def test_failures_and_numeric_suggestions_leave_draft_unchanged(self):
        previous = deepcopy(self.draft)
        for ask in (
            Mock(return_value={"005": "Принять 15 мин"}),
            Mock(return_value={"005": {"unit": 10}}),
            Mock(side_effect=RuntimeError("API")),
        ):
            explain_results(ask, self.draft)
            self.assertEqual(previous, self.draft)

    def test_only_the_qualitative_sentence_survives(self):
        ask = Mock(return_value={"005": "Нужен хронометраж. Принять 15 мин."})
        explain_results(ask, self.draft)
        self.assertEqual(self.operation["explanation"], "Нужен хронометраж.")

    def test_stages_do_not_leak_instructions(self):
        self.assertNotIn("assume_p3", stage_instructions("explain"))
        self.assertNotIn("## Этап explain", stage_instructions("estimate"))
        self.assertNotIn("## Этап estimate", stage_instructions("observe"))
