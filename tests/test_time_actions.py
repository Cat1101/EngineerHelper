import unittest

from engineer_helper.time_actions import action_request, actions_for
from engineer_helper.turning_norms import apply_turning_tables, model_profile


class ActionTests(unittest.TestCase):
    def setUp(self):
        self.fields = {
            "machine_table": model_profile("1К625"),
            "conditions": "Черновой проход",
            "setups": [
                {
                    "transitions": [
                        {
                            "method": "turning",
                            "cut": "skin",
                            "after": 60,
                            "length": 45,
                            "passes": 3,
                            "count": 1,
                        },
                    ]
                }
            ],
        }
        apply_turning_tables(
            self.fields,
            {
                "single_tool_cut": True,
                "single_machine": True,
                "fixture": "chuck",
                "clamping": "key_no_alignment",
                "tool_count": 2,
            },
            {"round_mass": {"kg": 13}},
        )
        self.proposal = {
            key: {
                **spec,
                "seconds": 12,
                "reason": "Ручной приём",
                "verify": "Замерить",
                "alternative": "Автоматическая смена",
            }
            for key, spec in action_request(self.fields).items()
        }

    def test_partial_sources_and_different_scopes(self):
        self.assertNotIn("mount", self.proposal)
        self.assertNotIn("remove", self.proposal)
        actions_for(self.fields, self.proposal)
        self.assertAlmostEqual(
            self.fields["auxiliary"], 1.2 / 1.08 + 5 * 12 / 60
        )
        self.assertAlmostEqual(self.fields["setups"][0]["prepare"], 0.4)
        self.assertAlmostEqual(self.fields["setups"][0]["finish"], 0.2)
        self.assertFalse(action_request(self.fields))

    def test_aggregate_or_repeated_action_rejected(self):
        for key in ["auxiliary", "setup_total", "mount"]:
            actions_for(self.fields, {**self.proposal, key: 15})
            self.assertNotIn("auxiliary", self.fields)
            self.assertNotIn("prepare", self.fields["setups"][0])

    def test_invalid_action_does_not_invalidate_independent_setup(self):
        self.proposal["measure"]["scope"] = "batch"
        actions_for(self.fields, self.proposal)
        self.assertNotIn("auxiliary", self.fields)
        self.assertAlmostEqual(self.fields["setups"][0]["prepare"], 0.4)
