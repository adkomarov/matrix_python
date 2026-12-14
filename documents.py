"""Read the incoming file formats used by the Matrix plugin."""

from collections import defaultdict
from datetime import datetime
from pathlib import Path
import re
from xml.etree import ElementTree as ET
from zipfile import ZipFile

from .text import DEFAULT_MODULE, HOURS, OUTCOMES, assessment, compact, competency_codes, hours_dict, summarize_plan

PLX_HOURS = dict(zip(HOURS, (101, 102, 103, 107, 108)))
PLX_EXAMS = {1: "эк", 2: "зч", 3: "зчо", 4: "кп", 5: "кр", 6: "к"}
WORD = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def integer(row: ET.Element, key: str, default=0) -> int:
    return int(row.get(key) or default)


def plx_date(text: str) -> str:
    if not text:
        return ""
    for pattern in ("%Y-%m-%d", "%d.%m.%Y", "%Y%m%d"):
        try:
            return datetime.strptime(text.split("T", 1)[0].split(" ", 1)[0], pattern).strftime("%d.%m.%Y г.")
        except ValueError:
            continue
    return text


def plx_attributes(tables: dict, plan: ET.Element) -> dict:
    info = next(iter(tables["ООП"]), None)
    campus = next((row for row in tables["Филиалы"]
                   if row.get("Головное_учреждение", "").lower() in ("1", "true", "-1")), None)
    forms = {row.get("Код"): row.get("ФормаОбучения", "") for row in tables["ФормаОбучения"]}
    levels = {row.get("Код_записи"): row.get("ВидПлана", "") for row in tables["Уровень_образования"]}
    fields = {
        "Шифр направления подготовки": (info, "Шифр"),
        "Наименование направления подготовки": (info, "Название"),
        "Квалификация": (info, "Квалификация"),
        "Срок обучения": (info, "СрокЛет"),
        "Номер приказа": (info, "НомерДокумента"),
        "Версия стандарта": (info, "ТипГОСа"),
        "Номер стандарта": (plan, "НомерФГОС"),
        "Полное наименование вуза": (campus, "Полное_название"),
        "Сокращенное наименование вуза": (campus, "Краткое_Название"),
        "Учебный год": (plan, "УчебныйГод"),
        "Выпускающая кафедра": (plan, "КодПрофКафедры"),
        "Титул": (plan, "Титул"),
        "Год начала подготовки": (plan, "ГодНачалаПодготовки"),
        "Число сессий": (plan, "ЧислоСессий"),
        "Номер протокола совета": (plan, "НомПротокСовета"),
    }
    result = {name: compact(row.get(key, ""))
              for name, (row, key) in fields.items() if row is not None and row.get(key)}
    result.update({name: plx_date(row.get(key, "")) for name, (row, key) in {
        "Дата приказа": (info, "ДатаДокумента"),
        "Дата стандарта": (plan, "ДатаГОСа"),
        "Дата утверждения советом": (plan, "ДатаУтверСоветом"),
    }.items() if row is not None and row.get(key)})
    for name, value in {
        "Форма обучения": forms.get(plan.get("КодФормыОбучения")),
        "Уровень образования": levels.get(plan.get("КодУровняОбразования")),
    }.items():
        if value:
            result[name] = value
    return result


def plx_load_hours(root: ET.Element, rows: list) -> dict:
    sessions = integer(root, "СессийНаКурсе")
    periods = sessions or integer(root, "СеместровНаКурсе", 2)
    result = defaultdict(lambda: defaultdict(dict))
    for row in rows:
        semester = integer(row, "Семестр")
        period = integer(row, "Сессия") if sessions and not semester else (semester if not sessions else 0)
        if period > 0:
            absolute = period + (integer(row, "Курс", 1) - 1) * periods
            code = integer(row, "КодОбъекта")
            result[code][absolute][integer(row, "КодВидаРаботы")] = integer(row, "Количество")
    return result


def plx_unit(row: ET.Element, blocks: dict, hours: dict) -> str:
    kind = integer(row, "ТипОбъекта")
    if kind == 2:
        block = blocks.get(row.get("КодБлока"), "")
        for prefix, code in (("Б1.О", "ОД"), ("Б1.В", "ВД"), ("ФТД", "ФТД")):
            if block.startswith(prefix):
                return code
        return "ОД"
    if kind == 3:
        return {6: "УП", 7: "ПП", 8: "НИР", 72: "ПП"}.get(integer(row, "ВидПрактики"), "ОД")
    if kind == 4:
        first = next(iter(hours.values()), {})
        return next((code.upper() for key, code in PLX_EXAMS.items() if key in first), "К")
    return "ГИА"


