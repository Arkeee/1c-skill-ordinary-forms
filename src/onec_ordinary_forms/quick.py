"""Короткие команды для повседневных задач с обычными формами."""

from __future__ import annotations

import argparse
import copy
from decimal import Decimal
from pathlib import Path
import tempfile
import xml.etree.ElementTree as ET

from .ordinary_properties import control_descriptor
from .ordinary_stream import control_type_from_xml_tag, get_multilang_text


def controls(root):
    """Отсекаем вложенные команды и описания редакторов колонок."""
    for child in root:
        if child.tag in ("Pages", "Page"):
            yield from controls(child)
        elif child.get("name") and control_type_from_xml_tag(child.tag):
            yield child
            yield from controls(child)


def load_xml(path: Path) -> ET.Element:
    if path.suffix.lower() == ".xml":
        root = ET.parse(path).getroot()
        if root.tag != "Form":
            raise ValueError("Ожидается XML обычной формы")
        return root
    from .cli import read_source
    with tempfile.TemporaryDirectory() as work:
        return read_source(path.read_bytes(), Path(work)).xml


def short(text: str, limit: int = 86) -> str:
    line = " ".join(text.split())
    return line if len(line) <= limit else line[:limit - 1] + "…"


def brief(args):
    root = load_xml(args.source)
    nodes = list(controls(root))
    tables = [n for n in nodes if n.tag == "Table"]
    columns = sum(len(n.findall("Columns/Column")) for n in tables)
    title = short(get_multilang_text(root, "Title"))
    print(f"{title} · {root.findtext('Width', '?')}×{root.findtext('Height', '?')} · "
          f"элементов {len(nodes)}, таблиц {len(tables)}, колонок {columns}, "
          f"реквизитов {len(root.findall('Attributes/Attribute'))}, событий {len(root.findall('.//Events/Event'))}")
    find = args.find.casefold()
    rows = []
    for node in sorted(nodes, key=lambda n: n.tag != "Table"):
        name = node.get("name")
        title = get_multilang_text(node, "Title")
        data = node.findtext("DataPath", "")
        handlers = ", ".join(e.text or "" for e in node.findall("Events/Event"))
        cols = node.findall("Columns/Column")
        descriptor = control_descriptor(control_type_from_xml_tag(node.tag))
        summary = f"{descriptor.platform_name if descriptor else node.tag} {name}"
        if cols:
            summary += f" [{len(cols)}]"
        if title and title != name and not cols:
            summary += " · " + short(title)
        if data:
            summary += " → " + data
        if handlers:
            summary += " · " + short(handlers)
        if not find or find in summary.casefold() or find in node.tag.casefold():
            rows.append(summary)
        if find:
            for col in cols:
                title = get_multilang_text(col, "Title")
                path = col.findtext("DataPath", "")
                parts = [f"{name}.{col.get('name')}"]
                if title and title != col.get("name"):
                    parts.append(short(title, 40))
                if path and path != col.get("name"):
                    parts.append(path)
                parts.append(f"ширина {col.findtext('Width', '?')}")
                if col.findtext("Visible") in ("false", "0"):
                    parts.append("скрыта")
                if col.findtext("ReadOnly") in ("true", "1"):
                    parts.append("только просмотр")
                line = " · ".join(parts)
                if find in line.casefold():
                    rows.append(line)
    for line in rows[:args.limit]:
        print(short(line, 160))
    if len(rows) > args.limit:
        print(f"Ещё {len(rows) - args.limit}. Уточните --find или увеличьте --limit.")
    if not rows:
        print("Совпадений нет.")


PROPERTIES = {"ширина": "Width", "заголовок": "Title", "видимость": "Visible",
              "толькопросмотр": "ReadOnly"}


def target(root, names):
    def one(items, name):
        matches = [it for it in items if it.get("name", "").casefold() == name.casefold()]
        if len(matches) != 1:
            raise ValueError(f"{name} — найдено объектов {len(matches)}, нужен ровно один")
        return matches[0]
    node = one(controls(root), names[0])
    if len(names) == 2:
        node = one(node.findall("Columns/Column"), names[1])
    return node


