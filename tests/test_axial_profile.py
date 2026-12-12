import unittest

from engineer_helper.axial_profile import axial_profile
from engineer_helper.route_estimates import verify_profile


def dimension(label, start, end, diameter=False):
    return {
        "label": label,
        "box": [1, 2, 20, 10],
        "binding": {
            "kind": "diameter" if diameter else "linear",
            "direction": "vertical" if diameter else "horizontal",
            "path": [[1, start], [1, end]]
            if diameter
            else [[start, 1], [end, 1]],
        },
    }


class ProfileTests(unittest.TestCase):
    def test_require_coaxial_strokes_and_confirmed_dimension_boundaries(self):
        evidence = {
            "a": dimension("⌀60", 40, 160, True),
            "b": dimension("⌀40k6", 60, 140, True),
            "hole": dimension("⌀10", 90, 110, True),
            "left": dimension("50", 10, 110),
            "right": dimension("25", 110, 160),
        }
        lines = [
            (10, 40, 110, 41, 2),
            (10, 160, 110, 161, 2),
            (110, 60, 160, 61, 2),
            (110, 140, 160, 141, 2),
            (10, 90, 110, 91, 2),
            (10, 110, 110, 111, 2),
            (10, 100, 160, 101, 0.5),
        ]
        zones = axial_profile(evidence, lines)["zones"]
        self.assertEqual(set(zones), {"a", "b"})
        candidates = zones["b"]["candidates"]
        issues = []
        verify_profile(
            {"length_source": {"refs": ["left"]}}, candidates, issues
        )
        self.assertTrue(issues)
        step = {"length_source": {"refs": ["right"]}}
        verify_profile(step, candidates, [])
        self.assertEqual(step["length_source"]["contour"], [110, 160])
        self.assertFalse(axial_profile(evidence, lines[1:]))
        self.assertFalse(axial_profile(evidence, []))
