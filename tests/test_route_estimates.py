import unittest

from engineer_helper.axial_lengths import (
    axial_length,
    axial_spans,
    length_candidates,
)
from engineer_helper.route_estimates import (
    check_diameter_chain,
    estimate_route,
    mark_stock_entries,
    merge_travel_retry,
    previous_sizes,
    read_step,
    route_requests,
    travel_feedback,
    turning_feedback,
)
from engineer_helper.thread_labels import (
    external_thread_callout,
    thread_callout,
)
from engineer_helper.transition_resources import incompatibility


def proposal(request):
    return {
        "auxiliary": 1,
        "service": 0.2,
        "rest": 0.1,
        "piece_reference": "Карта",
        "setups": [{"prepare": 3, "finish": 2, "setup_reference": "Карта"}],
        "steps": {
            item["id"]: {
                "count": 1,
                "length": 30,
                "approach": 2,
                "overrun": 1,
                "mode_reference": "Карта",
                "before": 0,
                "after": 10,
                "diameter": 10,
                "feed": 0.1,
                "speed": 45,
                "passes": 1,
            }
            for item in request["steps"]
        },
    }


class EstimateTests(unittest.TestCase):
    def test_adjacent_zone_does_not_inherit_the_previous_shoulder(self):
        left = {
            "surface_id": "left",
            "drawing_ref": "a",
            "labels": {"a": "⌀58"},
        }
        right = {
            "surface_id": "right",
            "drawing_ref": "b",
            "labels": {"b": "⌀45k6"},
        }
        thread = {
            "surface_id": "end",
            "drawing_ref": "c",
            "labels": {"c": "M48х1,5"},
        }
        rough = {"kind": "turning", "steps": [left, right, thread]}
        finish = {"kind": "turning", "steps": [right]}
        stock = {"form": "round", "diameter": 75}
        mark_stock_entries([rough, finish], stock)
        self.assertEqual(len(rough["stock_entries"]), 2)
        self.assertNotIn("stock_entries", finish)
        base = {"method": "turning", "cut": "continuous"}
        steps = [
            {**base, **left, "before": 75, "after": 59, "issues": []},
            {**base, **right, "before": 59, "after": 46, "issues": []},
        ]
        fields = {"setups": [{"transitions": steps}]}
        errors = check_diameter_chain(fields, rough["stock_entries"])
        self.assertEqual(len(errors), 1)
        self.assertIn("Разрыв 16 мм", errors[0])
        self.assertFalse(steps[0]["issues"])
        self.assertEqual(steps[1]["issues"], errors)
        common = {**base, "zones": [left, right], "before": 75, "issues": []}
        steps[1]["issues"].clear()
        fields["setups"][0]["transitions"] = [common, steps[1]]
        self.assertFalse(check_diameter_chain(fields, rough["stock_entries"]))

    def test_only_conflicting_diameter_is_retried_with_its_own_callout(self):
        operations = [
            {
                "number": number,
                "kind": "turning",
                "surface_ids": ["S01"],
                "sources": [],
                "setups": [{"name": "А", "transitions": ["Точить"]}],
                "work": [[{"surface_id": "S01", "drawing_ref": ref}]],
            }
            for number, ref in [("005", "a"), ("010", "a"), ("015", "b")]
        ]
        calls = []

        def ask(task):
            calls.append([row["number"] for row in task["operations"]])
            sizes = {"005": (115, 112), "010": (115, 109), "015": (115, 50)}
            if "corrections" in task:
                self.assertIn("Разрыв 3 мм", str(task["corrections"]))
                sizes["010"] = (112, 109)
            answers = {}
            for row in task["operations"]:
                answer = proposal(row)
                before, after = sizes[row["number"]]
                answer["steps"]["1.1"].update(before=before, after=after)
                answers[row["number"]] = answer
            return {"estimates": answers}

        estimate_route(
            ask,
            operations,
            [{"id": "S01", "dimension_refs": ["a", "b"]}],
            {"a": {"label": "⌀109"}, "b": {"label": "⌀50"}},
            "",
            {"form": "round", "diameter": 115},
            None,
            None,
        )
        self.assertEqual(calls, [["005", "010", "015"], ["010"]])
        self.assertEqual(
            operations[1]["proposal"]["steps"]["1.1"]["before"], 112
        )

    def test_bad_common_pass_invalidates_prior_diameters_in_following_prompts(
        self,
    ):
        step = {
            "zones": [{"surface_id": "left"}, {"surface_id": "right"}],
            "before": 120,
            "after": 110,
            "mode_reference": "Черновой проход",
        }

        def turning(number, row):
            fields = {"setups": [{"transitions": [row]}]}
            return {
                "number": number,
                "kind": "turning",
                "surface_ids": ["left", "right"],
                "calculation": {"fields": fields},
            }

        first = turning("005", step)
        self.assertEqual(len(previous_sizes([first])), 2)
        second = turning(
            "010", {**step, "after": 105, "issues": ["Ниже допуска"]}
        )
        self.assertEqual(previous_sizes([first, second]), [])
        self.assertEqual(previous_sizes([{**first, "hold": "Проверка"}]), [])

    def test_opposite_datums_need_overall_and_matching_arrowheads(self):
        dims = {
            "overall": {"mm": 100, "axis": "horizontal", "ends": [100, 1100]},
            "left": {"mm": 25, "axis": "horizontal", "ends": [100, 350]},
            "right": {"mm": 30, "axis": "horizontal", "ends": [800, 1100]},
        }
        raw = {
            "length_refs": ["left", "right", "overall"],
            "length_basis": "Между уступами",
        }
        length = axial_length(raw, dims)
        self.assertEqual(length["mm"], 45)
        self.assertEqual(length["ends"], [350, 800])
        self.assertTrue(length["formula"].startswith("overall"))
        dims["right"]["ends"][1] = 900
        self.assertIsNone(axial_length(raw, dims))
        dims["right"]["ends"] = [300, 1100]
        self.assertIsNone(axial_length(raw, dims))

    def test_reviewed_nominal_keeps_warning_and_excludes_unbound_roughness(
        self,
    ):
        evidence = {
            "a": {
                "box": [1, 2, 20, 12],
                "label": "30",
                "axial_candidate": {
                    "kind": "linear",
                    "direction": "horizontal",
                    "path": [[1, 15], [21, 15]],
                    "original": "30-0,2",
                    "review_required": True,
                },
            },
            "b": {"box": [10, 10, 12, 12], "label": "3,2"},
        }
        dims = length_candidates(evidence, {})
        self.assertNotIn("b", dims)
        raw = {"length_refs": ["a"], "length_basis": "От торца"}
        self.assertEqual(
            axial_length(raw, dims)["review_required"], ["30-0,2"]
        )

    def test_solid_drilling_keeps_justified_zero_even_with_invalid_passes(
        self,
    ):
        request = {
            "surface_id": "S01",
            "drawing_ref": "a",
            "labels": {"a": "⌀8"},
            "count": 1,
        }
        raw = {
            "before": "0,00",
            "after": 8,
            "diameter": 8,
            "overrun": 0,
            "passes": 1.5,
            "zero_reason": "Глухое отверстие в сплошной заготовке",
        }
        step = read_step({"kind": "drilling", "sources": []}, request, raw)
        self.assertIsNone(step["passes"])
        self.assertEqual(step["before"], "0,00")
        self.assertEqual(step["overrun"], 0)
        self.assertEqual(step["zero_reason"], raw["zero_reason"])

    def test_external_pitch_does_not_authorize_taps_or_invent_preparation(
        self,
    ):
        for label in ["M48х1,5-6g", "М48×1.5–6h"]:
            self.assertIsNone(thread_callout(label))
            external = external_thread_callout(label)
            self.assertEqual(external["pitch_mm"], 1.5)
            request = {
                "labels": {"thread": label},
                "count": 1,
                "surface_id": "S01",
                "drawing_ref": "thread",
            }
            tap = {"quantity": 1, "name": "Метчик", "thread": external}
            self.assertIn(
                "Метчик", incompatibility(tap, external, "threading", {})
            )
            step = read_step(
                {"kind": "threading", "sources": []},
                request,
                {"diameter": 48, "before": 46.5, "internal": True},
            )
            self.assertEqual(step["feed"], 1.5)
            self.assertIsNone(step["before"])
            self.assertIn("Наружная", str(step["issues"]))
            self.assertIn("подготовки", str(step["issues"]))
        self.assertIsNone(external_thread_callout("M12-6H"))
        self.assertIsNone(external_thread_callout("M48×1,5-6g постороннее"))

    def test_travel_retry_preserves_accepted_geometry_and_machine(self):
        first = {"length_refs": ["a"]}
        steps = [{"length_source": {"refs": ["a"]}}, {"issues": ["Нет длины"]}]
        operation = {
            "proposal": {
                "machine_id": "M",
                "steps": {"1.1": first, "1.2": {}},
            },
            "calculation": {"fields": {"setups": [{"transitions": steps}]}},
        }
        request = {
            "travel_dimensions": {"a": {}, "b": {}},
            "steps": [{"id": "1.1"}, {"id": "1.2"}],
        }
        reply = {"steps": {"1.1": {}, "1.2": {"length_refs": ["b"]}}}
        merged = merge_travel_retry(operation, request, reply)
        self.assertEqual(merged["steps"]["1.1"], first)
        self.assertEqual(merged["steps"]["1.2"], reply["steps"]["1.2"])
        self.assertEqual(operation["proposal"]["steps"]["1.2"], {})
        with self.assertRaises(ValueError):
            merge_travel_retry(operation, request, dict(reply, machine_id="X"))

    def test_travel_feedback_requires_drawn_options_and_no_hold(self):
        request = {"kind": "drilling", "travel_dimensions": {"a": {"mm": 25}}}
        step = {
            "issues": [
                "Не задана осевая длина ступени с привязкой к размерной линии"
            ]
        }
        fields = {"setups": [{"transitions": [{}, step]}]}
        self.assertIn("1.2 ·", travel_feedback(request, fields)[0])
        self.assertFalse(
            travel_feedback(dict(request, hold="Проверить"), fields)
        )
        self.assertFalse(travel_feedback({}, fields))

    def test_turning_feedback_requires_zero_reason(self):
        request = {"kind": "turning", "axial_dimensions": {}}
        step = {"cut": "skin", "approach": 2, "overrun": 0}
        fields = {"setups": [{"transitions": [step]}]}
        self.assertIn(
            "zero_reason", str(turning_feedback(request, fields, {}))
        )
        step["zero_reason"] = "Остановка у заплечика"
        self.assertFalse(turning_feedback(request, fields, {}))

    def test_casting_has_local_length_candidates_but_no_round_stock_entry(
        self,
    ):
        operation = {
            "number": "010",
            "kind": "turning",
            "sources": [],
            "work": [[{"surface_id": "surface", "drawing_ref": "radial"}]],
        }
        surfaces = [{"id": "surface", "dimension_refs": ["radial"]}]
        evidence = {
            "axial": {"label": "12", "box": [1, 2, 3, 4]},
            "radial": {
                "label": "⌀60",
                "profile_candidates": [{"run": [1, 2]}],
            },
        }
        stock = {"form": "casting", "diameter": 150}
        _, requests = route_requests([operation], surfaces, evidence, stock)
        request = requests[0]
        self.assertNotIn("stock_entries", request)
        self.assertEqual(request["axial_dimensions"]["axial"]["mm"], 12)
        self.assertEqual(
            request["steps"][0]["profile_candidates"],
            evidence["radial"]["profile_candidates"],
        )
        step = {"cut": "precision", "before": 62, "diameter": 60}
        fields = {"setups": [{"transitions": [step]}]}
        self.assertIn("62 мм", str(turning_feedback(request, fields, stock)))
        step["diameter"] = 62
        self.assertFalse(turning_feedback(request, fields, stock))

    def test_only_subtract_bound_distances_from_same_datum(self):
        values = {
            "a": {"mm": 30, "ends": [100, 400], "axis": "horizontal"},
            "b": {"mm": 10, "ends": [300, 400], "axis": "horizontal"},
            "c": {"mm": 22, "ends": [200, 420], "axis": "horizontal"},
            "d": {"mm": 17, "ends": [230, 400], "axis": "vertical"},
        }
        self.assertEqual(len(axial_spans(values)), 5)
        raw = {"length_refs": ["a", "b"], "length_basis": "От правого торца"}
        length = axial_length(raw, values)
        self.assertEqual(length["mm"], 20)
        self.assertEqual(length["ends"], [100, 300])
        for key in ("c", "d"):
            self.assertIsNone(
                axial_length({**raw, "length_refs": ["a", key]}, values)
            )

    def test_inconsistent_roughing_sizes_are_returned_for_correction(self):
        request = {
            "surface_id": "S01",
            "drawing_ref": "a",
            "labels": {"a": "⌀50k6(+0,018/+0,002)"},
            "count": 1,
            "turning_phase": "rough",
            "axial_dimensions": {"b": {"mm": 81}},
        }
        raw = {
            "before": 110,
            "after": 50,
            "cut": "skin",
            "length_refs": ["b"],
            "length_basis": "От торца до уступа",
            "approach": 2,
            "overrun": 1,
        }
        step = read_step({"kind": "turning", "sources": []}, request, raw)
        self.assertIn("меньше нижней границы", str(step["issues"]))
        second = {**step, "surface_id": "S02", "issues": []}
        fields = {"setups": [{"transitions": [step, second]}]}
        issues = turning_feedback(
            {"kind": "turning", **request}, fields, {"length": 150}
        )
        self.assertIn("162 мм", str(issues))
        self.assertIn("больше длины проката", str(second["issues"]))

    def test_turning_length_comes_from_one_or_two_dimension_lines(self):
        labels = {"a": "66,5", "b": "8,5", "c": "⌀65", "d": "45°", "e": "250"}
        evidence = {
            key: {"label": value, "box": [1, 2, 3, 4]}
            for key, value in labels.items()
        }
        dimensions = length_candidates(evidence, {"length": 185})
        self.assertEqual(set(dimensions), {"a", "b"})
        request = {
            "surface_id": "S01",
            "drawing_ref": "c",
            "labels": {"c": "⌀65"},
            "count": 1,
            "axial_dimensions": dimensions,
        }
        raw = {
            "length": 185,
            "length_basis": "От одного торца до уступов",
            "cut": "continuous",
        }
        for refs, expected in (
            (["a"], 66.5),
            (["b", "a"], 58),
            (["a", "a"], None),
            (["c"], None),
            (["unknown"], None),
            ([], None),
        ):
            step = read_step(
                {"kind": "turning", "sources": []},
                request,
                {**raw, "length_refs": refs},
            )
            self.assertEqual(step["length"], expected)
            if expected:
                self.assertEqual(step["length_source"]["refs"], refs)
            else:
                self.assertTrue(step["issues"])

    def test_ignore_model_times_and_chain_only_same_callout(self):
        operations = [
            {
                "number": number,
                "kind": "turning",
                "surface_ids": ["S01"],
                "sources": [],
                "setups": [{"name": "А", "transitions": ["Точить"]}],
                "work": [[{"surface_id": "S01", "drawing_ref": ref}]],
            }
            for number, ref in [("005", "a"), ("010", "a"), ("015", "b")]
        ]

        def ask(task):
            self.assertEqual(task["stage"], "estimate")
            answers = {}
            for row, size in zip(task["operations"], [54, 50, 48]):
                answer = proposal(row)
                answer.update(auxiliary=15, service=10, rest=5)
                answer["steps"]["1.1"].update(before=None, after=size)
                answers[row["number"]] = answer
            return {"estimates": answers}

        estimate_route(
            ask,
            operations,
            [{"id": "S01", "dimension_refs": ["a", "b"]}],
            {"a": {"label": "⌀50"}, "b": {"label": "⌀48"}},
            "",
            {"form": "round", "diameter": 56},
            None,
            None,
        )
        inputs = [op["calculation"]["fields"] for op in operations]
        for data in inputs:
            for field in ("auxiliary", "service", "rest", "supplement"):
                self.assertIsNone(data.get(field))
            setup = data["setups"][0]
            self.assertIsNone(setup.get("prepare"))
            self.assertIsNone(setup.get("finish"))
            for key in ("speed", "feed"):
                self.assertIsNone(setup["transitions"][0].get(key))
        sizes = [
            data["setups"][0]["transitions"][0].get("before")
            for data in inputs
        ]
        self.assertEqual(sizes, [56, 54, None])

    def test_unknown_pilot_diameter_cannot_drive_rpm(self):
        request = {
            "drawing_ref": "a",
            "labels": {"a": "М18×1,5"},
            "surface_id": "S01",
            "count": 1,
        }
        step = read_step(
            {"kind": "drilling", "sources": []},
            request,
            {"diameter": 16.5, "after": 16.5},
        )
        self.assertIsNone(step["diameter"])
        self.assertIsNone(step["after"])

    def test_only_failed_operations_repeat_and_final_step_survives(self):
        operations = [
            {
                "number": f"{number:03}",
                "surface_ids": ["S01"],
                "kind": "drilling",
                "sources": [],
                "checks": [],
                "setups": [{"name": "А", "transitions": ["Сверлить"] * 2}],
                "work": [
                    [
                        {
                            "surface_id": "S01",
                            "drawing_ref": key,
                            "count": count,
                        }
                        for key, count in [("a", 4), ("b", 6)]
                    ]
                ],
            }
            for number in range(5, 36, 5)
        ]
        calls = []

        def ask(task):
            group = task["operations"]
            calls.append([row["number"] for row in group])
            if len(calls) == 1:
                group = group[:-1]
            elif len(calls) == 2:
                raise RuntimeError("API")
            return {
                "estimates": {row["number"]: proposal(row) for row in group}
            }

        estimate_route(
            ask,
            operations,
            [{"id": "S01", "dimension_refs": ["a", "b"]}],
            {"a": {"label": "4 отв. ⌀10"}, "b": {"label": "6 отв. ⌀10"}},
            "",
            {},
            None,
            None,
        )
        self.assertEqual(calls[1], ["025"])
        self.assertNotIn("calculation", operations[4])
        self.assertIn("calculation", operations[0])
        last = operations[-1]["calculation"]
        self.assertEqual(last["status"], "incomplete")
        steps = last["fields"]["setups"][0]["transitions"]
        self.assertEqual([step["count"] for step in steps], [4, 6])
        self.assertEqual(steps[0]["resource"]["status"], "purchase")

    def test_pitch_conflict(self):
        item = {
            "name": "M18",
            "quantity": 1,
            "thread": {"diameter_mm": 18, "pitch_mm": 2.5},
        }
        callout = {"diameter_mm": 18, "pitch_mm": 1.5, "tolerance": "6H"}
        self.assertIn("шаг", incompatibility(item, callout, "threading", {}))
