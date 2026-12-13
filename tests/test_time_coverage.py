import unittest
from copy import deepcopy

from engineer_helper.machining_time import calculate_operation
from engineer_helper.route_totals import summarize, update_time
from engineer_helper.time_coverage import route_coverage


def sample_route():
    steps = [
        {
            "surface_id": identity,
            "method": "turning",
            "before": 54,
            "after": 50,
            "diameter": 54,
            "speed": 120,
            "passes": 2,
            "length": 45,
            "feed": 0.25,
            "count": 1,
            "mode_reference": "Карта",
        }
        for identity in ("S01", "S02")
    ]
    fields = {
        "batch_size": 10,
        "batch_reference": "Заказ",
        "auxiliary": 1,
        "rest": 0.2,
        "service": 0.4,
        "piece_reference": "Карта",
        "setups": [
            {
                "prepare": 12,
                "finish": 3,
                "setup_reference": "Карта",
                "transitions": steps,
            }
        ],
    }
    return {
        "surfaces": [{"id": "S01"}, {"id": "S02"}],
        "operations": [
            {
                "kind": "turning",
                "number": "010",
                "surface_ids": ["S01", "S02"],
                "setups": [
                    {"transitions": ["Точить первую", "Точить вторую"]}
                ],
                "calculation": calculate_operation(fields),
            }
        ],
    }


