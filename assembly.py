"""Combine parsed Matrix documents into one program tree."""

from collections import Counter, defaultdict
import json
from math import floor
from pathlib import Path

from .documents import inspect_docx, parse_excel, parse_plx
from .text import (
    DEFAULT_MODULE, HOURS, OUTCOMES, compact_codes, competency_codes,
    parse_attributes, parse_competencies, parse_course_text, parse_curriculum,
    parse_matrix, parse_modules, read_text,
)

SECTIONS = {
    "attributes": parse_attributes, "modules": parse_modules, "matrix": parse_matrix,
    "curriculum": parse_curriculum, "competencies": parse_competencies,
}
SKIP_DOCUMENTS = {"ЭК", "ЗЧ", "ЗЧО", "К", "КР", "КРП", "ГИА"}
STAGES = {"ОД": 1, "ВД": 2, "УП": 3, "ПП": 3, "НИР": 3}


def _document(base, value, suffixes):
    path = (base / value).resolve()
    if path.suffix.lower() not in suffixes:
        raise ValueError(f"{path}: ожидается формат {', '.join(suffixes)}")
    if not path.is_file():
        raise ValueError(f"Файл отсутствует: {path}")
    return path


def _validate_manifest(manifest, source):
    if not isinstance(manifest, dict):
        raise ValueError(f"{source}: манифест должен быть JSON-объектом")
    allowed = {*SECTIONS, "id", "title", "plan", "courses", "templates", "parents", "parameters", "meta", "references", "bindings"}
    if unknown := set(manifest) - allowed:
        raise ValueError(f"{source}: неизвестные поля {', '.join(sorted(unknown))}")

    identifier = manifest.get("id")
    if type(identifier) is not int or identifier <= 0:
        raise ValueError(f"{source}: id должен быть положительным целым числом")
    if not isinstance(manifest.get("title"), str) or not manifest["title"].strip():
        raise ValueError(f"{source}: укажите название ОПОП в title")
    for key in ("templates", "parameters", "meta", "references", "bindings"):
        if key in manifest and not isinstance(manifest[key], dict):
            raise ValueError(f"{source}: {key} должен быть JSON-объектом")
    for key in ("courses", "parents"):
        if key in manifest and not isinstance(manifest[key], list):
            raise ValueError(f"{source}: {key} должен быть массивом")


def _read_manifest(path, ancestry=()):
    path = path.resolve()
    if path in ancestry:
        chain = " → ".join(str(item) for item in (*ancestry, path))
        raise ValueError(f"Цикл наследования: {chain}")
    manifest = json.loads(read_text(path))
    _validate_manifest(manifest, path)
    parents = [_read_manifest(path.parent / item, (*ancestry, path)) for item in manifest.get("parents", [])]
    return _load_sources(manifest, path.parent, parents)


def _template_records(value, base, identifier):
    result = {}
    for slug, spec in value.items():
        spec = {"path": spec} if isinstance(spec, str) else spec
        if not isinstance(spec, dict) or set(spec) - {"path", "name", "place", "units"} or "path" not in spec:
            raise ValueError(f"Шаблон {slug!r}: ожидается путь или поля path, name, place, units")
        file = _document(base, spec["path"], (".docx",))
        result[slug] = {
            "name": spec.get("name", file.stem), "from_id": identifier,
            **inspect_docx(file),
        }
        for field in ("place", "units"):
            if field in spec:
                result[slug][field] = spec[field]
        if "units" in spec and not isinstance(spec["units"], list):
            raise ValueError(f"Шаблон {slug!r}: units должен быть массивом кодов")
    return result