def apply(root, operations):
    edits = {}
    for operation in operations:
        path, sep, value = operation.partition("=")
        parts = path.split(".")
        if not sep or len(parts) not in (2, 3) or not value.strip():
            raise ValueError("Ожидается Элемент.Свойство=значение или Таблица.Колонка.Свойство=значение")
        prop = parts.pop()
        tag = PROPERTIES.get(prop.casefold(), prop)
        element = target(root, parts)
        allowed = {"Button", "LabelDecoration", "GroupBox", "CheckBox"}
        if (tag not in PROPERTIES.values() or
                element.tag != "Column" and (element.tag not in allowed or tag not in {"Title", "Visible"})):
            raise ValueError(f"{path} — быстрая правка этого свойства не поддерживается")
        key = (tuple(name.casefold() for name in parts), tag)
        if key in edits:
            raise ValueError(f"Свойство задано дважды — {path}")
        field = element.find(tag)
        if field is None:
            field = ET.SubElement(element, tag)
        if tag == "Title":
            item = field.find("Item[@lang='ru']")
            if item is None:
                item = ET.SubElement(field, "Item", lang="ru")
            item.text = value
        elif tag == "Width":
            if not value.isdecimal() or int(value) <= 0:
                raise ValueError("Ширина должна быть целым положительным числом")
            field.text = str(int(value))
        else:
            flag = value.casefold()
            if flag not in {"да", "нет", "true", "false", "0", "1"}:
                raise ValueError("Для флага укажите да или нет")
            field.text = "true" if flag in {"да", "true", "1"} else "false"
        edits[key] = path
    return edits


def verify_edits(expected, actual, edits):
    """Сверяем правки и весь остальной XML, включая порядок колонок и события."""
    from .cli import same_xml_section
    for (names, tag), path in edits.items():
        before, after = target(expected, names), target(actual, names)
        if tag == "Title":
            ok = same_xml_section(before.find(tag), after.find(tag))
        elif tag == "Width":
            ok = Decimal(before.findtext(tag)) == Decimal(after.findtext(tag, "0"))
        else:
            ok = before.findtext(tag) == after.findtext(tag, "true" if tag == "Visible" else "false")
        if not ok:
            raise ValueError(f"Не удалось сохранить {path}")
        for node in (before, after):
            if node.find(tag) is not None:
                node.remove(node.find(tag))
    if not same_xml_section(expected, actual):
        raise ValueError("При правке изменились другие свойства формы. Результат не записан.")


def edit(args):
    from .cli import read_source, patched_form_stream_from_base, container_file_times_from_xml
    from .formbin import build_form_bin_container
    output = args.out
    if output.resolve() == args.source.resolve():
        raise ValueError("Укажите отдельный выходной файл")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as work:
        temp = Path(work)
        assets = temp / "assets"
        base = read_source(args.source.read_bytes(), assets)
        root = copy.deepcopy(base.xml)
        changes = apply(root, args.operations)
        form = patched_form_stream_from_base(root, base, assets)
        if form is None:
            raise ValueError("Не удалось выполнить точечную правку")
        candidate = temp / "result.bin"
        candidate.write_bytes(build_form_bin_container(form, base.module, file_times=container_file_times_from_xml(root)))
        checked = read_source(candidate.read_bytes(), temp / "check")
        if checked.module != base.module:
            raise ValueError("Модуль изменился при правке")
        verify_edits(root, checked.xml, changes)
        candidate.replace(output)
    print(f"Записано {output}. Проверено свойств — {len(changes)}.")


