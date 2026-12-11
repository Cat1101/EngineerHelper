import unittest

from engineer_helper.recognition_benchmark import evaluate


class BenchmarkTest(unittest.TestCase):
    def test_benchmark_distinguishes_detection_reading_and_association(self):
        boxes = [
            [10, 10, 50, 25],
            [70, 10, 110, 25],
            [130, 10, 180, 25],
            [200, 10, 240, 25],
        ]
        truth = {
            "sample.png": [
                {"id": "missing", "box": boxes[0], "raw": "M5"},
                {"id": "read", "box": boxes[1], "raw": "9,2"},
                {
                    "id": "role",
                    "box": boxes[2],
                    "raw": "М6-6Н",
                    "kind": "hole_diameter",
                },
                {
                    "id": "scale",
                    "box": boxes[3],
                    "raw": "(2:1)",
                    "exclude": True,
                },
            ]
        }
        regions = {
            str(index): {"class": "dimension", "box": box}
            for index, box in enumerate(boxes[1:], 1)
        }
        regions["view"] = {"class": "view_view", "box": [0, 0, 260, 100]}
        card = {
            "dimensions": [
                {"region": "1", "raw": "92", "kind": "size"},
                {"region": "2", "raw": "M6-6H", "kind": "size"},
            ]
        }
        run = {"sample.png": {"regions": regions, "card": card}}
        result = evaluate(truth, run)["sample.png"]
        self.assertEqual(result["detection"], {"miss": 1, "found": 3})
        self.assertEqual(
            result["card"],
            {
                "detection_miss": 1,
                "reading_error": 1,
                "association_error": 1,
                "excluded": 1,
            },
        )
        baseline = evaluate(truth, {"sample.png": list(regions.values())})
        self.assertEqual(baseline["sample.png"]["card"], {"unmeasured": 4})
