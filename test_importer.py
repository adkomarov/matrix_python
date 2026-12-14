"""Regression cases for document parsing and program assembly."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from zipfile import ZipFile

from . import build_opop
from .documents import inspect_docx, parse_excel, parse_plx
from .text import competency_codes, parse_course_text


class ImporterTests(unittest.TestCase):
    def setUp(self):
        target = TemporaryDirectory()
        self.addCleanup(target.cleanup)
        self.directory = Path(target.name)

    def test_incomplete_plan_keeps_own_hours_and_text(self):
        template = "== content\n\nЦель\n\n= Раздел (ОПК-2) ({hours}, 0, 0, 0)\n\nПервый абзац.\n\nВторой абзац."
        for name, hours in (("Есть в плане", 3), ("Нет в плане", 2)):
            text = template.format(hours=hours)
            if name == "Есть в плане":
                text += "\n\n== evaluations\n\nЗадание (40) (ОПК-2) (https://example.test/task)"
            (self.directory / f"{name}.txt").write_bytes(text.encode("cp1251"))
        (self.directory / "plan.txt").write_text("Есть в плане (1, 6, 0, 0, 0, зч)", encoding="utf-8")
        tree = build_opop({
            "id": 1, "title": "ОПОП", "curriculum": "plan.txt",
            "matrix": {"Есть в плане": ["ОПК-2"]},
            "courses": ["Есть в плане.txt", "Нет в плане.txt"],
        }, base=self.directory)
        courses = tree["content"]["courses"]["clean"]
        first, second = (courses[name]["data"] for name in ("Есть в плане", "Нет в плане"))
        self.assertEqual(first["content"]["parts"][0]["hours"]["lec"], 6)
        self.assertEqual(second["content"]["parts"][0]["hours"]["lec"], 2)
        self.assertEqual(second["content"]["parts"][0]["content"], "Первый абзац.\n\nВторой абзац.")
        self.assertEqual(first["evaluations"][1]["data"][0]["att"]["url"], "https://example.test/task")
        self.assertIn("сохранены часы из описания", tree["warnings"][0])

    def test_competency_ranges_and_empty_outcome_positions(self):
        self.assertEqual(competency_codes("ук–2, ПК-3-5; ПК-3"), ["УК-2", "ПК-3", "ПК-4", "ПК-5"])
        data = parse_course_text("== content\n\nЦель\n\n= Раздел\n\nОписание.\n\n- знание\n-\n- владение")
        self.assertEqual(data["content"]["parts"][0]["outcomes"], {"z": ["знание"], "u": [], "v": ["владение"]})

    def test_plx_choice_gets_first_courses_load(self):
        path = self.directory / "plan.plx"
        path.write_text("""
        <Файл СеместровНаКурсе="2"><План><dsMMISDB>
          <Планы Код="-1" НомерФГОС="демо"/>
          <ПланыСтроки Код="1" КодПлана="-1" ТипОбъекта="5" Дисциплина="Выбор"/>
          <ПланыСтроки Код="2" КодПлана="-1" ТипОбъекта="2" КодРодителя="1" Дисциплина="А"/>
          <ПланыСтроки Код="3" КодПлана="-1" ТипОбъекта="2" КодРодителя="1" Дисциплина="Б"/>
          <ПланыКомпетенции КодПлана="-1" Код="9" ШифрКомпетенции="ОПК-2" Наименование="Работает с данными"/>
          <ПланыКомпетенцииДисциплины КодСтроки="2" КодКомпетенции="9"/>
          <ПланыНовыеЧасы КодОбъекта="2" Курс="2" Семестр="1" КодВидаРаботы="101" Количество="12"/>
        </dsMMISDB></План></Файл>""".strip(), encoding="utf-8")
        data = parse_plx(path)
        self.assertEqual(data["curriculum"]["А"], data["curriculum"]["Б"])
        self.assertEqual(data["curriculum"]["Б"]["semesters"][3]["lec"], "12")
        self.assertEqual(data["matrix"]["А"], ["ОПК-2"])
        self.assertEqual(data["attributes"]["Номер стандарта"], "демо")

    def test_active_excel_sheet_and_word_placeholders(self):
        from openpyxl import Workbook

        book = Workbook()
        sheet = book.create_sheet("Дисциплина")
        book.active = sheet
        for address, value in {
            "C4": "Базы данных", "C7": "Цель", "C9": "Модель", "C13": "Основы",
            "C21": 3, "C22": "Практическая работа", "D22": 40,
        }.items():
            sheet[address] = value
        spreadsheet = self.directory / "discipline.xlsx"
        book.save(spreadsheet)
        name, result = parse_excel(spreadsheet)
        self.assertEqual(name, "Базы данных")
        self.assertEqual(result["evaluations"][0]["semester"], 3)
        self.assertEqual(result["evaluations"][0]["data"][0]["att"]["rating"], 40)

        document = self.directory / "program.docx"
        with ZipFile(document, "w") as archive:
            archive.writestr("word/document.xml", '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                             '<w:p><w:r><w:t>${na</w:t></w:r><w:r><w:t>me}</w:t></w:r></w:p></w:document>')
        self.assertEqual(inspect_docx(document)["placeholders"], ["name"])

    def test_manifest_cycle_reports_paths(self):
        path = self.directory / "opop.json"
        path.write_text(json.dumps({"id": 1, "title": "ОПОП", "parents": ["opop.json"]}), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "Цикл наследования: .*opop.json"):
            build_opop(path)
