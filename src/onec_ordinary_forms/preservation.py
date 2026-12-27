"""Проверка сохранности привязок и флагов «Кнопка по умолчанию» при пересборке формы."""

from __future__ import annotations

from collections import Counter
from decimal import Decimal, InvalidOperation
import hashlib
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path


def _bindings_signature(root: ET.Element) -> dict[str, list[str]]:
    """Compare complete anchors and dimension profiles, including nested controls."""
    result: dict[str, list[str]] = {}
    for element in root.iter():
        name = element.get("name")
        bindings = element.find("Position/Bindings")
        if name and bindings is not None and len(bindings):
            # Both trees are produced by the same XML writer. Ignore indentation
            # while retaining the order of repeated dimension records.
            signature = ET.canonicalize(ET.tostring(bindings, encoding="unicode"), strip_text=True)
            result.setdefault(name, []).append(signature)
    return result


def _default_buttons(root: ET.Element) -> set[str]:
    return {
        button.get("name", "") for button in root.iter("Button")
        if button.findtext("DefaultAction") in ("true", "1")
        or button.findtext("DefaultButton") in ("true", "1")
    }


def find_preservation_regressions(base_bin: Path, rebuilt_bin: Path) -> list[str]:
    from . import dump_form_bin

    with tempfile.TemporaryDirectory(prefix="onec-ordinary-regressions-") as temp_dir:
        temp = Path(temp_dir)
        base_xml = temp / "base.xml"
        rebuilt_xml = temp / "rebuilt.xml"
        dump_form_bin(base_bin, base_xml)
        dump_form_bin(rebuilt_bin, rebuilt_xml)
        base_root = ET.parse(base_xml).getroot()
        rebuilt_root = ET.parse(rebuilt_xml).getroot()

    return compare_layout(base_root, rebuilt_root)


def compare_layout(base_root: ET.Element, rebuilt_root: ET.Element) -> list[str]:
    problems: list[str] = []
    base_bindings = _bindings_signature(base_root)
    rebuilt_bindings = _bindings_signature(rebuilt_root)
    for name, signature in base_bindings.items():
        if name not in rebuilt_bindings:
            problems.append(f"Привязки элемента '{name}' потеряны полностью")
        elif rebuilt_bindings[name] != signature:
            problems.append(f"Привязки элемента '{name}' изменены")

    for name in sorted(_default_buttons(base_root) - _default_buttons(rebuilt_root)):
        problems.append(f"У кнопки '{name}' потерян флаг «Кнопка по умолчанию»")
    return problems


def verify_requested(source: ET.Element, result: ET.Element, assets: Path) -> list[str]:
    """Check observable settings after reading the generated stream back."""
    from .ordinary_stream import control_type_from_xml_tag

    problems = []
    unsupported = {"SkipOnInput", "ContextMenu", "ExtendedTooltip", "CancelButton", "InputHint", "PeriodChooser"}
    for node in source.iter():
        for prop in node:
            if prop.tag in unsupported or (node.tag, prop.tag) in {
                ("RadioButton", "Items"), ("GroupBox", "Representation"), ("CheckBox", "ValueType")
            }:
                problems.append(f"{node.get('name', node.tag)}: запись {prop.tag} не поддерживается")
    pictures = Counter(pic.get("sha256") for pic in result.iter("Picture"))
    for picture in source.iter("Picture"):
        filename = picture.get("file")
        if filename and not (assets / filename).is_file():
            problems.append(f"Не найден файл картинки {filename}")
        elif filename:
            digest = hashlib.sha256((assets / filename).read_bytes()).hexdigest()
            if pictures[digest] == 0:
                problems.append(f"Не сохранена картинка {filename}")
            else:
                pictures[digest] -= 1

    def controls(root):
        return {(el.tag, el.get("name")): el for el in root.iter()
                if el.get("name") and control_type_from_xml_tag(el.tag)}

    actual = controls(result)
    for key, element in controls(source).items():
        name = key[1]
        found = actual.get(key)
        if found is None:
            problems.append(f"{name}: элемент {key[0]} отсутствует после сборки")
            continue
        if key[0] == "Table":
            requested = element.findall("Columns/Column")
            columns = found.findall("Columns/Column")
            if [c.get("name") for c in requested] != [c.get("name") for c in columns]:
                problems.append(f"{name}: состав или порядок колонок изменился")
                continue
            for col, saved in zip(requested, columns):
                path = f"{name}.{col.get('name')}"
                if col.get("order") is not None and col.get("order") != saved.get("order"):
                    problems.append(f"{path}: не сохранён order")
                for tag, default in (
                    ("DataPath", ""), ("Width", "100"), ("Style", "12590592"),
                    ("EditorControl", "InputField"), ("Visible", "true"), ("ReadOnly", "false"),
                    ("ChoiceButton", ""), ("ChoiceListButton", ""), ("ClearButton", ""),
                    ("UsePicture", "false"), ("ColumnKind", "0"), ("CheckMode", "4"),
                    ("DataPathMode", "1"), ("OutputMode", "0"), ("PresentationIndex", "15"),
                ):
                    value = col.findtext(tag)
                    if value is None:
                        continue
                    restored = saved.findtext(tag, default)
                    if tag in {"Visible", "ReadOnly", "UsePicture", "ChoiceButton", "ChoiceListButton", "ClearButton"}:
                        value = {"1": "true", "0": "false"}.get(value, value)
                    if tag == "Width":
                        try:
                            if Decimal(value) == Decimal(restored):
                                continue
                        except InvalidOperation:
                            pass
                    if value != restored:
                        problems.append(f"{path}: не сохранено свойство {tag}")
                _check_events(col, saved, path, problems)
        _check_events(element, found, name, problems)
    _check_events(source, result, "Form", problems)
    return problems


def _check_events(source: ET.Element, result: ET.Element, name: str, problems: list[str]) -> None:
    handlers = {(event.text or "").strip() for event in result.findall("Events/Event")}
    for event in source.findall("Events/Event"):
        handler = (event.text or "").strip()
        if handler and handler not in handlers:
            problems.append(f"{name}: не сохранён обработчик {event.get('name')}")
