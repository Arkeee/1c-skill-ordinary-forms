"""Проверка локальной выборки Form.bin. В отчёте нет имён объектов и путей."""

from __future__ import annotations

import argparse
from collections import Counter
import contextlib
from decimal import Decimal
import hashlib
import io
from pathlib import Path
import tempfile
from types import SimpleNamespace
import xml.etree.ElementTree as ET

from onec_ordinary_forms import dump_form_bin
from onec_ordinary_forms.cli import build_bin, same_xml_section


def sample(folder: Path, limit: int) -> list[Path]:
    files = sorted(folder.rglob("Form.bin"), key=lambda p: (-p.stat().st_size, p.as_posix()))
    if len(files) <= limit:
        return files
    # Включаем самые крупные, затем равномерно распределяем остальные по рангу размера.
    top = min(20, limit // 4)
    return files[:top] + [files[top + i * (len(files) - top - 1) // max(1, limit - top - 1)]
                          for i in range(limit - top)]


def check(path: Path, temp: Path, counts: Counter, edit: bool) -> None:
    xml = temp / "Form.xml"
    binary = temp / "copy.bin"
    dump_form_bin(path, xml)
    counts["разобрано"] += 1
    root = ET.parse(xml).getroot()
    tables = root.findall(".//Table")
    widths = root.findall(".//Table/Columns/Column/Width")
    counts["таблиц"] += len(tables)
    counts["колонок"] += len(root.findall(".//Table/Columns/Column"))
    counts["с таблицами"] += bool(tables)
    counts["с панелями"] += root.find(".//Panel") is not None
    counts["с картинками"] += root.find(".//Picture[@file]") is not None
    counts["с событиями"] += root.find(".//Events/Event") is not None
    args = SimpleNamespace(xml=xml, out_bin=binary, base=path, asset_root=None,
                           allow_layout_loss=False, verify=True)
    build_bin(args)
    counts["собрано с проверкой"] += 1
    if binary.read_bytes() != path.read_bytes():
        raise ValueError("изменились байты")
    counts["совпало побайтно"] += 1
    if not edit or not widths:
        return
    counts["правок начато"] += 1
    widths[0].text = str(Decimal(widths[0].text) + 1)
    ET.ElementTree(root).write(xml, encoding="utf-8")
    build_bin(args)
    after = temp / "checked.xml"
    dump_form_bin(binary, after)
    if not same_xml_section(root, ET.parse(after).getroot()):
        raise ValueError("расхождение XML после правки")
    counts["точечных правок"] += 1


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--limit", type=int, default=300, help="Сколько форм проверить")
    parser.add_argument("--edit", action="store_true", help="Проверить изменение ширины первой колонки")
    args = parser.parse_args()
    if args.limit < 1 or not args.folder.is_dir():
        parser.error("Нужны каталог и положительный размер выборки")
    files = sample(args.folder, args.limit)
    if not files:
        parser.error("Form.bin не найден")
    counts = Counter()
    unique = set()
    for i, path in enumerate(files, 1):
        try:
            unique.add(hashlib.sha256(path.read_bytes()).digest())
            with tempfile.TemporaryDirectory() as work, contextlib.redirect_stderr(io.StringIO()):
                check(path, Path(work), counts, args.edit)
        except (Exception, SystemExit) as exc:
            counts["ошибки"] += 1
            print(f"№{i} — {type(exc).__name__}", flush=True)
    print(f"Файлов {len(files)}, разных по содержимому {len(unique)}")
    for key, value in counts.items():
        print(key, value)
    return int(bool(counts["ошибки"]))


if __name__ == "__main__":
    raise SystemExit(main())