def plx_module(row: ET.Element, rows: dict) -> tuple[str, str]:
    parent = integer(row, "КодРодителя")
    seen = set()
    while parent in rows and parent not in seen:
        seen.add(parent)
        item = rows[parent]
        if integer(item, "ТипОбъекта") == 1:
            return compact(item.get("Дисциплина", "")) or DEFAULT_MODULE, item.get("ДисциплинаКод", "")
        parent = integer(item, "КодРодителя")
    if parent in seen:
        raise ValueError(f"Цикл в родительских строках PLX около кода {parent}")
    return DEFAULT_MODULE, ""


def parse_plx(path: Path) -> dict:
    root = ET.parse(path).getroot()
    database = next((node for node in root.iter() if node.tag.rsplit("}", 1)[-1] == "dsMMISDB"), None)
    if database is None:
        raise ValueError(f"{path}: в XML отсутствует dsMMISDB")
    tables = defaultdict(list)
    for row in database:
        tables[row.tag.rsplit("}", 1)[-1]].append(row)
    plan = next((row for row in tables["Планы"] if row.get("Код") == "-1"), None)
    if plan is None:
        raise ValueError(f"{path}: отсутствует основной учебный план с кодом -1")

    rows = {integer(row, "Код"): row for row in tables["ПланыСтроки"] if row.get("КодПлана") == "-1"}
    raw_hours = plx_load_hours(root, tables["ПланыНовыеЧасы"])
    blocks = {row.get("Код"): row.get("Идентификатор", "") for row in tables["ПланыЦиклы"]}
    course_names = {}
    modules = {}
    groups = defaultdict(list)
    for key, row in rows.items():
        kind = integer(row, "ТипОбъекта")
        if kind not in (2, 3, 4, 6):
            continue
        name = compact(row.get("Дисциплина", ""))
        if not name or name in course_names.values():
            raise ValueError(f"{path}: пустое или повторяющееся название дисциплины {name!r}, строка {key}")
        course_names[key] = name
        module, module_code = plx_module(row, rows)
        unit = plx_unit(row, blocks, raw_hours.get(key, {}))
        if module == DEFAULT_MODULE:
            module = {"ГИА": "Государственная итоговая аттестация", "ФТД": "Факультативные дисциплины"}.get(unit, module)
        record = {"unit": unit}
        if row.get("ДисциплинаКод"):
            record["code"] = row.get("ДисциплинаКод")
        if integer(row, "КодКафедры"):
            record["kaf"] = [row.get("КодКафедры")]
        module_record = modules.setdefault(module, {"courses": {}})
        if module_code:
            module_record["att"] = {"code": module_code}
        module_record["courses"][name] = record
        parent = integer(row, "КодРодителя")
        group = ("choice", parent) if parent in rows and integer(rows[parent], "ТипОбъекта") == 5 else ("course", key)
        groups[group].append(key)

    curriculum = {}
    for members in groups.values():
        values = raw_hours.get(members[0], {})
        if not values:
            continue
        semesters = {}
        for period, values_by_kind in values.items():
            row = {key: str(values_by_kind.get(kind, 0)) for key, kind in PLX_HOURS.items()}
            forms = [code for kind, code in PLX_EXAMS.items() if values_by_kind.get(kind)]
            if forms:
                row["att"] = forms
            semesters[period] = row
        for key in members:
            curriculum[course_names[key]] = summarize_plan(semesters)
            if len(members) > 1:
                curriculum[course_names[key]]["elective"] = [course_names[item] for item in members]

    codes_by_id = {}
    competencies = {}
    for row in tables["ПланыКомпетенции"]:
        if row.get("КодПлана") != "-1":
            continue
        codes = competency_codes(row.get("ШифрКомпетенции", ""))
        codes_by_id[integer(row, "Код")] = codes
        for code in codes:
            competencies[code] = {"name": code, "descr": compact(row.get("Наименование", "")),
                                  "category": compact(row.get("Категория", ""))}

    matrix = defaultdict(list)
    for row in tables["ПланыКомпетенцииДисциплины"]:
        name = course_names.get(integer(row, "КодСтроки"))
        codes = codes_by_id.get(integer(row, "КодКомпетенции"))
        if name and codes:
            matrix[name].extend(codes)

    departments = []
    for row in tables["Кафедры"]:
        name = compact(row.get("Название", ""))
        if name and not name.startswith(("Резерв", "-")):
            departments.append({"key": name, "value": row.get("Номер", "")})
    staff = [{"key": row.get("Должность", ""), "value": row.get("ФИО", "")}
             for row in tables["ДолжностныеЛица"] if row.get("Должность")]
    references = {
        key: {"data": [{"data": records}], "name": label, "slug": key}
        for key, label, records in (("kaf", "Номера кафедр", departments), ("staff", "Должностные лица", staff))
        if records
    }
    return {
        "attributes": plx_attributes(tables, plan), "modules": modules, "curriculum": curriculum,
        "matrix": {name: competency_codes(codes) for name, codes in matrix.items()},
        "competencies": competencies, "references": references,
    }


