"""Common operations on 1C ordinary forms."""

from __future__ import annotations

import argparse
import copy
from decimal import Decimal
from pathlib import Path
import tempfile
import xml.etree.ElementTree as ET

from .special import RANGE_SLOTS
from .ordinary_properties import control_descriptor
from .ordinary_stream import control_type_from_xml_tag, get_multilang_text


def controls(root):
    """Exclude nested commands and column editor descriptors."""
    for child in root:
        if child.tag in ("Pages", "Page"):
            yield from controls(child)
        elif child.get("name") and control_type_from_xml_tag(child.tag):
            yield child
            yield from controls(child)


def load_xml(path: Path, *, records=None) -> ET.Element:
    if path.suffix.lower() == ".xml":
        root = ET.parse(path).getroot()
        if root.tag != "Form":
            raise ValueError("Expected ordinary form XML")
        return root
    from .cli import read_source
    with tempfile.TemporaryDirectory() as work:
        source = read_source(path.read_bytes(), Path(work))
        if records is not None:
            from .layout import guide_records
            records.update(guide_records(source.document))
        return source.xml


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
          f"controls {len(nodes)}, tables {len(tables)}, columns {columns}, "
          f"attributes {len(root.findall('Attributes/Attribute'))}, events {len(root.findall('.//Events/Event'))}")
    find = args.find.casefold()
    rows = []
    for node in sorted(nodes, key=lambda n: n.tag != "Table"):
        name = node.get("name")
        title = get_multilang_text(node, "Title")
        data = node.findtext("DataPath", "")
        handlers = ", ".join(e.text or "" for e in node.findall("Events/Event"))
        cols = node.findall("Columns/Column")
        descriptor = control_descriptor(control_type_from_xml_tag(node.tag))
        summary = f"{node.tag} {name}"
        if find and node.get("id"):
            summary += f" #{node.get('id')}"
        if cols:
            summary += f" [{len(cols)}]"
        if title and title != name and not cols:
            summary += " · " + short(title)
        if data:
            summary += " → " + data
        if handlers:
            summary += " · " + short(handlers)
        if not find or find in summary.casefold() or (descriptor and find in descriptor.platform_name.casefold()):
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
                parts.append(f"width {col.findtext('Width', '?')}")
                if col.findtext("Visible") in ("false", "0"):
                    parts.append("hidden")
                if col.findtext("ReadOnly") in ("true", "1"):
                    parts.append("read-only")
                line = " · ".join(parts)
                if find in line.casefold():
                    rows.append(line)
    for line in rows[:args.limit]:
        print(short(line, 160))
    if len(rows) > args.limit:
        print(f"{len(rows) - args.limit} more. Refine --find or increase --limit.")
    if not rows:
        print("No matches.")


PROPERTIES = {
    "width": "Width", "title": "Title", "visible": "Visible", "readonly": "ReadOnly",
    "ширина": "Width", "заголовок": "Title", "видимость": "Visible", "толькопросмотр": "ReadOnly",
}


def target(root, names):
    def one(items, name):
        matches = [it for it in items if it.get("name", "").casefold() == name.casefold()]
        if len(matches) != 1:
            raise ValueError(f"{name} — expected one match, found {len(matches)}")
        return matches[0]
    if names[0].startswith("#") and names[0][1:].isdigit():
        matches = [it for it in controls(root) if it.get("id") == names[0][1:]]
        if len(matches) != 1:
            raise ValueError(f"{names[0]} — expected a unique control ID")
        node = matches[0]
    else:
        node = one(controls(root), names[0])
    if len(names) == 2:
        node = one(node.findall("Columns/Column"), names[1])
    return node


def apply(root, operations):
    edits = {}
    seen = set()
    for operation in operations:
        path, sep, value = operation.partition("=")
        parts = path.split(".")
        if not sep or len(parts) not in (2, 3) or not value.strip():
            raise ValueError("Expected Control.Property=value or Table.Column.Property=value")
        prop = parts.pop()
        tag = PROPERTIES.get(prop.casefold(), prop)
        element = target(root, parts)
        allowed = {"Button", "LabelDecoration", "GroupBox", "CheckBox"}
        special = RANGE_SLOTS.get(element.tag, {})
        if element.tag == "RadioButton":
            special = {"SelectedValue": 4}
        tag = next((f for f in special if f.casefold() == prop.casefold()), tag)
        if not (tag in special or element.tag == "Column" and tag in PROPERTIES.values()
                or element.tag in allowed and tag in {"Title", "Visible"}):
            raise ValueError(f"{path} — unsupported property for edit")
        key = (tuple(name.casefold() for name in parts), tag)
        if (element, tag) in seen:
            raise ValueError(f"Duplicate property — {path}")
        seen.add((element, tag))
        field = element.find(tag)
        if field is None:
            if tag in special:
                raise ValueError(f"{path} — unsupported source profile")
            field = ET.SubElement(element, tag)
        if tag == "Title":
            # A captionless group stores an empty title as ShowTitle=false.
            if element.tag == "GroupBox" and element.findtext("ShowTitle") == "false":
                element.remove(element.find("ShowTitle"))
            item = field.find("Item[@lang='ru']")
            if item is None:
                item = ET.SubElement(field, "Item", lang="ru")
            item.text = value
        elif tag in special and tag != "ShowPercent":
            field.text = value
        elif tag == "Width":
            if not value.isdecimal() or int(value) <= 0:
                raise ValueError("Width must be a positive integer")
            field.text = str(int(value))
        else:
            flag = value.casefold()
            if flag not in {"да", "нет", "yes", "no", "true", "false", "0", "1"}:
                raise ValueError("Use true or false for a flag")
            field.text = "true" if flag in {"да", "yes", "true", "1"} else "false"
        edits[key] = path
    return edits


