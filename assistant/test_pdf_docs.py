"""Проверки разбора PDF методичек на разделы."""

import unittest

from pdf_docs import Section, _heading, split_sections


class HeadingTests(unittest.TestCase):
    def test_subsection(self):
        self.assertEqual(_heading("1.1 Диаграмма направленности"),
                         ("1.1", "Диаграмма направленности"))
        self.assertEqual(_heading("   2.3   Метод плоского экрана"),
                         ("2.3", "Метод плоского экрана"))

    def test_chapter(self):
        self.assertEqual(_heading("1   НЕКОТОРЫЕ ВОПРОСЫ ТЕОРИИ АНТЕНН"),
                         ("1", "НЕКОТОРЫЕ ВОПРОСЫ ТЕОРИИ АНТЕНН"))
        self.assertEqual(_heading("4     Контрольные вопросы"),
                         ("4", "Контрольные вопросы"))

    def test_formula_and_misc_ignored(self):
        self.assertIsNone(_heading("0 Нmnp 2"))
        self.assertIsNone(_heading("0.5 мм"))
        self.assertIsNone(_heading("1 RH"))
        self.assertIsNone(_heading("1. Собрать установку в соответствии с рис.6."))
        self.assertIsNone(_heading("Антенна – это радиотехническое устройство"))
        self.assertIsNone(_heading("1.1 Диаграмма направленности.... 5"))

    def test_depth_three_is_not_a_heading(self):
        self.assertIsNone(_heading("2.2.1 Рассчитать резонансные частоты для типов колебаний"))
        self.assertIsNone(_heading("2.3.1 Генератор Г4-9 включить и настроить"))

    def test_control_question_numbering(self):
        self.assertEqual(_heading("3.1 Какие типы колебаний могут возбуждаться"),
                         ("3.1", "Какие типы колебаний могут возбуждаться"))
        self.assertEqual(_heading("3.10Если возбуждающие петли расположить при z=h/2"),
                         ("3.10", "Если возбуждающие петли расположить при z=h/2"))

    def test_unnumbered_heading_ignored(self):
        self.assertIsNone(_heading("ПРИЛОЖЕНИЕ А"))
        self.assertIsNone(_heading("Список литературы"))


class SplitTests(unittest.TestCase):
    def test_splits_sections_and_skips_toc(self):
        pages = [
            "ИССЛЕДОВАНИЕ ЧЕГО-ТО\nРУКОВОДСТВО",
            "СОДЕРЖАНИЕ\n1.1 Первый..... 5\n1.2 Второй...... 6",
            "1   ГЛАВА ОДИН\n1.1 Первый раздел\nЭто текст первого раздела.\n1.2 Второй раздел\nНачало второго.",
            "Продолжение второго раздела.\n2   ГЛАВА ДВА\n2.1 Раздел третий\nТекст третьего.",
        ]
        sections = split_sections(pages)
        self.assertEqual([(s.number, s.title, s.page) for s in sections], [
            ("1.1", "Первый раздел", 3),
            ("1.2", "Второй раздел", 3),
            ("2.1", "Раздел третий", 4),
        ])
        self.assertIn("Это текст первого раздела.", sections[0].text)
        self.assertIn("Продолжение второго раздела.", sections[1].text)
        self.assertNotIn("ГЛАВА ОДИН", sections[0].text)

    def test_empty_chapter_is_dropped(self):
        pages = ["1   ГЛАВА\n1.1 Раздел\nТекст."]
        sections = split_sections(pages)
        self.assertEqual([(s.number, s.title) for s in sections], [("1.1", "Раздел")])


if __name__ == "__main__":
    unittest.main()