def _load_sources(manifest, base, parents):
    identifier = manifest["id"]
    parent_ids = [parent["id"] for parent in parents]
    if identifier in parent_ids or len(parent_ids) != len(set(parent_ids)):
        raise ValueError("Идентификаторы ОПОП и её родителей должны быть различны")
    sources = {}
    library = {}
    templates = {}
    bindings = {}
    for parent in parents:
        sources.update(parent["sources"])
        for course_id, course in parent["library"].items():
            if course_id in library and library[course_id] != course:
                raise ValueError(f"В родительских библиотеках повторяется ID {course_id}")
            library[course_id] = course
        templates.update(parent["templates"])
        bindings.update(parent["bindings"])

    if manifest.get("plan"):
        plan = parse_plx(_document(base, manifest["plan"], (".plx", ".xml")))
        if "competencies" in sources:
            plan["competencies"] = {**sources["competencies"]["data"], **plan["competencies"]}
        sources.update({key: {"data": value, "from_id": identifier} for key, value in plan.items()})
    for key, parse in SECTIONS.items():
        if key in manifest:
            value = manifest[key]
            if isinstance(value, str):
                value = parse(read_text(_document(base, value, (".txt",))))
            if not isinstance(value, dict):
                raise ValueError(f"{key}: ожидается текстовый файл или JSON-объект")
            if key == "competencies":
                value = {**sources.get(key, {}).get("data", {}), **{
                    code: {"name": code, "descr": entry} if isinstance(entry, str) else entry
                    for code, entry in value.items()
                }}
            sources[key] = {"data": value, "from_id": identifier}
    if "references" in manifest:
        sources["references"] = {"data": manifest["references"], "from_id": identifier}

    local = set()
    for index, value in enumerate(manifest.get("courses", []), 1):
        spec = {"path": value} if isinstance(value, str) else value
        if not isinstance(spec, dict) or set(spec) - {"path", "name", "id"} or "path" not in spec:
            raise ValueError("Описание дисциплины должно быть путём или объектом с полями path, name, id")
        path = _document(base, spec["path"], (".txt", ".xlsx", ".xls"))
        if path.suffix.lower() == ".txt":
            name, data = path.stem, parse_course_text(read_text(path))
        else:
            name, data = parse_excel(path)
        if "name" in spec and not isinstance(spec["name"], str):
            raise ValueError(f"{path}: имя дисциплины должно быть строкой")
        name = spec.get("name", name).strip()
        if not name or name in local:
            raise ValueError(f"{path}: отсутствует название или повторяется дисциплина {name!r}")
        local.add(name)
        course_id = spec.get("id", -(identifier * 1_000_000 + index))
        if type(course_id) is not int or not course_id:
            raise ValueError(f"{path}: ID записи дисциплины должен быть ненулевым целым числом")
        if course_id in library and library[course_id]["name"] != name:
            raise ValueError(f"{path}: ID {course_id} уже принадлежит другой дисциплине")
        library[course_id] = {"name": name, "comp_id": course_id, "from_id": identifier, "data": data}

    templates.update(_template_records(manifest.get("templates", {}), base, identifier))
    bindings.update(manifest.get("bindings", {}))
    if not any((sources.get(key, {}).get("data") for key in ("modules", "matrix", "curriculum"))) and not library:
        raise ValueError("Нужен учебный план, текстовый список дисциплин, матрица или описание дисциплины")
    return {"id": identifier, "title": manifest["title"], "sources": sources, "library": library,
            "templates": templates, "parents": [parent["id"] for parent in parents], "bindings": bindings,
            "parameters": manifest.get("parameters", {}), "meta": manifest.get("meta", {})}


def _hours_for_parts(parts, totals):
    weights = [part["hours"] for part in parts]
    if not parts or totals is None:
        return weights
    allocation = [{} for _ in parts]
    for key in HOURS:
        amounts = [max(0, hours[key]) for hours in weights]
        if not any(amounts):
            amounts = [1] * len(parts)
        total = totals.get(key, 0)
        shares = [total * weight / sum(amounts) for weight in amounts]
        rounded = [floor(share) for share in shares]
        remainder = total - sum(rounded)
        for index in sorted(range(len(parts)), key=lambda i: shares[i] - rounded[i], reverse=True):
            if remainder <= 0:
                break
            extra = min(1, remainder)
            rounded[index] += extra
            remainder -= extra
        for result, hours in zip(allocation, rounded):
            result[key] = hours
    return allocation


def _summary(hours):
    total = sum(hours.get(key, 0) for key in HOURS)
    return {"hours": total, "hours_ze": total / 36}


def _hour_text(hours):
    return ", ".join(str(hours.get(key, 0)) for key in HOURS)


def _filtered_codes(raw, allowed):
    codes = competency_codes(raw)
    return [code for code in codes if not allowed or code in allowed]


def _evaluation_data(source, semesters, allowed):
    explicit = {int(entry["semester"]): entry for entry in source.values() if entry.get("semester")}
    positional = {int(index): entry for index, entry in source.items() if not entry.get("semester")}
    candidates = sorted(set(semesters) | set(explicit))
    semester_positions = {semester: index for index, semester in enumerate(semesters)}
    result = {}
    used = set()
    for semester in candidates:
        if semester in explicit:
            entry = explicit[semester]
        elif semester in semesters:
            slot = semester_positions[semester]
            if slot in positional:
                used.add(slot)
                entry = positional[slot]
            elif positional and slot > max(positional):
                entry = positional[max(positional)]
            else:
                continue
        else:
            continue
        tasks = []
        codes = []
        for item in entry["data"]:
            attributes = item["att"].copy()
            current = _filtered_codes(attributes.get("cmp", ""), allowed)
            attributes["cmp"] = compact_codes(current)
            codes.extend(current)
            tasks.append({"name": item["name"], "att": attributes})
        result[semester] = {"data": tasks, "stat": {
            "rating": sum(item["att"]["rating"] or 0 for item in tasks), "cmp": compact_codes(codes),
        }}
    return result, [entry for key, entry in positional.items() if key not in used]