def verify_edits(expected, actual, edits):
    """Check the edits and the rest of the XML, including column order and events."""
    from .cli import same_xml_section
    for (names, tag), path in edits.items():
        before, after = target(expected, names), target(actual, names)
        if tag in ("Title", "SelectedValue"):
            ok = same_xml_section(before.find(tag), after.find(tag))
        elif tag == "Width":
            ok = Decimal(before.findtext(tag)) == Decimal(after.findtext(tag, "0"))
        else:
            ok = before.findtext(tag) == after.findtext(tag, "true" if tag == "Visible" else "false")
        if not ok:
            raise ValueError(f"Failed to persist {path}")
        for node in (before, after):
            if node.find(tag) is not None:
                node.remove(node.find(tag))
    if not same_xml_section(expected, actual):
        raise ValueError("Other form properties changed. Output file unchanged.")


def edit(args):
    from .cli import read_source, patched_form_stream_from_base, container_file_times_from_xml
    from .formbin import build_form_bin_container
    output = args.out
    if output.resolve() == args.source.resolve():
        raise ValueError("Use a separate output file")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as work:
        temp = Path(work)
        assets = temp / "assets"
        base = read_source(args.source.read_bytes(), assets)
        root = copy.deepcopy(base.xml)
        changes = apply(root, args.operations)
        form = patched_form_stream_from_base(root, base, assets)
        if form is None:
            raise ValueError("Could not patch the form")
        candidate = temp / "result.bin"
        candidate.write_bytes(build_form_bin_container(form, base.module, file_times=container_file_times_from_xml(root)))
        checked = read_source(candidate.read_bytes(), temp / "check")
        if checked.module != base.module:
            raise ValueError("Module changed during edit")
        verify_edits(root, checked.xml, changes)
        candidate.replace(output)
    print(f"Saved {output}. Verified properties: {len(changes)}.")


def new(args):
    from .cli import build_bin, write_pretty_xml
    folder = args.folder
    if folder.exists() and (not folder.is_dir() or any(folder.iterdir())):
        raise ValueError("Use an empty directory for a new form")
    if not args.title.strip():
        raise ValueError("Provide a form title")
    names = [name.strip() for name in args.columns.split(",")]
    if (any(not n.isidentifier() for n in names)
            or len(set(n.casefold() for n in names)) != len(names)):
        raise ValueError("Column names must be unique identifiers")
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
    print(f"Created {folder / 'Form.xml'} and Form.bin. Table columns: {len(names)}.")


def positive(value):
    count = int(value)
    if count <= 0:
        raise argparse.ArgumentTypeError("Expected a positive number")
    return count


def register(commands, build_bin, dump_bin):
    from .audit import register_audit
    from .layout import lint
    from .preview import register_preview

    parser = commands.add_parser("brief", help="Summarize a BIN or XML file")
    parser.add_argument("source", type=Path)
    parser.add_argument("--find", default="", help="Filter by name, type, title or data path")
    parser.add_argument("--limit", type=positive, default=12, help="Maximum rows to display")
    parser.set_defaults(func=brief)

    parser = commands.add_parser("edit", help="Apply edits to a copy of Form.bin")
    parser.add_argument("source", type=Path)
    parser.add_argument("--set", dest="operations", action="append", required=True, metavar="PATH=VALUE",
                        help="Set Control.Property or Table.Column.Property. Repeat to batch edits.")
    parser.add_argument("-o", "--out", required=True, type=Path)
    parser.set_defaults(func=edit)

    parser = commands.add_parser("new", help="Create XML and Form.bin with a table")
    parser.add_argument("folder", type=Path)
    parser.add_argument("--title", default="Список")
    parser.add_argument("--columns", default="Код,Наименование")
    parser.set_defaults(func=new)

    parser = commands.add_parser("lint", help="Check control layout and anchors")
    parser.add_argument("source", type=Path)
    parser.add_argument("--size", help="Additional window size, e.g. 1200x720")
    parser.add_argument("--limit", type=positive, default=12)
    parser.set_defaults(func=lint)

    parser = commands.add_parser("dump", help="Extract XML and assets from Form.bin")
    parser.add_argument("bin", type=Path)
    parser.add_argument("-o", "--out", required=True, type=Path, help="Output XML file")
    parser.set_defaults(func=dump_bin, metadata_json=None)

    parser = commands.add_parser("build", help="Build Form.bin and verify by reading it back")
    parser.add_argument("xml", type=Path)
    parser.add_argument("-o", "--out", dest="out_bin", required=True, type=Path)
    parser.add_argument("--base", type=Path, help="Original Form.bin to patch")
    parser.set_defaults(func=build_bin, asset_root=None, verify=True, allow_layout_loss=False)

    from .batch import batch
    parser = commands.add_parser("batch", help="Apply a JSON operation list to a verified copy")
    parser.add_argument("source", type=Path)
    parser.add_argument("--ops", required=True, type=Path)
    parser.add_argument("-o", "--out", required=True, type=Path)
    parser.set_defaults(func=batch)

    from .repair import repair
    parser = commands.add_parser("repair-anchors", help="Inspect missing reverse parent links")
    parser.add_argument("source", type=Path)
    parser.add_argument("-o", "--out", type=Path, help="Write verified repairs to a new file")
    parser.set_defaults(func=repair)

    from .generate import register_generate
    register_generate(commands)
    register_preview(commands)
    register_audit(commands)
