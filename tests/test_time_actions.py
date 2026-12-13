import unittest
from copy import deepcopy

from engineer_helper.machining_time import calculate_operation
from engineer_helper.time_actions import (
    action_request,
    action_scenarios,
    actions_for,
    screen_actions,
)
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

    def test_separated_work_and_unsupported_grip_range_stay_out_of_totals(
        self,
    ):
        request = {
            "actions": action_request(self.fields),
            "contacts": [{"cuts": ["S01"]}],
        }
        self.proposal["measure"]["reason"] = (
            "Ручной контроль без остановки станка"
        )
        self.proposal["position"].update(
            reason="Включает фаски и торцевание", alternative=None
        )
        self.proposal["setup_plan"] = {
            "shared": True,
            "reason": "Кулачки рассчитаны на диапазон ⌀30–⌀200 мм",
        }
        checked, issues = screen_actions(request, self.proposal)
        self.assertNotIn("measure", checked)
        self.assertNotIn("position", checked)
        self.assertNotIn("setup_plan", checked)
        self.assertIn("change", checked)
        self.assertIn("position", self.proposal)
        self.assertIn("нет альтернативы", str(issues))
        self.assertIn("вне операции · фаски", str(issues))
        self.assertIn("безопасности", str(issues))
        self.assertIn("диапазон оснастки", str(issues))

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

    def test_compare_only_complete_and_justified_action_sets(self):
        self.fields.update(batch_size=10, batch_reference="Заказ")
        step = self.fields["setups"][0]["transitions"][0]
        step.update(
            before=66,
            speed=90,
            diameter=66,
            feed=0.1,
            approach=2,
            overrun=1,
            mode_reference="Учебный режим",
        )
        options = {
            "minimum": {
                "basis": "Первый протокол",
                "seconds": dict.fromkeys(self.proposal, 9),
            },
            "maximum": {
                "basis": "Второй протокол",
                "seconds": dict.fromkeys(self.proposal, 14),
            },
        }
        proposal = {**self.proposal, "alternatives": options}
        result = action_scenarios(self.fields, proposal)
        self.assertLess(result["minimum"]["value"], result["main"]["value"])
        self.assertLess(result["main"]["value"], result["maximum"]["value"])
        self.assertAlmostEqual(result["maximum"]["totals"]["Тпз"], 0.7)
        self.assertNotIn("actions", self.fields)
        options["minimum"]["seconds"].pop("finish")
        options["maximum"]["basis"] = ""
        self.assertEqual(action_scenarios(self.fields, proposal), {})

    def test_two_mounts_but_one_confirmed_batch_setup(self):
        fields = self.fields
        fields["time_basis"].pop("handling")
        fields["time_basis"]["conditions"].update(
            change_fixture=False, complexity="simple"
        )
        fields["setups"].append(deepcopy(fields["setups"][0]))
        actions = action_request(fields)
        self.assertEqual(actions["mount"]["count"], 2)
        self.assertEqual(actions["remove"]["count"], 2)
        self.assertEqual(actions["position"]["count"], 6)
        self.assertNotIn("prepare", actions)
        proposal = {
            key: {**self.proposal["measure"], **spec}
            for key, spec in actions.items()
        }
        actions_for(fields, proposal)
        self.assertNotIn("auxiliary", fields)
        proposal["setup_plan"] = {"shared": False, "reason": "Меняется патрон"}
        actions_for(fields, proposal)
        self.assertNotIn("setup_total", fields["setups"][0])
        proposal["setup_plan"] = {
            "shared": True,
            "reason": "Перезажим в том же патроне. " * 16,
        }
        actions_for(fields, proposal)
        result = calculate_operation(fields)
        self.assertTrue(result["setups"][1]["shared"])
        self.assertEqual(result["summary"][2]["value"], 9)
        self.assertAlmostEqual(fields["auxiliary"], 13 * 12 / 60)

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
