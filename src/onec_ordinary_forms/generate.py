"""Generate a new ordinary form from a compact specification or Designer XML."""

from argparse import Namespace
import json
import math
from pathlib import Path
import tempfile
import unicodedata
import xml.etree.ElementTree as ET

from .blueprint import OBJECTS, from_metadata, read_spec, title
from .layout import form_size, inspect_layout
from .ordinary_model import parse_ordinary_form_model
from .ordinary_stream import auto_assign_missing_ids, reference_input_record, type_pattern_from_xml

PAD, GAP, ROW = 12, 8, 22
PAGE_ROWS = 10
BAR = 25
EXECUTE_HANDLER = "КнопкаВыполнитьНажатие"
EXECUTE_MODULE = (
    f"\r\nПроцедура {EXECUTE_HANDLER}(Кнопка)\r\n"
    "\t// Вставить содержимое обработчика.\r\n"
    "КонецПроцедуры\r\n"
).encode("utf-8-sig")
STRETCH = "left right top bottom"


def measure(value):
    """Approximate caption width in form units, including space for the text inset."""
    units = sum(2 if unicodedata.east_asian_width(c) in ("W", "F") else 1
                for c in value if not unicodedata.combining(c))
    return 12 + 7 * units


def localized(node, value):
    ET.SubElement(ET.SubElement(node, "Title"), "Item", lang="ru").text = value


def pattern(node, code, tag="Type"):
    attrs = {"code": code} if code in ("S", "N", "D", "B", "ValueTable") else {"code": "#", "uuid": code}
    ET.SubElement(ET.SubElement(ET.SubElement(node, tag), "Pattern"), "PatternItem", **attrs)


def position(node, x, y, width, height, anchors):
    ET.SubElement(node, "Position", left=str(x), top=str(y), width=str(width),
                  height=str(height), anchors=anchors)


def field_width(field):
    if field.kind == "B":
        return measure(field.title) + 24
    return measure(field.title) + GAP + {"N": 100, "D": 145}.get(field.kind, 160)