def _course_content(data, allowed, totals):
    content = data.get("content", {})
    sections = content.get("parts", [])
    hours = _hours_for_parts(sections, totals)
    parts = []
    outcomes = {key: [] for key in OUTCOMES}
    codes = []
    aggregate = dict.fromkeys(HOURS, 0)
    for section, allocation in zip(sections, hours):
        current = _filtered_codes(section["cmp"], allowed)
        codes.extend(current)
        parts.append({"name": section["name"], "cmp": compact_codes(current),
                      "content": section["content"], "outcomes": section["outcomes"],
                      "hours": allocation, "hours_z": _summary(allocation)["hours"],
                      "hours_raw": _hour_text(allocation)})
        for key in HOURS:
            aggregate[key] += allocation[key]
        for key in OUTCOMES:
            outcomes[key].extend(section["outcomes"].get(key, []))
    result = {"target": content.get("target", ""), "parts": parts}
    if parts:
        result["parts_stat"] = {
            "cmp": compact_codes(codes), "hours": aggregate, "hours_raw": _hour_text(aggregate),
            "hours_z": _summary(aggregate)["hours"], "hours_ze": _summary(aggregate)["hours_ze"],
        }
    return result, {key: list(dict.fromkeys(items)) for key, items in outcomes.items()}


def _assemble_course(name, chosen, entry, plan, allowed, descriptions, warnings):
    data = chosen["data"] if chosen else {}
    semesters = {int(index): hours for index, hours in plan.get("semesters", {}).items()}
    semesters = dict(sorted(semesters.items()))
    totals = plan.get("course_stat")
    body, outcomes = _course_content(data, allowed, totals)
    evaluations, unassigned = _evaluation_data(data.get("evaluations", {}), semesters, allowed)
    if body["parts"] and totals is None:
        warnings.append(f"{name}: нет строки учебного плана, сохранены часы из описания")
    if unassigned:
        warnings.append(f"{name}: часть оценочных средств не сопоставлена с семестрами")

    meta = {
        "cmp": allowed, "cmp_raw": compact_codes(allowed),
        "cmp_descr": [{key: descriptions.get(code, {}).get(key, code if key == "name" else "")
                       for key in ("name", "descr", "category")} for code in allowed],
        "outcomes": outcomes,
        "evaluations": sorted({item["name"] for semester in evaluations.values() for item in semester["data"]}),
    }
    if semesters:
        exam_labels = {index: str(index) + (f" ({', '.join(row['att'])})" if row.get("att") else "")
                       for index, row in semesters.items()}
        meta.update({
            "semesters": semesters, "semesters_stat": {index: _summary(
                {key: float(row.get(key, 0)) for key in HOURS}) for index, row in semesters.items()},
            "exam": ", ".join(exam_labels.values()), "exam_arr": exam_labels,
            "exam_stat": ", ".join(sorted({form for row in semesters.values() for form in row.get("att", [])})) or "нет",
        })
    if totals is not None:
        meta.update({
            "hours": totals, "hours_raw": _hour_text(totals), "hours_stat": _summary(totals),
        })

    result = {"content": body, "evaluations": evaluations, "evaluations_stat": {
        "cmp": compact_codes([code for row in evaluations.values() for code in competency_codes(row["stat"]["cmp"])]),
    }}
    if unassigned:
        result["evaluations_unassigned"] = unassigned
    for key in ("authors", "biblio", "it", "mto", "guidelines"):
        result[key] = data.get(key, {})
    return {"name": name, **entry, "meta": meta, "data": result}


def _all_courses(modules, library, curriculum, matrix, warnings):
    result = {}
    for module, content in modules.items():
        for name, course in content["courses"].items():
            if name in result:
                raise ValueError(f"Дисциплина {name!r} встречается больше чем в одном модуле")
            result[name] = {"module": "" if module == DEFAULT_MODULE else module, "unit": course.get("unit", "ОД"),
                            "code": course.get("code", ""), "kaf": course.get("kaf", [])}
    for name in dict.fromkeys((*curriculum, *matrix, *(entry["name"] for entry in library.values()))):
        if name in result:
            continue
        if not modules:
            result[name] = {"module": "", "unit": "ОД", "code": "", "kaf": []}
        else:
            warnings.append(f"{name}: запись есть во входных материалах, но отсутствует в списке дисциплин")
    return result


