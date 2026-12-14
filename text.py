"""Matrix text formats, including legacy Windows-1251 inputs."""

import re
from collections import defaultdict
from pathlib import Path

HOURS = ("lec", "lab", "prac", "srs", "exam")
OUTCOMES = ("z", "u", "v")
DEFAULT_MODULE = "__default__"
COMPETENCY_ORDER = ("УК", "ОК", "ОПК", "ПК", "ПСК", "СК")
TRANSLATION = str.maketrans("ETYO PADHKXCBNM–—".replace(" ", ""), "ЕТУОРАДНКХСВНМ--")
NUMBER = re.compile(r"[+-]?[0-9]+(?:[.,][0-9]+)?\Z")
COMPETENCY = re.compile(r"([А-ЯЁ]+)-([0-9]+)(?:-([0-9]+))?\Z")
HEADING = re.compile(r"(?m)^[ \t]*(={1,2})[ \t]*(.*)$")


def read_text(path: Path) -> str:
    raw = path.read_bytes()
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1251")


def compact(text: str) -> str:
    return " ".join(text.split())


def clean_text(text: str) -> str:
    return "\n".join(line.rstrip() for line in text.splitlines()
                     if not line.lstrip().startswith("#")).strip()


def competency_codes(value: str | list[str]) -> list[str]:
    text = " ".join(value) if isinstance(value, list) else value
    codes = set()
    for token in re.split(r"[,;\s]+", text.upper().translate(TRANSLATION)):
        match = COMPETENCY.fullmatch(token)
        if match:
            prefix, first, last = match.groups()
            low, high = int(first), int(last or first)
            if high - low > 10_000:
                raise ValueError(f"Слишком большой диапазон компетенций {token}")
            codes.update((prefix, number) for number in range(low, high + 1))
    order = {prefix: i for i, prefix in enumerate(COMPETENCY_ORDER)}
    return [f"{prefix}-{number}" for prefix, number in
            sorted(codes, key=lambda pair: (order.get(pair[0], len(order)), *pair))]


def compact_codes(value: list[str]) -> str:
    grouped = defaultdict(list)
    for code in competency_codes(value):
        prefix, index = code.split("-")
        grouped[prefix].append(int(index))
    result = []
    for prefix, numbers in grouped.items():
        first = previous = numbers[0]
        for index in numbers[1:] + [None]:
            if index != previous + 1:
                result.append(f"{prefix}-{first}" if previous == first else f"{prefix}-{first}-{previous}")
                if index is None:
                    break
                first = index
            previous = index
    return ", ".join(result)


def name_and_attributes(line: str) -> tuple[str, list[str]]:
    line = line.strip()
    if line.endswith(")."):
        return compact(line[:-1]), []
    attributes = []
    while line.endswith(")"):
        depth = 1
        for start in range(len(line) - 2, -1, -1):
            depth += (line[start] == ")") - (line[start] == "(")
            if depth == 0:
                break
        if depth:
            break
        attributes.insert(0, compact(line[start + 1:-1]))
        line = line[:start].rstrip()
    return compact(line.strip("=. ")), attributes


def blocks(text: str, marker: str) -> tuple[str, list[tuple[str, str]]]:
    text = clean_text(text)
    matches = [match for match in HEADING.finditer(text) if match[1] == marker]
    result = []
    for i, match in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        result.append((match[2].strip(), text[match.end():end].strip()))
    return (text[:matches[0].start()].strip() if matches else text), result


def numeric(value: str) -> int | float:
    return int(value) if re.fullmatch(r"[+-]?[0-9]+", value) else float(value.replace(",", "."))


def hours_dict(raw: str) -> dict:
    components = [value.strip() for value in raw.split(",")] if raw else []
    values = {}
    for key, value in zip(HOURS, components):
        if not NUMBER.fullmatch(value):
            raise ValueError(f"Некорректные часы в значении {raw!r}")
        values[key] = numeric(value)
    values.setdefault("lec", 1)
    values.setdefault("lab", values["lec"])
    values.setdefault("prac", values["lab"])
    values.setdefault("srs", values["lec"] + values["lab"] + values["prac"])
    values.setdefault("exam", 0)
    return values


def module_fields(attributes: list[str], unit="") -> dict:
    result = {"unit": unit} if unit else {}
    for value in attributes:
        if re.fullmatch(r"[0-9,; ]+", value):
            result["kaf"] = re.findall(r"[0-9]+", value)
        elif value.isalpha():
            result["unit"] = value.upper()
        elif re.fullmatch(r"[\w.()]+", value):
            result["code"] = value.upper()
    return result


def parse_modules(text: str) -> dict:
    preamble, sections = blocks(text, "==")
    if preamble:
        sections.insert(0, (DEFAULT_MODULE, preamble))
    result = {}
    for title, body in sections:
        name, attributes = name_and_attributes(title)
        courses = {}
        for line in body.splitlines():
            if line.strip():
                course, fields = name_and_attributes(line)
                courses[course] = module_fields(fields, "ОД")
        if courses:
            module = {"courses": courses}
            if attributes:
                module["att"] = module_fields(attributes)
            result[name or DEFAULT_MODULE] = module

    ungrouped = result.get(DEFAULT_MODULE, {}).get("courses", {})
    for name in list(ungrouped):
        unit = ungrouped[name]["unit"]
        if unit in ("ГИА", "ФТД"):
            title = {"ГИА": "Государственная итоговая аттестация", "ФТД": "Факультативные дисциплины"}[unit]
            result.setdefault(title, {"courses": {}})["courses"][name] = ungrouped.pop(name)
    if DEFAULT_MODULE in result and not ungrouped:
        del result[DEFAULT_MODULE]
    return result