def compose(plan, width=None, height=None):
    """Lay out a field grid, a stretching table region and a bottom action row."""
    names = {f.name.casefold() for f in [*plan.fields, *plan.tables, *plan.buttons]}

    def fresh(stem):
        candidate = stem
        i = 1
        while candidate.casefold() in names:
            i += 1
            candidate = stem + str(i)
        names.add(candidate.casefold())
        return candidate

    buttons = [(b, max(88, measure(b.title) + 16)) for b in plan.buttons]
    footer = sum(w + GAP for _, w in buttons) - GAP if buttons else 0
    # All labels in a column share a width. Reserve room for the widest editor too.
    regular = [f for f in plan.fields if f.kind != "B"]
    cell = max((measure(f.title) for f in regular), default=0) + max(
        (field_width(f) - measure(f.title) for f in regular), default=0)
    cell = max(cell, max((field_width(f) for f in plan.fields if f.kind == "B"), default=0))
    has_tabs = len(plan.tables) > 1
    tab_width = sum(measure(t.title) + 12 for t in plan.tables) if has_tabs else 0
    minimum = max(300, cell + 14, footer, measure(plan.title), tab_width) + 2 * PAD
    table_width = max((sum(max(66, measure(c.title) + 10) for c in t.columns)
                       for t in plan.tables), default=0)
    preferred = max(560, min(table_width + 40, 1000), 2 * cell + GAP + 2 * PAD + 14 if len(plan.fields) >= 6 else 0)
    width = width if width is not None else max(minimum, preferred)
    if width < minimum:
        raise ValueError(f"Width must be at least {minimum} for these captions and buttons")
    inner = width - 2 * PAD
    cols = 2 if len(plan.fields) >= 6 and inner >= 2 * cell + GAP + 14 else 1
    rows = math.ceil(len(plan.fields) / cols)
    paged = rows > PAGE_ROWS
    grid_width = inner - 14 if paged else inner
    cell_width = (grid_width - GAP * (cols - 1)) // cols
    field_top = BAR + PAD + ROW + GAP
    field_height = min(rows, PAGE_ROWS) * (ROW + GAP) + (32 if paged else 0)
    table_top = field_top + field_height
    bottom = PAD + (26 + GAP if buttons else BAR)
    fixed = table_top + bottom
    min_height = fixed + (130 if plan.tables else -GAP)
    height = height if height is not None else max(min_height, fixed + (240 if plan.tables else 0))
    if height < min_height:
        raise ValueError(f"Height must be at least {min_height} for this layout")

    root = ET.Element("Form", version="0.1")
    localized(root, plan.title)
    ET.SubElement(root, "Width").text = str(width)
    ET.SubElement(root, "Height").text = str(height)
    if plan.owner:
        owner_name, profile_id = OBJECTS[plan.owner]
        if owner_name.casefold() in names:
            raise ValueError("A field name collides with the main attribute")
        profile = ET.SubElement(root, "SerializationProfile")
        ET.SubElement(profile, "FormObject", uuid=profile_id, kind="1",
                      stateKind="4" if plan.owner == "Document" else "2",
                      stateMode="1" if plan.kind == "group" else "0", stateFlag="0")
    attrs = ET.SubElement(root, "Attributes")
    if plan.owner:
        main = ET.SubElement(attrs, "Attribute", name=owner_name, slot="1", controlData="false")
        pattern(main, plan.owner_type)
    page = ET.SubElement(ET.SubElement(root, "Pages"), "Page", name="Main")
    def bar(parent, name, x, y, span, source=None, bottom=False):
        node = ET.SubElement(parent, "CommandBar", name=fresh(name))
        if source:
            node.set("actionSource", source)
        elif bottom:
            ET.SubElement(node, "ButtonAlignment").text = "right"
            group = ET.SubElement(ET.SubElement(ET.SubElement(node, "Buttons", rootKind="3"), "Groups"), "Group",
                                  uuid="b78f2e80-ec68-11d4-9dcf-0050bae2bc79")
            execute = ET.SubElement(group, "Button", name="ОсновныеДействияФормыВыполнить")
            localized(execute, "Выполнить")
            ET.SubElement(execute, "Action", handler=EXECUTE_HANDLER)
            ET.SubElement(group, "Button", name="Разделитель", kind="2", hasAction="0")
            close = ET.SubElement(group, "Button", name="ОсновныеДействияФормыЗакрыть", standardCommand="Закрыть")
            localized(close, "Закрыть")
        position(node, x, y, span, BAR, "left right bottom" if bottom else "left right top")
        ET.SubElement(node, "Autofill").text = "false" if bottom else "true"

    bar(page, "КоманднаяПанель1", 0, 0, width)
    heading = ET.SubElement(page, "LabelDecoration", name=fresh("Heading"))
    localized(heading, plan.title)
    position(heading, PAD, BAR + PAD, inner, ROW, "left right top")
    ET.SubElement(heading, "TextColor").text = "#164D78"

    def bind(node, field, code):
        if plan.owner:
            node.attrib.update(dataLinkKind="2", dataLinkSlot="1", dataLinkUuid=field.uuid)
            ET.SubElement(node, "DataPath").text = owner_name
            if node.tag != "CheckBox":
                pattern(node, code, "ValueType")
        else:
            attr = ET.SubElement(attrs, "Attribute", name=field.name)
            pattern(attr, code)
            ET.SubElement(node, "DataPath").text = field.name

    field_page = page
    if paged:
        panel = ET.SubElement(page, "Panel", name=fresh("Fields"))
        position(panel, PAD, field_top, inner, field_height - GAP, "left top right")
        field_pages = ET.SubElement(panel, "Pages")
    labels = [max((measure(f.title) for f in plan.fields[k::cols] if f.kind != "B"), default=0)
              for k in range(cols)]
    for i, field in enumerate(plan.fields):
        row, col = divmod(i, cols)
        if paged and row % PAGE_ROWS == 0 and col == 0:
            field_page = ET.SubElement(field_pages, "Page", name=f"Fields{row // PAGE_ROWS + 1}")
            localized(field_page, f"{i + 1}–{min(i + PAGE_ROWS * cols, len(plan.fields))}")
        x = (6 if paged else PAD) + col * (cell_width + GAP)
        y = (6 if paged else field_top) + (row % PAGE_ROWS) * (ROW + GAP)
        span = grid_width - col * (cell_width + GAP) if col == cols - 1 else cell_width
        anchors = "left right top" if col == cols - 1 else "left top"
        if field.kind == "B":
            control = ET.SubElement(field_page, "CheckBox", name=field.name)
            localized(control, field.title)
        else:
            label = ET.SubElement(field_page, "LabelDecoration", name=fresh("Label_" + field.name))
            localized(label, field.title)
            position(label, x, y, labels[col], ROW, "left top")
            control = ET.SubElement(field_page, "InputField", name=field.name)
            x += labels[col] + GAP
            span -= labels[col] + GAP
        bind(control, field, field.kind)
        if field.kind not in ("S", "N", "B"):
            ET.SubElement(control, "ChoiceButton").text = "true"
            if field.kind != "D":
                ET.SubElement(control, "DataBindingMode").text = "8585207b"
        position(control, x, y, span, ROW, anchors)

    if has_tabs:
        panel = ET.SubElement(page, "Panel", name=fresh("Sections"))
        position(panel, PAD, table_top, inner, height - fixed, STRETCH)
        tabs = ET.SubElement(panel, "Pages")
    for section in plan.tables:
        parent = page
        if has_tabs:
            parent = ET.SubElement(tabs, "Page", name=section.name)
            localized(parent, section.title)
        x, y, span = (6, 6, inner - 14) if has_tabs else (PAD, table_top, inner)
        bar(parent, "КоманднаяПанель" + section.name, x, y, span, section.name)
        table = ET.SubElement(parent, "Table", name=section.name)
        bind(table, section, section.type_id or "ValueTable")
        if plan.owner:
            ET.SubElement(table, "DataSource", guid="51d1e122-c0f3-496f-901e-806df8206ba9",
                          raw='[["2","1",["0","1"]]]')
        position(table, x, y + BAR, span, height - fixed - BAR - (32 if has_tabs else 0), STRETCH)
        if plan.kind in ("list", "choice"):
            ET.SubElement(table, "ReadOnly").text = "true"
            ET.SubElement(table, "SelectionMode").text = "single" if plan.kind == "choice" else "multiple"
        columns = ET.SubElement(table, "Columns")
        for field in section.columns:
            col = ET.SubElement(columns, "Column", name=field.name)
            if plan.owner:
                col.attrib.update(uuid=field.uuid, recordKind="1")
            localized(col, field.title)
            ET.SubElement(col, "DataPath").text = field.name
            preferred_width = {"B": 6, "D": 18, "N": 12}.get(field.kind, 24)
            ET.SubElement(col, "Width").text = str(max(preferred_width, math.ceil(measure(field.title) / 7)))
            if field.kind == "B":
                ET.SubElement(col, "EditorControl").text = "CheckBox"
            pattern(col, field.kind)
    if not buttons:
        bar(page, "ОсновныеДействияФормы", 0, height - BAR, width, bottom=True)
    x = width - PAD - footer
    for button, w in buttons:
        control = ET.SubElement(page, "Button", name=button.name)
        localized(control, button.title)
        position(control, x, height - PAD - 26, w, 26, "right bottom")
        x += w + GAP
    auto_assign_missing_ids(root)
    return root


