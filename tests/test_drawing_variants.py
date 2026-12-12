import unittest

from engineer_helper.drawing_variants import (
    REFERENCE_SIZE,
    SHAFT_REVISION,
    drawing_variants,
    mask_image,
    project_box,
    select_variant,
)
from engineer_helper.process_draft import (
    require_nitrided_layer_review,
    validate_variant_plan,
)
from PIL import Image


class DrawingVariantsTest(unittest.TestCase):
    def setUp(self):
        self.source = {"sha256": SHAFT_REVISION, "page": 1}
        self.primary, self.alternate = drawing_variants(self.source)

    def test_requires_an_explicit_choice_for_this_revision_and_page(self):
        self.assertEqual(
            select_variant(self.source, self.alternate.id), self.alternate
        )
        for wrong in (None, "other", ""):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                select_variant(self.source, wrong)
        self.assertIsNone(select_variant({**self.source, "page": 2}, None))
        with self.assertRaises(ValueError):
            select_variant(
                {**self.source, "sha256": "unrelated"}, self.alternate.id
            )

    def test_visual_masks_keep_only_selected_length_and_shared_end_view(self):
        with Image.new("RGB", REFERENCE_SIZE, (0, 0, 0)) as image:
            for scope, keep, exclude in (
                (self.primary, (823, 1070), (1038, 1627)),
                (self.alternate, (1038, 1627), (823, 1070)),
            ):
                with (
                    self.subTest(scope=scope.id),
                    mask_image(image, scope.masks) as masked,
                ):
                    self.assertEqual(masked.getpixel(keep), (0, 0, 0))
                    self.assertEqual(masked.getpixel(exclude), (255, 255, 255))
                    self.assertEqual(masked.getpixel((2050, 890)), (0, 0, 0))
        self.assertEqual(
            project_box((0, 0, 1200, 849), (4800, 3396)), (0, 0, 2400, 1698)
        )

    def test_excludes_foreign_dimensions_from_output_and_resource_query(self):
        operations = [
            {
                "number": "005",
                "action": "Обточить до общей длины 199.6 мм.",
                "checks": ["Подтвердить припуск", "Размер 137,5"],
                "searches": [("search_equipment", "токарн", None)],
            },
            {
                "number": "010",
                "action": "Контроль длины 179,6 мм.",
                "checks": [],
                "searches": [("search_warehouse", "измеритель 199,6", None)],
            },
        ]
        checks = ["Сверить 199,6 мм", "Проверить допуск"]
        validate_variant_plan(operations, checks, self.primary)
        self.assertTrue(operations[0]["hold"])
        self.assertNotIn("199", operations[0]["action"])
        self.assertEqual(operations[0]["checks"], ["Подтвердить припуск"])
        self.assertIn("179,6", operations[1]["action"])
        self.assertFalse(
            any(operation["searches"] for operation in operations)
        )
        self.assertIn("Проверить допуск", checks)

    def test_holds_unbound_fits_and_repeated_thread_totals(self):
        queries = [
            ("search_equipment", "сверлильн", None),
            ("search_warehouse", "метчик", {"diameter_mm": 5}),
        ]
        operations = [
            {
                "number": "005",
                "action": "Посадка ⌀56k6.",
                "checks": [],
                "searches": [],
            },
            {
                "number": "010",
                "action": "Всего 14 отверстий M5.",
                "checks": [],
                "searches": queries,
            },
            {
                "number": "015",
                "action": "Контроль ⌀35k6.",
                "checks": [],
                "searches": [],
            },
        ]
        evidence = {
            "one": {"label": "7 отв. M5-6Н", "status": "extracted"},
            "two": {"label": "7 отв. M5-6Н", "status": "extracted"},
            "three": {"label": "⌀35k6", "status": "extracted"},
        }
        validate_variant_plan(operations, [], self.alternate, evidence)
        self.assertIn("hold", operations[0])
        self.assertIn("hold", operations[1])
        self.assertEqual(operations[1]["searches"], queries)
        self.assertNotIn("hold", operations[2])

    def test_removes_conditional_mark_for_another_execution(self):
        operation = {
            "number": "005",
            "action": "Маркировать отверстия. Клеймить для исполнения вала ABC-02.",
            "checks": [],
            "searches": [],
        }
        validate_variant_plan([operation], [], self.primary)
        self.assertEqual(operation["action"], "Маркировать отверстия.")
        self.assertTrue(operation["hold"])

    def test_preliminary_heat_treatment_does_not_activate_the_nitriding_hold(
        self,
    ):
        operations = [
            {
                "kind": "heat_treatment",
                "action": "Обработать до азотирования.",
                "searches": [],
            },
            {"kind": "turning", "action": "Точить шею."},
            {
                "kind": "heat_treatment",
                "action": "Азотирование: обработать фланец.",
                "searches": [],
            },
            {"kind": "grinding", "action": "Уточнить шлифование."},
        ]
        self.assertFalse(
            require_nitrided_layer_review(operations, "Азотировать h>0,35")
        )
        self.assertNotIn("hold", operations[1])
        self.assertIn("hold", operations[3])