def parse_matrix(text: str) -> dict:
    result = {}
    for line in clean_text(text).splitlines():
        name, attributes = name_and_attributes(line)
        if attributes:
            result[name] = competency_codes(attributes[0])
    return result


def summarize_plan(semesters: dict) -> dict:
    totals = dict.fromkeys(HOURS, 0)
    forms = defaultdict(list)
    for semester, hours in semesters.items():
        for key in HOURS:
            if key in hours:
                totals[key] += numeric(str(hours[key]))
        for form in hours.get("att", []):
            forms[form].append(int(semester))
    if forms:
        totals["att"] = dict(forms)
    return {"semesters": semesters, "course_stat": totals}


def parse_curriculum(text: str) -> dict:
    result = {}
    electives = []
    for line in clean_text(text).splitlines():
        course, periods = name_and_attributes(line)
        if not periods:
            continue
        if periods[0] in ("-", "–", "—"):
            if not electives:
                raise ValueError(f"Для дисциплины по выбору {course!r} нет исходной нагрузки")
            electives.append(course)
            result[course] = summarize_plan(result[electives[0]]["semesters"])
            for name in electives:
                result[name]["elective"] = electives.copy()
            continue
        semesters = {}
        for period in periods:
            sem, *fields = (item.strip() for item in period.split(","))
            if not sem.isdecimal() or int(sem) < 1:
                raise ValueError(f"Некорректный семестр в строке {line!r}")
            row = {key: value for key, value in zip(HOURS, fields) if NUMBER.fullmatch(value)}
            forms = [value for value in fields if value and not NUMBER.fullmatch(value)]
            if forms:
                row["att"] = forms
            semesters[int(sem)] = row
        result[course] = summarize_plan(semesters)
        electives = [course]
    return result


def parse_attributes(text: str) -> dict:
    return {key.strip(): value.strip()
            for line in clean_text(text).splitlines() if ":" in line
            for key, value in [line.split(":", 1)] if key.strip()}


def parse_competencies(text: str) -> dict:
    preamble, sections = blocks(text, "=")
    sections.insert(0, ("default", preamble))
    result = {}
    for category, body in sections:
        current = None
        paragraphs = re.split(r"\n[ \t]*\n+", body)
        for paragraph in paragraphs:
            entry = re.fullmatch(r"([А-ЯЁ]+-[0-9]+)\.\s+(.+)", paragraph, re.S)
            if entry:
                code, description = entry.groups()
                current = {"name": code, "descr": compact(description), "category": category}
                result[code] = current
            elif paragraph and current is not None:
                current.setdefault("indicators", []).append(paragraph.splitlines())
    return result


def assessment(name: str, fields: list[str]) -> dict:
    attributes = {"rating": None, "cmp": ""}
    for field in fields:
        if NUMBER.fullmatch(field):
            attributes["rating"] = numeric(field)
        elif field.lower().startswith(("https://", "http://")):
            attributes["url"] = field
        else:
            codes = competency_codes(field)
            if codes:
                attributes["cmp"] = ", ".join(codes)
    return {"name": name, "att": attributes}


def section_content(body: str) -> tuple[str, dict]:
    paragraphs = re.split(r"\n[ \t]*\n+", body)
    outcomes = {key: [] for key in OUTCOMES}
    description = []
    index = 0
    for paragraph in paragraphs:
        lines = paragraph.splitlines()
        if lines and all(re.match(r"^\s*-(?:\s|$)", line) for line in lines):
            for line in lines:
                value = line.lstrip()[1:].strip(" .,;")
                if value:
                    outcomes[OUTCOMES[index % 3]].append(value)
                index += 1
        elif paragraph:
            description.append(paragraph)
    return "\n\n".join(description), outcomes


def parse_course_text(text: str) -> dict:
    preamble, sections = blocks(text, "==")
    if preamble or not sections:
        raise ValueError("Для описания дисциплины начните файл с == content или другой секции Matrix")
    result = {}
    for name, body in sections:
        if name == "content":
            target, parts = blocks(body, "=")
            result[name] = {"target": target, "parts": []}
            for heading, contents in parts:
                title, fields = name_and_attributes(heading)
                raw = next((field for field in fields if re.match(r"^[0-9+-]", field)), "")
                description, outcomes = section_content(contents)
                codes = competency_codes(fields)
                result[name]["parts"].append({
                    "name": title, "cmp": ", ".join(codes), "content": description,
                    "outcomes": outcomes, "hours_raw": raw, "hours": hours_dict(raw),
                })
        elif name == "evaluations":
            result[name] = {}
            for index, paragraph in enumerate(re.split(r"\n[ \t]*\n+", body)):
                items = [assessment(*name_and_attributes(line)) for line in paragraph.splitlines()
                         if line.strip()]
                if items:
                    result[name][index] = {"sem": index, "data": items}
        elif name in ("biblio", "it"):
            paragraphs = re.split(r"\n[ \t]*\n+", body, maxsplit=1)
            first, second = (paragraphs + [""])[:2]
            keys = ("basic", "additional") if name == "biblio" else ("inet", "app")
            primary = list(dict.fromkeys(filter(None, first.splitlines())))
            secondary = list(dict.fromkeys(line for line in second.splitlines() if line and line not in primary))
            result[name] = dict(zip(keys, (primary, secondary)))
        elif name in ("mto", "authors"):
            result[name] = {name: [line for line in body.splitlines() if line.strip()]}
        elif name == "guidelines":
            intro, hints = blocks(body, "=")
            result[name] = {"general": {"name": "Методические указания", "text": intro}} if intro else {}
            for title, hint in hints:
                label, attributes = name_and_attributes(title)
                result[name][attributes[0] if attributes else label] = {"name": label, "text": hint}
        else:
            raise ValueError(f"Неизвестная секция Matrix {name!r}")
    return result
