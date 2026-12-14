"""Command line entry point for the Matrix importer."""

import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
from xml.etree.ElementTree import ParseError
from zipfile import BadZipFile

from .assembly import build_opop


def _write(path, text):
    temporary = None
    try:
        with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as file:
            temporary = Path(file.name)
            file.write(text)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def main(argv=None):
    cli = argparse.ArgumentParser(description="Собрать JSON ОПОП из входящих документов Matrix")
    cli.add_argument("files", nargs="*", type=Path, help="Один PLX, описания дисциплин XLS/XLSX или TXT, шаблоны DOCX")
    cli.add_argument("--manifest", type=Path, help="JSON-манифест, пути в нём относительно его каталога")
    cli.add_argument("--id", type=int, default=1, help="Идентификатор ОПОП в режиме прямой передачи файлов")
    cli.add_argument("--title", help="Название ОПОП в режиме прямой передачи файлов")
    cli.add_argument("-o", "--output", type=Path, help="Записать в файл, по умолчанию вывести JSON")
    args = cli.parse_args(argv)
    if args.manifest and (args.files or args.title or args.id != 1):
        cli.error("--manifest используется отдельно от списка файлов, --title и --id")
    if not args.manifest and not args.files:
        cli.error("Укажите --manifest или входящие документы")

    try:
        if args.manifest:
            definition = args.manifest
        else:
            plans = [str(path) for path in args.files if path.suffix.lower() in (".plx", ".xml")]
            if len(plans) > 1:
                raise ValueError("Для одной ОПОП укажите один основной PLX")
            templates = {path.stem: str(path) for path in args.files if path.suffix.lower() == ".docx"}
            courses = [str(path) for path in args.files if path.suffix.lower() not in (".plx", ".xml", ".docx")]
            definition = {"id": args.id, "title": args.title or (Path(plans[0]).stem if plans else "ОПОП"),
                          "courses": courses, "templates": templates, **({"plan": plans[0]} if plans else {})}
        result = build_opop(definition)
        encoded = json.dumps(result, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        if args.output:
            _write(args.output, encoded)
        else:
            sys.stdout.write(encoded)
    except (OSError, ValueError, TypeError, KeyError, BadZipFile, ParseError) as exc:
        cli.exit(1, f"Ошибка импорта: {exc}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