def xlsx_cells(path: Path) -> list:
    try:
        from openpyxl import load_workbook
    except ImportError as exc:
        raise ValueError("Для Excel установите openpyxl из matrix_python/requirements.txt") from exc
    workbook = load_workbook(path, read_only=True, data_only=True)
    try:
        if workbook.active is None:
            raise ValueError(f"{path}: нет активного листа")
        return list(workbook.active.iter_rows(min_row=1, max_row=82, max_col=32, values_only=True))
    finally:
        workbook.close()


def excel_cells(path: Path) -> list:
    if path.suffix.lower() == ".xlsx":
        return xlsx_cells(path)
    if path.suffix.lower() != ".xls":
        raise ValueError(f"{path}: поддерживаются форматы XLS и XLSX")
    try:
        import xlrd
    except ImportError as exc:
        raise ValueError("Для XLS установите xlrd из matrix_python/requirements.txt") from exc
    try:
        workbook = xlrd.open_workbook(str(path))
    except xlrd.XLRDError as exc:
        raise ValueError(f"{path}: не удалось прочитать книгу XLS ({exc})") from exc
    try:
        sheets = workbook.sheets()
        if not sheets:
            raise ValueError(f"{path}: книга XLS не содержит листов")
        # xlrd calls the active-sheet bit in the XLS WINDOW2 record sheet_visible.
        sheet = next((sheet for sheet in sheets if sheet.sheet_visible), None)
        if sheet is None:
            sheet = next((sheet for sheet in sheets if sheet.sheet_selected), sheets[0])
        return [sheet.row_values(index, end_colx=min(sheet.ncols, 32))
                for index in range(min(sheet.nrows, 82))]
    finally:
        workbook.release_resources()


def parse_excel(path: Path) -> tuple[str, dict]:
    cells = excel_cells(path)

    def cell(row, column=3):
        if row > len(cells) or column > len(cells[row - 1]):
            return ""
        value = cells[row - 1][column - 1]
        if isinstance(value, float) and value.is_integer():
            return str(int(value))
        return "" if value is None else str(value).strip()

    name = compact(cell(4))
    if not name:
        raise ValueError(f"{path}: в шаблоне Matrix отсутствует название дисциплины в C4")
    result = {
        "content": {"target": cell(7), "parts": []}, "evaluations": {},
        "biblio": {}, "it": {}, "mto": {}, "authors": {},
    }
    for col in range(3, 31, 3):
        if cell(9, col):
            raw = cell(11, col)
            result["content"]["parts"].append({
                "name": cell(9, col), "cmp": cell(10, col), "hours_raw": raw,
                "hours": hours_dict(raw), "content": cell(12, col),
                "outcomes": {key: [cell(row, col) for row in (13 + offset, 16 + offset) if cell(row, col)]
                             for offset, key in enumerate(OUTCOMES)},
            })
        tasks = [assessment(cell(row, col), [cell(row, col + 1), cell(row, col + 2)])
                 for row in range(22, 29) if cell(row, col)]
        if tasks:
            position = (col - 3) // 3
            entry = {"sem": position, "data": tasks}
            if cell(21, col).isdecimal() and int(cell(21, col)) > 0:
                entry["semester"] = int(cell(21, col))
            result["evaluations"][position] = entry
    for block, key, start, end in (
        ("authors", "authors", 31, 35), ("biblio", "basic", 41, 45),
        ("biblio", "additional", 47, 56), ("it", "inet", 60, 64),
        ("it", "app", 66, 70), ("mto", "mto", 73, 77),
    ):
        result[block][key] = [cell(row) for row in range(start, end + 1) if cell(row)]
    if cell(5):
        result["cmp_hint"] = competency_codes(cell(5))
    return name, result


def inspect_docx(path: Path) -> dict:
    with ZipFile(path) as archive:
        members = archive.namelist()
        if "word/document.xml" not in members:
            raise ValueError(f"{path}: отсутствует основной документ DOCX")
        variables = set()
        for member in members:
            if not re.fullmatch(r"word/(document|header[0-9]+|footer[0-9]+)\.xml", member):
                continue
            root = ET.fromstring(archive.read(member))
            for paragraph in root.iter(WORD + "p"):
                text = "".join(node.text or "" for node in paragraph.iter(WORD + "t"))
                variables.update(re.findall(r"\$\{([^{}]+)\}", text))
        return {"path": str(path), "placeholders": sorted(variables)}