def verify_model(root, source):
    """Verify typed attributes and links in addition to the normal builder checks."""
    from .cli import form_link_map_from_form_root, get_multilang_text
    from .quick import controls
    nodes = {n.get("id"): n for n in controls(source.xml)}
    raw = {n.object_id: n for n in parse_ordinary_form_model(source.document).flatten()}
    links = form_link_map_from_form_root(source.document)
    profile = root.find("SerializationProfile/FormObject")
    if profile is not None:
        obj = source.document[3]
        if (obj[:2] != [profile.get("uuid"), "1"] or len(obj) < 3 or obj[2][0] != profile.get("stateKind")
                or (obj[2][0] == "2" and obj[2][1] != profile.get("stateMode"))):
            raise ValueError("Object profile changed")
    slots = {}
    saved = {n.get("name"): n for n in source.xml.findall("Attributes/Attribute")}
    for attr in root.findall("Attributes/Attribute"):
        name = attr.get("name")
        slots[name] = attr.get("slot")
        if (name not in saved or saved[name].get("slot") != slots[name]
                or type_pattern_from_xml(attr) != type_pattern_from_xml(saved[name])):
            raise ValueError(f"Attribute type mismatch: {name}")
    for node in controls(root):
        ident, name = node.get("id"), node.get("name")
        actual = nodes.get(ident)
        if actual is None or actual.get("name") != name or actual.tag != node.tag:
            raise ValueError(f"Control identity mismatch: {name}")
        if node.find("Title") is not None and get_multilang_text(node, "Title") != get_multilang_text(actual, "Title"):
            raise ValueError(f"Caption mismatch: {name}")
        if node.tag == "CommandBar":
            if (node.get("actionSource") != actual.get("actionSource")
                    or node.findtext("Autofill") != actual.findtext("Autofill")):
                raise ValueError(f"Command bar source mismatch: {name}")
        if node.tag == "Panel":
            def tabs(panel):
                return [(p.get("name"), get_multilang_text(p, "Title")) for p in panel.findall("Pages/Page")]
            if tabs(node) != tabs(actual):
                raise ValueError(f"Tab order or captions changed: {name}")
        path = node.findtext("DataPath")
        if not path:
            continue
        link = links.get(ident, {})
        if (link.get("slot") != slots[path] or link.get("kind") != node.get("dataLinkKind", "1")
                or link.get("uuid", "") != node.get("dataLinkUuid", "")):
            raise ValueError(f"Binding mismatch: {name}")
        if node.tag in ("Table", "InputField"):
            expected = type_pattern_from_xml(node, "ValueType") or type_pattern_from_xml(saved[path])
            if raw[ident].raw[2][1] != ['"Pattern"', expected]:
                raise ValueError(f"Control type mismatch: {name}")
        if (node.findtext("DataBindingMode") == "8585207b"
                and (raw[ident].raw[2][3] != reference_input_record()
                     or actual.findtext("DataBindingMode") != "8585207b")):
            raise ValueError(f"Reference selector mismatch: {name}")
        if node.find("SelectionMode") is not None and (
                actual.findtext("SelectionMode", "single") != node.findtext("SelectionMode")
                or actual.findtext("ReadOnly") != "true"):
            raise ValueError(f"List settings changed: {name}")
        ds = node.find("DataSource")
        if ds is not None and raw[ident].raw[2][3][0] != ds.get("guid"):
            raise ValueError(f"Table source mismatch: {name}")
        for col, result in zip(node.findall("Columns/Column"), actual.findall("Columns/Column"), strict=True):
            if (col.get("uuid") != result.get("uuid") or type_pattern_from_xml(col) != type_pattern_from_xml(result)):
                raise ValueError(f"Column mismatch: {name}.{col.get('name')}")