def _template_index(templates):
    by_place = {}
    for slug, item in templates.items():
        if item.get("place"):
            for unit in item.get("units", []):
                by_place.setdefault(item["place"], {})[unit] = {"slug": slug, **item}
    return {"index_by_slug": templates, "index_by_place": by_place}


def _matrix_stat(courses, matrix, field):
    result = defaultdict(Counter)
    for name, entry in courses.items():
        if matrix.get(name):
            result[entry[field] or DEFAULT_MODULE].update(matrix[name])
    return dict(result)


def _competency_stats(matrix, courses, definitions):
    result = {}
    for code in competency_codes([code for codes in matrix.values() for code in codes]):
        entry = {"name": code, "descr": "", "category": "", **definitions.get(code, {})}
        related = [name for name, course in courses.items() if code in course["meta"]["cmp"]]
        entry["courses"] = [name for name in related if courses[name]["unit"] in STAGES]
        entry["outcomes"] = {key: sorted({item for name in related
                                        for part in courses[name]["data"]["content"]["parts"]
                                        if code in competency_codes(part["cmp"])
                                        for item in part["outcomes"][key]}) for key in OUTCOMES}
        prefix = code.split("-", 1)[0]
        entry["unit"] = {"УК": ["универсальная", "универсальные", "универсальных"],
                         "ОПК": ["общепрофессиональная", "общепрофессиональные", "общепрофессиональных"],
                         "БК": ["базовая", "базовые", "базовых"]}.get(
                             prefix, ["профессиональная", "профессиональные", "профессиональных"])
        result[code] = entry
    return result


def _course_links(courses):
    for name, course in courses.items():
        meta = course["meta"]
        own = meta.get("semesters", {})
        meta["prev_next"] = {"prev": None, "next": None}
        meta["stage"] = {}
        for code in meta["cmp"]:
            stages = dict.fromkeys((1, 2, 3))
            meta["stage"][code] = stages
            for other_name, other in courses.items():
                stage = STAGES.get(other["unit"])
                if stage and code in other["meta"]["cmp"]:
                    if stages[stage] is None:
                        stages[stage] = []
                    stages[stage].append(other_name)
        related = [(other_name, other["meta"]["semesters"]) for other_name, other in courses.items()
                   if other_name != name and other["unit"] not in SKIP_DOCUMENTS
                   and other["meta"].get("semesters") and set(meta["cmp"]).intersection(other["meta"]["cmp"])]
        if own:
            meta["prev_next"] = {
                "prev": [item for item, semesters in related if min(semesters) < min(own)] or None,
                "next": [item for item, semesters in related if max(semesters) > max(own)] or None,
            }


def _checks(courses):
    errors = {}
    for name, course in courses.items():
        data = course["data"]
        if course["course_id"] is None:
            continue
        missing = [key for key, value in {
            "target": data["content"]["target"], "parts": data["content"]["parts"],
            "evaluations": data["evaluations"], "basic_biblio": data["biblio"].get("basic"),
            "additional_biblio": data["biblio"].get("additional"), "internet": data["it"].get("inet"),
            "applications": data["it"].get("app"), "mto": data["mto"].get("mto"),
            "authors": data["authors"].get("authors"), "outcomes": any(course["meta"]["outcomes"].values()),
        }.items() if not value]
        course["percent"] = round(100 * (10 - len(missing)) / 10)
        errors[name] = {"missing": missing}
    return errors


def _coverage(count, total):
    return {"count": count, "of_which": total, "percent": round(100 * count / total) if total else 0,
            "result": "empty" if not total else "complete" if count == total else "incomplete"}


def _statistics(courses, matrix, curriculum, attributes, competencies, references, templates):
    with_description = [course for course in courses.values() if course["course_id"] is not None and course["unit"] not in SKIP_DOCUMENTS]
    result = {
        "courses": _coverage(len(with_description), sum(course["unit"] not in SKIP_DOCUMENTS for course in courses.values())),
        "matrix": _coverage(sum(bool(matrix.get(name)) for name in courses), len(courses)),
        "curriculum": _coverage(sum(bool(curriculum.get(name)) for name in courses), len(courses)),
        "attributes": _coverage(sum(bool(value) for value in attributes.values()), len(attributes)),
        "competencies": _coverage(sum(bool(item["descr"]) for item in competencies.values()), len(competencies)),
        "references": _coverage(sum(bool(item.get("data")) for item in references.values()), len(references)),
        "templates": _coverage(len(templates), len(templates)),
    }
    quality = round(sum(course["percent"] for course in with_description) / len(with_description)) if with_description else 0
    result["courses"]["quality"] = quality
    result["total"] = {"title": "Итоговая готовность ОПОП",
                       "percent": round((sum(item["percent"] for item in result.values()) + quality) / (len(result) + 1))}
    return result