class CoverageTests(unittest.TestCase):
    def test_components_remain_separate_from_piece_totals(self):
        draft = sample_route()
        draft["parameter_version"] = 2
        operation = draft["operations"][0]
        fields = operation["calculation"]["fields"]
        fields.update(scenario=True, rest=None)
        operation["calculation"] = calculate_operation(fields)
        modes = summarize(draft)["modes"]
        self.assertIsNone(modes["assistant"]["totals"]["piece"])
        key = "operation.auxiliary"
        self.assertEqual(modes["assistant"]["components"][key]["total"], 1)
        self.assertIsNone(modes["sources"]["components"][key]["total"])

    def test_downstream_gap_blocks_finishing_but_not_valid_roughing(self):
        draft = sample_route()
        draft["stock"] = {"form": "round", "diameter": 54}
        draft["evidence"] = {"a": {"label": "Ø48"}, "b": {"label": "Ø48"}}
        rough = draft["operations"][0]
        finish = deepcopy(rough)
        finish["number"] = "015"
        draft["operations"].append(finish)
        for index, ref in enumerate(("a", "b")):
            draft["surfaces"][index]["dimension_refs"] = [ref]
            for op, phase in [(rough, "rough"), (finish, "finish")]:
                fields = op["calculation"]["fields"]
                step = fields["setups"][0]["transitions"][index]
                step.update(drawing_ref=ref, turning_phase=phase)
                if phase == "finish":
                    step.update(before=49, after=48)
                op["calculation"] = calculate_operation(fields)
        result = summarize(draft)
        self.assertEqual(result["excluded"], ["015"])
        self.assertTrue(result["partial"])
        self.assertEqual(result["coverage"]["allowances"]["complete"], 0)
        draft["stock"]["diameter"] = 55
        self.assertEqual(summarize(draft)["excluded"], ["010", "015"])

    def test_unexplained_stock_loss_cannot_be_a_piece_time(self):
        draft = sample_route()
        draft["stock"] = {"form": "round", "diameter": 109}
        operation = draft["operations"][0]
        fields = operation["calculation"]["fields"]
        first, second = fields["setups"][0]["transitions"]
        first.update(before=70, after=65)
        second["before"] = 109
        operation["calculation"] = calculate_operation(fields)
        result = summarize(draft)
        row = result["rows"][0]
        self.assertIn("39 мм по диаметру", str(row["missing"]))
        self.assertIsNone(row["piece"])
        self.assertIsNone(row["unit"])
        self.assertIsNone(result["totals"]["batch"])
        self.assertEqual(result["coverage"]["allowances"]["complete"], 1)

    def test_spline_tip_diameter_is_not_a_root_diameter(self):
        draft = sample_route()
        operation = draft["operations"][0]
        operation["kind"] = "splines"
        draft["surfaces"][0]["dimension_refs"] = ["a"]
        draft["evidence"] = {"a": {"label": "50×h8×2×9g"}}
        fields = operation["calculation"]["fields"]
        step = fields["setups"][0]["transitions"][0]
        step.update(method="splines", drawing_ref="a")
        operation["calculation"] = calculate_operation(fields)
        summary = summarize(draft)
        self.assertIn("впадин", str(summary["coverage"]["modes"]["gaps"]))
        self.assertIn("S01", summary["coverage"]["allowances"]["gaps"])
        self.assertIsNone(summary["totals"]["piece"])
        step.update(before=50, after=47)
        operation["calculation"] = calculate_operation(fields)
        self.assertNotIn("S01", route_coverage(draft)["allowances"]["gaps"])

    def test_workpiece_limit_is_independent_of_cutting_diameter(self):
        draft = sample_route()
        op = draft["operations"][0]
        fields = op["calculation"]["fields"]
        fields["limits"] = {"swing_mm": 52}
        fields["setups"][0]["transitions"][0]["diameter"] = 50
        op["calculation"] = calculate_operation(fields)
        self.assertIn(
            "предел станка", str(route_coverage(draft)["times"]["gaps"])
        )

    def test_tolerance_breaks_whole_operation(self):
        draft = sample_route()
        draft["surfaces"][0]["dimension_refs"] = ["a"]
        draft["evidence"] = {"a": {"label": "⌀50k6(+0,018/+0,002)"}}
        result = summarize(draft)
        self.assertIn(
            "поля допуска", str(result["coverage"]["allowances"]["gaps"])
        )
        self.assertEqual(result["excluded"], ["010"])
        self.assertIsNone(result["totals"]["piece"])

    def test_missing_time_removes_previous_total(self):
        draft = sample_route()
        draft.update(approval={"author": "Технолог"}, audit_status="reviewed")
        previous = summarize(draft)
        self.assertIsNotNone(previous["totals"]["batch"])
        fields = draft["operations"][0]["calculation"]["fields"]
        fields["auxiliary"] = None
        revised = update_time(
            {"draft": draft, "number": "010", "fields": fields}
        )
        self.assertNotIn("approval", revised)
        self.assertTrue(revised["standard"]["partial"])
        self.assertIsNone(revised["standard"]["totals"]["batch"])

    def test_removed_transition_is_still_in_denominator(self):
        draft = sample_route()
        self.assertEqual(route_coverage(draft)["times"]["complete"], 1)
        operation = draft["operations"][0]
        fields = operation["calculation"]["fields"]
        fields["setups"][0]["transitions"].pop()
        operation["calculation"] = calculate_operation(fields)
        operation["setups"][0]["transitions"].pop()
        coverage = route_coverage(draft)
        self.assertEqual(coverage["times"]["complete"], 0)
        self.assertEqual(coverage["allowances"]["complete"], 1)
        self.assertEqual(coverage["modes"]["total"], 2)
        self.assertIn("S02", str(coverage["times"]["gaps"]["010"]))

    def test_unassigned_surfaces_require_explicit_exclusion(self):
        draft = sample_route()
        draft["surfaces"].append({"id": "S03"})
        self.assertIn("S03", route_coverage(draft)["allowances"]["gaps"])
        draft["surfaces"][-1]["exclusion"] = "Литая поверхность по чертежу"
        self.assertEqual(route_coverage(draft)["allowances"]["total"], 2)

    def test_count_or_callout_change_requires_review(self):
        draft = sample_route()
        operation = draft["operations"][0]
        operation["work"] = [
            [{"surface_id": "S01", "count": 4}, {"surface_id": "S02"}]
        ]
        result = route_coverage(draft)
        self.assertIn("повторения", result["modes"]["gaps"]["010/1/1"])
        self.assertEqual(result["times"]["complete"], 0)
        self.assertEqual(result["allowances"]["complete"], 1)