def generate(args):
    from .cli import build_bin, read_source, write_pretty_xml
    folder = args.folder
    if folder.exists():
        raise ValueError("Choose a new directory for the generated form")
    omissions = []
    if args.spec:
        if args.skip_unsupported or args.bind or args.fields is not None or args.section or args.kind != "object":
            raise ValueError("Metadata options require --metadata")
        plan = read_spec(args.spec)
    else:
        plan = from_metadata(args.metadata, args.kind, args.fields, args.section, args.bind,
                             omissions if args.skip_unsupported else None)
    if args.title is not None:
        plan.title = title(args.title)
    root = compose(plan, args.width, args.height)
    folder.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=folder.parent) as temp:
        output = Path(temp) / "form"
        output.mkdir()
        xml, binary = output / "Form.xml", output / "Form.bin"
        write_pretty_xml(root, xml)
        if not plan.buttons:
            assets = xml.with_suffix("")
            assets.mkdir()
            (assets / "Module.bsl").write_bytes(EXECUTE_MODULE)
        build_bin(Namespace(xml=xml, out_bin=binary, asset_root=None, verify=True))
        source = read_source(binary.read_bytes(), Path(temp) / "check")
        verify_model(root, source)
        size = form_size(root)
        for model in (root, source.xml):
            problems, _ = inspect_layout(model, (size[0] + 240, size[1] + 160))
            if problems:
                raise ValueError(problems[0])
        if omissions:
            (output / "omissions.json").write_text(json.dumps(omissions, ensure_ascii=False, indent=2), encoding="utf-8")
        output.rename(folder)
    if omissions:
        print(f"Skipped {len(omissions)} entries. See {folder / 'omissions.json'}")
    mode = "Object links (experimental)" if plan.owner else "Local form attributes"
    print(f"{mode}. {len(plan.fields)} fields, {len(plan.tables)} tables, {size[0]}x{size[1]}. Saved {folder}")


def register_generate(commands):
    from .quick import positive
    parser = commands.add_parser("generate", help="Auto-layout a new form from JSON or Designer XML")
    parser.add_argument("folder", type=Path)
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument("--spec", type=Path)
    group.add_argument("--metadata", type=Path)
    parser.add_argument("--kind", choices=("object", "group", "list", "choice", "record"), default="object")
    parser.add_argument("--fields", help="Comma-separated field names, or - for none")
    parser.add_argument("--section", action="append", help="Section[:Column,Column], repeatable")
    parser.add_argument("--bind", action="store_true", help="Experimental catalog or document object links")
    parser.add_argument("--skip-unsupported", action="store_true", help="Report unsupported types in omissions.json")
    parser.add_argument("--title")
    parser.add_argument("--width", type=positive)
    parser.add_argument("--height", type=positive)
    parser.set_defaults(func=generate)
