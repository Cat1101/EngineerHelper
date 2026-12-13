import unittest

from engineer_helper.machining_time import cutting
from engineer_helper.process_draft import stage_instructions
from engineer_helper.route_estimates import (
    batches,
    proposed_inputs,
    request_batch,
    route_requests,
)
from engineer_helper.thread_preparation import (
    checked_card,
    depth_groups,
    pilot_option,
    plan_tapping,
    verify_pair,
)
from engineer_helper.time_acceptance import transition_bindings
from engineer_helper.transition_resources import incompatibility


class TappingTests(unittest.TestCase):
    def setUp(self):
        material = "Сталь 45 ГОСТ 1050-88"
        self.stock = {"material": material, "drawing_refs": ["steel"]}
        self.evidence = {
            "steel": {"label": material, "status": "extracted"},
            "ref": {"label": "2 отв. М12-6Н", "status": "extracted"},
        }
        self.op = {
            "kind": "drilling",
            "number": "010",
            "sources": [],
            "action": "Сверление и нарезание резьбы",
            "setups": [{"name": "В тисках", "transitions": ["Резьба"]}],
            "work": [[{"drawing_ref": "ref", "surface_id": "A", "count": 2}]],
        }
        self.surfaces = [{"id": "A", "dimension_refs": ["ref"]}]

    def request(self):
        plan_tapping([self.op], self.evidence)
        _, requests = route_requests(
            [self.op], self.surfaces, self.evidence, self.stock
        )
        return requests[0]

    def pair(self, depth=25):
        request = self.request()
        request["travel_dimensions"] = {
            "depth": {"mm": depth},
            "end": {"mm": 20},
        }
        common = {
            "thread_table_id": request["steps"][0]["pilot_option"]["id"],
            "thread_process": "cut",
            "length_basis": "Глубина на разрезе",
            "mode_reference": "Оценка по материалу",
            "passes": 1,
        }
        proposal = {
            "tool_count": 2,
            "steps": {
                "1.1": {
                    **common,
                    "before": 0,
                    "length_refs": ["depth"],
                    "zero_reason": "Сплошной металл",
                },
                "1.2": {
                    **common,
                    "internal": True,
                    "hole_type": "blind",
                    "length_refs": ["end"],
                    "reverse_same_speed": True,
                    "reverse_basis": "Реверс без смены ступени",
                    "assumptions": {
                        "overrun": {
                            "value": 2,
                            "unit": "мм",
                            "reason": "Заборная часть",
                            "alternative": "Иной метчик",
                            "verify": "Карта инструмента",
                        }
                    },
                },
            },
        }
        fields = proposed_inputs(self.op, request, proposal, None, self.stock)
        return fields["setups"][0]["transitions"]

    def test_depth_conflict_reopens_both_steps_for_retry(self):
        pilot, tap = self.pair(depth=19)
        self.assertIn("превышает", tap["issues"][0])
        self.assertIn("Перепроверить", pilot["issues"][0])

    def test_pair_checked_and_bound_once(self):
        pilot, tap = self.pair()
        self.assertEqual(pilot["issues"], [])
        self.assertEqual(tap["issues"], [])
        self.assertEqual(tap["before"], 10.2)
        self.assertEqual(tap["feed"], 1.75)
        self.assertEqual(tap["count"], 2)
        self.assertTrue(checked_card(tap, self.evidence))
        self.assertEqual(verify_pair(pilot, tap), "")
        self.request()
        bindings = transition_bindings([self.op], "ref", {"threading"}, 2)
        self.assertEqual([item["key"] for item in bindings], ["010/1/2"])
        self.assertEqual(len(self.op["work"][0]), 2)
        self.assertIsNone(checked_card({**tap, "feed": 1}, self.evidence))
        self.assertTrue(verify_pair(pilot, {**tap, "overrun": "5"}))
        self.assertTrue(verify_pair(None, tap))
        self.assertTrue(verify_pair(pilot, {**tap, "count": 3}))

    def test_no_inferred_pilot_for_other_material_or_thread(self):
        for label in ("М12-6g", "M12х1,25-6H", "М12", "М12-5H"):
            self.assertIsNone(pilot_option(label, "steel"))
        self.stock["material"] = "ВЧ45 ГОСТ 7293-85"
        self.assertNotIn("pilot_option", self.request()["steps"][0])
        self.assertEqual(pilot_option("M5-7H", "steel")["upper_mm"], 0.22)

    def test_standalone_and_duplicate_operations(self):
        plan_tapping(
            [self.op, {**self.op, "kind": "threading"}], self.evidence
        )
        self.assertNotIn("tapping_pairs", self.op)
        self.op["action"] = "Сверление под резьбу"
        self.assertNotIn("phase", self.request()["steps"][0])
        self.op["action"] = "Сверление и нарезание резьбы"
        self.op["hold"] = "Уточнить"
        self.assertNotIn("phase", self.request()["steps"][0])

    def test_wrong_table_or_process(self):
        request = self.request()
        for change in (
            {"thread_table_id": "other"},
            {"thread_process": "form"},
            {"after": 10.5},
        ):
            step = {
                "thread_table_id": request["steps"][0]["pilot_option"]["id"],
                "thread_process": "cut",
                **change,
            }
            proposal = {"tool_count": 2, "steps": {"1.1": step}}
            fields = proposed_inputs(
                self.op, request, proposal, None, self.stock
            )
            pilot = fields["setups"][0]["transitions"][0]
            self.assertNotIn("pilot_card", pilot)
            self.assertTrue(pilot["issues"])
        with self.assertRaises(ValueError):
            proposed_inputs(
                self.op,
                request,
                {"steps": {}, "tool_count": 1},
                None,
                self.stock,
            )

    def test_common_depth_datum(self):
        line = {
            "axis": "horizontal",
            "box": [40, 80, 50, 90],
            "ends": [10, 80],
            "mm": 7,
        }
        dimensions = {
            "hole": line,
            "thread": {**line, "ends": [30, 80], "mm": 5},
            "other_side": {**line, "box": [40, 5, 50, 20]},
            "other_datum": {**line, "ends": [5, 60]},
        }
        groups = depth_groups(dimensions, [85, 40, 90, 50])
        self.assertEqual(len(groups), 1)
        self.assertEqual(groups[0]["lines"], [["thread", 5], ["hole", 7]])
        pilot, tap = self.pair()
        pilot["length_source"] = line
        tap["length_source"] = dimensions["other_datum"]
        self.assertIn("общей базы", verify_pair(pilot, tap))
        tap["length_source"] = dimensions["thread"]
        self.assertFalse(verify_pair(pilot, tap))

    def test_focused_request_does_not_change_other_operations(self):
        request = self.request()
        dimensions = {
            "hole": {"mm": 25},
            "end": {"mm": 20},
            "other": {"mm": 55},
        }
        request["travel_dimensions"] = dimensions
        request["depth_groups"] = [{"lines": [["hole", 25], ["end", 20]]}]
        other = {"kind": "milling", "steps": []}
        self.assertEqual(list(batches([other, request])), [[other], [request]])
        self.op["checks"] = []
        tasks = []

        def ask(task):
            tasks.append(task)
            return {}

        request_batch(
            ask,
            {"stage": "estimate", "stock": self.stock},
            [request],
            {"010": self.op},
            None,
            None,
        )
        self.assertEqual(tasks[0]["stage"], "estimate_tapping")
        self.assertIn("reverse_basis", stage_instructions(tasks[0]["stage"]))
        self.assertEqual(set(tasks[0]["travel_dimensions"]), {"hole", "end"})
        self.assertEqual(tasks[1]["stage"], "estimate")
        self.assertEqual(tasks[1]["travel_dimensions"], dimensions)
        self.assertIn("corrections", tasks[1])
        self.assertIn("other", request["travel_dimensions"])

    def test_return_and_cutting_tap(self):
        _, tap = self.pair()
        tap.update(speed=10, approach=1, rpm_steps=[200])
        missing = []
        _, minutes = cutting(tap, "threading", missing)
        self.assertEqual(missing, [])
        self.assertAlmostEqual(minutes, 2 * 23 * 2 / (200 * 1.75))
        tap["reverse_basis"] = ""
        self.assertIsNone(cutting(tap, "threading", missing)[1])
        self.assertTrue(missing)
        tool = {"quantity": 1, "name": "Метчик бесстружечный"}
        self.assertTrue(
            incompatibility(tool, tap["pilot_card"], "threading", tap)
        )
