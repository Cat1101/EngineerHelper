import unittest
from types import SimpleNamespace

from engineer_helper.pdf_requirements import requirement_groups, visible_groups
from engineer_helper.process_audit import group_conflicts
from engineer_helper.process_draft import stage_instructions
from engineer_helper.surfaces import add_surface_evidence


def line(text, y, x=100, right=300, height=10, angle=0):
    return SimpleNamespace(
        text=text,
        box=(x, y, right, y + height),
        height=height,
        glyphs=[SimpleNamespace(angle=angle)],
    )


class RequirementTest(unittest.TestCase):
    def test_conflict_keeps_full_notes_and_separate_leaders(self):
        labels = [
            line("7 сфер ⌀23,5H6", 0, 0),
            line("2.Азотировать 8 сфер", 10),
            line("⌀23,5Н6. Хрупкость не хуже", 20),
            line("R10", 22, 400),
            line("II группы шкалы хрупкости.", 30),
            line("5.Проверить 8-ми сфер ⌀23,5H6.Пятно", 40),
            line("контакта 80%", 50),
            line("6.Контроль", 60),
        ]
        evidence = {}
        texts = add_surface_evidence(evidence, labels, (2, 3))
        self.assertIn(
            "5. Проверить 8-ми сфер ⌀23,5H6. Пятно контакта 80%", texts
        )
        self.assertIn("II группы", evidence["text2"]["label"])
        self.assertEqual(evidence["text6"]["box"], [200, 120, 600, 180])
        self.assertEqual(evidence["text4"]["label"], "R10")
        self.assertEqual(evidence["text8"]["label"], "6.Контроль")
        (issue,) = group_conflicts(evidence, [])
        self.assertEqual(issue["drawing_refs"], ["text1", "text2", "text6"])

    def test_subitems_and_superscript_are_scoped_to_their_note(self):
        labels = [
            line("9.Не допускаются поры:", 0),
            line("а) на поверхности", 10, 116),
            line("б) в канавке", 20, 116),
            line("в) на конусе", 30, 116),
            line("10.На остальных допускаются", 40),
            line("поры диаметром до", 50),
            line("2", 56, 299, 304, 6),
            line("2-х мм на 1 дм", 60),
            line("11.Проверить оси.", 70),
        ]
        groups = requirement_groups(labels, (1, 1))
        self.assertEqual(len(groups), 2)
        self.assertEqual(len(groups[0]["lines"]), 4)
        self.assertTrue(groups[1]["label"].endswith("на 1 дм²"))
        variant = SimpleNamespace(masks=[(100, 58, 110, 63)])
        self.assertEqual(
            visible_groups(groups, (2400, 1698), variant), groups[:1]
        )

    def test_no_guess_for_unrelated_or_incomplete_text(self):
        labels = [
            line("1.Покрытие", 10),
            line("другая колонка", 20, 400),
            line("вертикальная выноска", 20, angle=90),
            line("M12", 20),
            line("надпись штампа", 90),
            line("13.H14, h14, ±", 110),
        ]
        self.assertFalse(requirement_groups(labels, (1, 1)))

    def test_review_skill_is_limited_to_drawing_and_plan(self):
        title = "Сверка выносок и технических требований"
        self.assertIn(
            title, stage_instructions("observe").split("## Этап plan")[0]
        )
        self.assertIn(title, stage_instructions("plan"))
        self.assertNotIn(title, stage_instructions("estimate"))