def new(args):
    from .cli import build_bin, write_pretty_xml
    folder = args.folder
    if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
        raise ValueError("Для новой формы нужен пустой каталог")
    if not args.title.strip():
        raise ValueError("Введите заголовок формы")
    names = [name.strip() for name in args.columns.split(",")]
    if (any(not n.isidentifier() for n in names)
            or len(set(n.casefold() for n in names)) != len(names)):
        raise ValueError("Нужны уникальные имена колонок без пробелов и знаков препинания")
    root = ET.fromstring("""<Form version="0.1">
      <Title><Item lang="ru"/></Title><Width>600</Width><Height>360</Height>
      <Attributes><Attribute name="Данные"><Type><Pattern><PatternItem code="ValueTable"/>
      </Pattern></Type></Attribute></Attributes>
      <Pages><Page name="Основная">
        <LabelDecoration name="Заголовок"><Title><Item lang="ru"/></Title>
        <Position left="12" top="8" width="576" height="22" anchors="left right top"/>
        <TextColor>#164D78</TextColor><HorizontalAlign>0</HorizontalAlign></LabelDecoration>
        <Table name="Строки"><DataPath>Данные</DataPath>
        <Position left="12" top="38" width="576" height="310" anchors="left right top bottom"/>
        <Columns/></Table>
      </Page></Pages></Form>""")
    for title in root.findall(".//Title/Item"):
        title.text = args.title
    columns = root.find(".//Columns")
    for name in names:
        col = ET.SubElement(columns, "Column", name=name)
        ET.SubElement(ET.SubElement(col, "Title"), "Item", lang="ru").text = name
        ET.SubElement(col, "DataPath").text = name
        ET.SubElement(col, "Width").text = str(max(10, 90 // len(names)))
        ET.SubElement(ET.SubElement(ET.SubElement(col, "Type"), "Pattern"), "PatternItem", code="S")
    folder.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder.parent) as work:
        tmp = Path(work)
        write_pretty_xml(root, tmp / "Form.xml")
        build_bin(argparse.Namespace(xml=tmp / "Form.xml", out_bin=tmp / "Form.bin", asset_root=None, verify=True))
        folder.mkdir(exist_ok=True)
        for file in tmp.iterdir():
            file.rename(folder / file.name)
    print(f"Созданы {folder / 'Form.xml'} и Form.bin. Таблица Строки, колонок — {len(names)}.")


def positive(value):
    count = int(value)
    if count <= 0:
        raise argparse.ArgumentTypeError("Нужно положительное число")
    return count


def register(commands, build_bin, dump_bin):
    from .layout import lint

    parser = commands.add_parser("brief", help="Краткая сводка по файлу BIN или XML")
    parser.add_argument("source", type=Path)
    parser.add_argument("--find", default="", help="Часть имени, заголовка или пути данных")
    parser.add_argument("--limit", type=positive, default=12, help="Сколько строк показать")
    parser.set_defaults(func=brief)

    parser = commands.add_parser("edit", help="Применить список правок к копии Form.bin")
    parser.add_argument("source", type=Path)
    parser.add_argument("--set", dest="operations", action="append", required=True, metavar="ПУТЬ=ЗНАЧЕНИЕ")
    parser.add_argument("-o", "--out", required=True, type=Path)
    parser.set_defaults(func=edit)

    parser = commands.add_parser("new", help="Создать XML и Form.bin с таблицей")
    parser.add_argument("folder", type=Path)
    parser.add_argument("--title", default="Список")
    parser.add_argument("--columns", default="Код,Наименование")
    parser.set_defaults(func=new)

    parser = commands.add_parser("lint", help="Проверить размещение элементов и привязки")
    parser.add_argument("source", type=Path)
    parser.add_argument("--size", help="Дополнительный размер окна, например 1200x720")
    parser.add_argument("--limit", type=positive, default=12)
    parser.set_defaults(func=lint)

    parser = commands.add_parser("dump", help="Разобрать Form.bin в XML и ресурсы")
    parser.add_argument("bin", type=Path)
    parser.add_argument("-o", "--out", required=True, type=Path, help="Путь к XML")
    parser.set_defaults(func=dump_bin, metadata_json=None)

    parser = commands.add_parser("build", help="Собрать Form.bin с повторным разбором")
    parser.add_argument("xml", type=Path)
    parser.add_argument("-o", "--out", dest="out_bin", required=True, type=Path)
    parser.add_argument("--base", type=Path, help="Оригинал для точечной правки")
    parser.set_defaults(func=build_bin, asset_root=None, verify=True, allow_layout_loss=False)