def build_opop(manifest: str | Path | dict, *, base: str | Path = ".") -> dict:
    """Build the Matrix JSON tree from a JSON manifest or a single program definition."""
    if isinstance(manifest, dict):
        base = Path(base)
        _validate_manifest(manifest, "ОПОП")
        parents = [_read_manifest(base / item) for item in manifest.get("parents", [])]
        inputs = _load_sources(manifest, base, parents)
    else:
        inputs = _read_manifest(Path(manifest))

    identifier = inputs["id"]
    content = {
        output: inputs["sources"].get(key, {"from_id": identifier, "data": {}})
        for key, output in [("modules", "courses"), ("matrix", "matrix"),
                            ("curriculum", "curriculum"), ("attributes", "attributes"),
                            ("competencies", "lib-competencies"), ("references", "lib-references")]
    }
    matrix = {name: competency_codes(codes) for name, codes in content["matrix"]["data"].items()}
    curriculum = content["curriculum"]["data"]
    library = inputs["library"]
    templates = inputs["templates"]
    descriptions = content["lib-competencies"]["data"]
    references = content["lib-references"]["data"]
    # Local descriptions win even when their IDs were already present in an inherited library.
    by_name = {item["name"].casefold(): item for item in
               sorted(library.values(), key=lambda item: item["from_id"] == identifier)}
    warnings = []
    items = _all_courses(content["courses"]["data"], library, curriculum, matrix, warnings)
    courses = {}
    complete = {}
    index = {}
    departments = {str(item["value"]): item["key"]
                   for group in references.get("kaf", {}).get("data", []) for item in group["data"]}
    for name, entry in items.items():
        requested = inputs["bindings"].get(name, name)
        if not isinstance(requested, (str, int)):
            raise ValueError(f"Ручная привязка для {name!r} должна быть именем или ID дисциплины")
        chosen = library.get(requested) if isinstance(requested, int) else by_name.get(requested.casefold())
        if chosen is None and name in inputs["bindings"]:
            raise ValueError(f"Ручная привязка для {name!r} не найдена в библиотеке: {requested!r}")
        linked = entry.copy()
        if chosen:
            linked["course_id"] = chosen["comp_id"]
            linked["from_id"] = chosen["from_id"]
            linked["method"] = "manual" if name in inputs["bindings"] else ("local" if chosen["from_id"] == identifier else "lib")
            index[chosen["comp_id"]] = name
            if name not in matrix and chosen["data"].get("cmp_hint"):
                matrix[name] = chosen["data"]["cmp_hint"]
                warnings.append(f"{name}: коды компетенций взяты из Excel, строки матрицы нет")
        complete[name] = linked
        course_entry = {"course_id": linked.get("course_id"), **entry}
        course_entry["kaf_descr"] = [departments.get(str(code), code) for code in entry["kaf"]]
        courses[name] = _assemble_course(name, chosen, course_entry, curriculum.get(name, {}),
                                         matrix.get(name, []), descriptions, warnings)
    _course_links(courses)
    content["courses"] = {**content["courses"], "complete": complete, "index": index,
                          "clean": courses, "errors": _checks(courses)}
    content["matrix"] = {**content["matrix"], "data": matrix, "stat": {
        "modules": _matrix_stat(items, matrix, "module"),
        "courses": _matrix_stat(items, matrix, "unit"),
        "all": Counter(code for codes in matrix.values() for code in codes),
    }}
    competencies = _competency_stats(matrix, courses, descriptions)
    content.update({
        "lib-courses": {"from_id": identifier, "data": library},
        "lib-templates": {"from_id": identifier, "data": templates},
        "set-courses": {"from_id": identifier, "data": inputs["bindings"]},
        **{f"set-{key}": {"from_id": identifier, "data": {}} for key in ("competencies", "references", "templates")},
        "competencies": {"data": competencies},
        "references": {"data": references},
        "templates": {"data": {"templates": _template_index(templates)} if templates else {}},
    })
    return {
        "main": {"id": identifier, "title": inputs["title"]},
        "param": {**inputs["parameters"], "parents": {"data": inputs["parents"]}},
        "meta": inputs["meta"], "content": content,
        "statistics": _statistics(courses, matrix, curriculum, content["attributes"]["data"],
                                  competencies, references, templates),
        "warnings": warnings,
    }
