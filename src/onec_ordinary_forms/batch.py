"""Transactional structural edits to ordinary form copies."""

import copy
import json
from pathlib import Path
import tempfile
import xml.etree.ElementTree as ET

from . import cli
from .formbin import build_form_bin_container, parse_form_bin_container
from .layout import form_size, rectangle
from .ordinary_model import parse_ordinary_form_model
from .ordinary_stream import (control_stream_from_xml_with_page, panel_content_size,
                              parent_dependencies, table_column_record, type_pattern_from_xml)
from .quick import controls, target, apply, verify_edits

FIELDS = {
    "add": "name type rect title panel page anchors path",
    "remove": "name",
    "move": "name rect page",
    "add-column": "table name title width index path type",
    "move-column": "table name index",
    "remove-column": "table name",
    "set": "value",
}


def validate(op):
    if not isinstance(op, dict) or not isinstance(op.get("op"), str) or op["op"] not in FIELDS:
        raise ValueError("Unknown operation")
    unexpected = op.keys() - {"op", *FIELDS[op["op"]].split()}
    if unexpected:
        raise ValueError(f"Unknown fields: {sorted(unexpected)}")
    for key, value in op.items():
        if key == "rect":
            if not isinstance(value, list) or len(value) != 4 or any(type(v) is not int for v in value):
                raise ValueError("rect must contain four integers")
            x, y, w, h = value
            if min(x, y) < 0 or min(w, h) <= 0:
                raise ValueError("Invalid rectangle")
        elif key in ("index", "width"):
            if type(value) is not int or value < int(key == "width"):
                raise ValueError(f"Invalid {key}")
        elif not isinstance(value, str) or not value.strip():
            raise ValueError(f"Expected non-empty text for {key}")
    if op["op"] in ("add", "add-column") and not op["name"].isidentifier():
        raise ValueError("Expected an identifier for the new name")


def find_page(owner, name):
    pages = owner.findall("Pages/Page")
    matches = [(i, page) for i, page in enumerate(pages)
               if name is None or page.get("name", "").casefold() == name.casefold()]
    if len(matches) != 1:
        raise ValueError("Specify a unique page name")
    return matches[0]


def locate(root, node):
    for owner in [root, *root.iter("Panel")]:
        for index, page in enumerate(owner.findall("Pages/Page")):
            if node in page:
                return owner, index, page
    raise ValueError("Cannot determine the control page")


def next_order(page):
    # Deletions can leave holes. Counting children can reuse a surviving rank.
    orders = [int(p.get("layoutOrder")) for p in page.findall("*/Position[@layoutOrder]")]
    return max(orders, default=-1) + 1


def referenced(source, name):
    if name.casefold() in source.module.decode("utf-8-sig").casefold():
        raise ValueError(f"{name} is mentioned in the module")


def column(source, raw, table, op):
    container = cli.table_columns_container(raw)
    cols = table.findall("Columns/Column")
    if container is None or len(container) != len(cols) + 1:
        raise ValueError("Unsupported table profile")
    names = [c.get("name", "").casefold() for c in cols]
    # Existing duplicate names do not affect a unique target. Never guess which
    # duplicate to move or remove. Keep the stream position of each record.
    if names.count(op["name"].casefold()) > 1:
        raise ValueError("Ambiguous column name")
    # The physical stream order and the displayed column order are independent.
    # Preserve the physical positions of surviving records, including compact wrappers.
    ranks = [c.get("order", "") for c in cols]
    if any(not rank.isdecimal() for rank in ranks) or len(set(map(int, ranks))) != len(ranks):
        raise ValueError("Expected distinct non-negative display ranks")
    positions = sorted(range(len(cols)), key=lambda i: int(ranks[i]))
    ranks = [ranks[i] for i in positions]
    names = [names[i] for i in positions]
    physical = container[1:]
    records = [physical[i] for i in positions]
    name = op["name"]
    if op["op"] == "add-column":
        if name.casefold() in names:
            raise ValueError("Column already exists")
        kind = op.get("type", "S")
        if kind not in ("S", "N", "D", "B"):
            raise ValueError("Expected S, N, D or B")
        node = ET.Element("Column", name=name)
        ET.SubElement(ET.SubElement(node, "Title"), "Item", lang="ru").text = op.get("title", name)
        ET.SubElement(node, "DataPath").text = op.get("path", name)
        ET.SubElement(node, "Width").text = str(op.get("width", 20))
        ET.SubElement(ET.SubElement(ET.SubElement(node, "Type"), "Pattern"), "PatternItem", code=kind)
        record = table_column_record(node, len(cols))
        physical.append(record)
        ranks.append(str(int(ranks[-1]) + 1) if ranks else "0")
    else:
        if name.casefold() not in names:
            raise ValueError("Unknown column")
        index = names.index(name.casefold())
        if op["op"] == "remove-column":
            referenced(source, name)
            if cols[positions[index]].find("Events/Event") is not None:
                raise ValueError("Column has events")
            physical.pop(positions[index])
            ranks.pop()
        names.pop(index)
        record = records.pop(index)
    if op["op"] != "remove-column":
        index = op.get("index", len(records)) if op["op"] == "add-column" else op["index"]
        if index > len(records):
            raise ValueError("Column index outside table")
        records.insert(index, record)
        names.insert(index, name.casefold())
    for i, item in enumerate(records):
        body = cli.table_column_body(item)
        if body is None:
            raise ValueError("Unknown column encoding")
        body[5] = ranks[i]
    container[:] = [str(len(physical)), *physical]
    return list(zip(names, ranks))


def update_dependencies(info, record, remove):
    decoded = cli.six_dependency_groups(info) if isinstance(info, list) else None
    if decoded and info[1] in ("25", "26"):
        groups, cursor = decoded
    elif isinstance(info, list) and len(info) > 8 and info[1] in ("18", "20", "21"):
        # Compact owners have a shorter style header. Only rewrite the four
        # edge lists, leaving the trailing two zeros and style data untouched.
        groups, cursor = [], 2
        for _ in range(4):
            if cursor >= len(info) or not str(info[cursor]).isdigit():
                raise ValueError("Invalid compact dependency count")
            count = int(info[cursor])
            group = info[cursor+1:cursor+1+count]
            if len(group) != count or any(not isinstance(v, list) or len(v) != 3 or v[0] != "0" for v in group):
                raise ValueError("Invalid compact dependency group")
            groups.append(group)
            cursor += 1 + count
        if (cursor + 2 >= len(info) or info[cursor:cursor+2] != ["0", "0"]
                or not isinstance(info[cursor+2], list) or info[cursor+2][:1] != ["3"]):
            raise ValueError("Unknown compact dependency tail")
    else:
        raise ValueError("Unsupported parent dependency profile")
    if remove:
        for group in groups:
            group[:] = [entry for entry in group if entry[1] != record[1]]
    else:
        additions = parent_dependencies([record])
        offset = 0
        for group in groups:
            count = int(additions[offset])
            group.extend(additions[offset + 1:offset + 1 + count])
            offset += count + 1
    info[2:cursor] = [item for group in groups for item in (str(len(group)), *group)]


def move_record(raw, rect, page, order):
    geom = cli.control_geometry_record(raw)
    if geom is None or geom[0] != "8" or len(geom) < 12:
        raise ValueError("Unsupported control geometry")
    x, y, w, h = rect
    old = list(map(int, geom[1:5]))
    new = [x, y, x + w, y + h]
    deltas = [new[i] - old[i] for i in (1, 3, 0, 2)]
    for i, binding in enumerate(geom[6:12]):
        if binding == "0":
            continue
        if not isinstance(binding, list) or len(binding) != 3 or binding[0] != "0":
            raise ValueError("Unsupported binding")
        for a in binding[1:]:
            if not isinstance(a, list) or len(a) != 4 or a[0] != "2":
                raise ValueError("Unsupported anchor")
            if a[1] == "-1":
                continue
            if i >= 4 or a[2] not in ("0", "1", "2", "3") or a[1] not in ("0", raw[1]):
                raise ValueError("Moving this control requires resolving sibling or center anchors")
            change = deltas[i] - (deltas[int(a[2])] if a[1] == raw[1] else 0)
            a[3] = str(int(a[3]) + change)
    geom[1:5] = list(map(str, new))
    if page is not None:
        if len(geom) != 23 or geom[12:18] != ["0"] * 6 or geom[-5] != geom[-2] or geom[-2] != geom[-1]:
            raise ValueError("Unsupported page placement profile")
        geom[-5:] = [str(page), str(order), str(order + 1), str(page), str(page)]


def next_control_id(source, raw, owner_info):
    """Do not turn stale dependency records into live references to a new control."""
    root = source.xml
    ident = max([int(root.findtext("SerializationCounter", "1")), *map(int, raw)]) + 1
    reserved = {n.get("targetId") for n in root.iter() if n.get("targetId")}
    reserved.update(cli.form_link_map_from_form_root(source.document))
    for row in owner_info or ():
        if isinstance(row, list) and len(row) == 3 and row[0] == "0" and isinstance(row[1], str):
            reserved.add(row[1])
    while str(ident) in reserved:
        ident += 1
    return ident


def structural(source, op):
    root, document = source.xml, source.document
    records = parse_ordinary_form_model(document).flatten()
    raw = {c.object_id: c.raw for c in records}
    if len(raw) != len(records) or any(not key.isdigit() for key in raw):
        raise ValueError("Non-unique or invalid control IDs")
    name, action = op["name"], op["op"]
    if action.endswith("-column"):
        table = target(root, [op["table"]])
        if table.tag != "Table":
            raise ValueError("Expected a table")
        return column(source, raw[table.get("id")], table, op)
    if action == "add":
        if any(n.get("name", "").casefold() == name.casefold() for n in controls(root)):
            raise ValueError("Control already exists")
        owner = target(root, [op["panel"]]) if "panel" in op else root
        if owner is not root and owner.tag != "Panel":
            raise ValueError("Expected a panel")
        page_index, page = find_page(owner, op.get("page"))
    else:
        node = target(root, [name])
        ident = node.get("id")
        record = raw[ident]
        owner, page_index, page = locate(root, node)
        if any(a.get("targetId") == ident for n in controls(root) if n is not node
               for a in n.findall("Position/Bindings//*")):
            raise ValueError("Another control depends on this control")
        if action == "move":
            destination = None
            if "page" in op:
                if owner is root:
                    raise ValueError("Moving across root pages is unsupported")
                destination, page = find_page(owner, op["page"])
                if destination == page_index:
                    destination = None
            if node.tag == "Panel":
                old = rectangle(node.find("Position"))
                if op["rect"][2:] != [old[2] - old[0], old[3] - old[1]]:
                    raise ValueError("Panel resizing requires updating child anchors")
            move_record(record, op["rect"], destination, next_order(page))
            return
        referenced(source, node.get("name"))
        if (node.tag not in ("LabelDecoration", "GroupBox", "Button", "CheckBox")
                or node.find("Events/Event") is not None or node.find("Action") is not None
                or node.findtext("DataPath") not in (None, node.get("name")) or node.get("dataLinkKind")
                or ident in cli.form_link_map_from_form_root(document)
                or node.find(".//*[@target='element']") is not None or record[-1] != ["0"]
                or any(n.get("actionSource") == node.get("name") for n in controls(root))):
            raise ValueError("Only unbound leaf controls without dependencies can be removed")
    if owner is root:
        info = cli.form_root_panel_info(document[1])
        table = document[1][2][2]
        size = tuple(map(str, form_size(root)))
    else:
        panel = raw[owner.get("id")]
        info, table = panel[2][1], panel[-1]
        size = None
        if action == "add":
            if {"right", "bottom"}.intersection(op.get("anchors", "left top").split()):
                size = panel_content_size(owner)
            else:
                # Near-edge offsets do not depend on the tab strip's thickness.
                x, y, x2, y2 = rectangle(owner.find("Position"))
                size = (str(x2 - x), str(y2 - y))
    if not isinstance(table, list) or not table or table[0] != str(len(table) - 1):
        raise ValueError("Unsupported child table")
    if action == "remove":
        if not any(r is record for r in table[1:]):
            raise ValueError("Parent record mismatch")
        update_dependencies(info, record, True)
        table.remove(record)
    else:
        if op["type"] not in ("LabelDecoration", "GroupBox", "Button", "CheckBox", "InputField"):
            raise ValueError("Unsupported new control type")
        if op.get("path") != name and any(a.get("name", "").casefold() == name.casefold() for a in root.findall("Attributes/Attribute")):
            raise ValueError("Name collides with an attribute")
        ident = next_control_id(source, raw, info)
        node = ET.Element(op["type"], name=name, id=str(ident))
        patterns, slots = {}, {}
        if op["type"] == "InputField":
            if "title" in op:
                raise ValueError("Use a separate label for an input field")
            path = op["path"]
            attrs = [a for a in root.findall("Attributes/Attribute") if a.get("name") == path]
            slot = cli.attribute_slots_from_form_root(document).get(path)
            if len(attrs) != 1 or not slot or not slot.isdigit():
                raise ValueError("Expected an existing form attribute")
            pattern = type_pattern_from_xml(attrs[0])
            if len(pattern) != 1 or cli.clean_token(pattern[0]) not in ("S", "N", "D", "B"):
                raise ValueError("Expected a single primitive attribute type")
            patterns[path], slots[path] = pattern, slot
            ET.SubElement(node, "DataPath").text = path
            links = document[2][3]
            if not isinstance(links, list) or not links or links[0] != str(len(links) - 1):
                raise ValueError("Unsupported attribute links")
            links.append([str(ident), ["1", [slot]]])
            links[0] = str(len(links) - 1)
        else:
            if "path" in op:
                raise ValueError("Only input fields accept an attribute path")
            ET.SubElement(ET.SubElement(node, "Title"), "Item", lang="ru").text = op.get("title", name)
        x, y, w, h = op["rect"]
        ET.SubElement(node, "Position", left=str(x), top=str(y), width=str(w), height=str(h),
                      anchors=op.get("anchors", "left top"))
        order = next_order(page)
        record = control_stream_from_xml_with_page(node, None, patterns, slots, {}, page_index, order, size)
        update_dependencies(info, record, False)
        table.append(record)
        if document[1][0] == "18":
            document[1][10] = str(ident)
    table[0] = str(len(table) - 1)


def verify_structure(previous, checked, op, expected):
    root, action, name = checked.xml, op["op"], op["name"]
    if action.endswith("-column"):
        table = target(root, [op["table"]])
        cols = sorted(table.findall("Columns/Column"), key=lambda c: int(c.get("order")))
        if [(c.get("name", "").casefold(), c.get("order")) for c in cols] != expected:
            raise ValueError("Column names or order changed unexpectedly")
        if action == "add-column":
            col = target(root, [op["table"], name])
            pattern = col.find("Type/Pattern/PatternItem")
            if (pattern is None or pattern.get("code") != op.get("type", "S")
                    or col.findtext("Width") != str(op.get("width", 20))
                    or col.findtext("DataPath") != op.get("path", name)
                    or cli.get_multilang_text(col, "Title") != op.get("title", name)):
                raise ValueError("Column values changed unexpectedly")
        return
    if action == "remove":
        ident = target(previous.xml, [name]).get("id")
        if any(c.get("id") == ident for c in controls(root)):
            raise ValueError("Removed control still present")
        return
    node = target(root, [name])
    owner, _, page = locate(root, node)
    if "page" in op and page.get("name", "").casefold() != op["page"].casefold():
        raise ValueError("Unexpected destination page")
    if action == "add":
        if node.tag == "InputField":
            if node.findtext("DataPath") != op["path"] or node.get("dataLinkKind") != "1":
                raise ValueError("Input data link not preserved")
        elif cli.get_multilang_text(node, "Title") != op.get("title", name):
            raise ValueError("Control title changed")
        if (node.tag != op["type"]
                or ("panel" in op and target(root, [op["panel"]]) is not owner)):
            raise ValueError("Added control did not survive the round trip")
    x, y, w, h = op["rect"]
    if rectangle(node.find("Position")) != (x, y, x + w, y + h):
        raise ValueError("Unexpected rectangle")


def unique_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f"Duplicate JSON key: {key}")
        result[key] = value
    return result


def batch(args):
    if args.out.resolve() in (args.source.resolve(), args.ops.resolve()):
        raise ValueError("Use a separate output file")
    operations = json.loads(args.ops.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_keys)
    if not isinstance(operations, list) or not operations:
        raise ValueError("Expected a non-empty JSON array")
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.out.parent) as temp:
        folder = Path(temp)
        assets = folder / "0"
        source = cli.read_source(args.source.read_bytes(), assets)
        source.ensure_editable()
        times = {f.name: (f.created, f.modified) for f in parse_form_bin_container(source.binary).files}
        for index, op in enumerate(operations, 1):
            try:
                validate(op)
                if op["op"] == "set":
                    root = copy.deepcopy(source.xml)
                    edits = apply(root, [op["value"]])
                    form = cli.patched_form_stream_from_base(root, source, assets)
                    if form is None:
                        raise ValueError("No safe patch available")
                else:
                    expected = structural(source, op)
                    form = cli.serialize_source(source)
                binary = build_form_bin_container(form, source.module, file_times=times)
                assets = folder / str(index)
                checked = cli.read_source(binary, assets)
                if (checked.document != source.document or checked.module != source.module
                        or checked.trailing != source.trailing):
                    raise ValueError("Stream, module or trailing data changed")
                if op["op"] == "set":
                    verify_edits(root, copy.deepcopy(checked.xml), edits)
                else:
                    verify_structure(source, checked, op, expected)
                source = checked
            except (KeyError, IndexError, TypeError, ValueError) as exc:
                raise ValueError(f"Operation {index}: {exc}") from exc
        model = folder / "result.xml"
        cli.write_pretty_xml(source.xml, model)
        cli.validate_xml_file(model)
        candidate = folder / "result.bin"
        candidate.write_bytes(source.binary)
        candidate.replace(args.out)
    print(f"Verified {len(operations)} operations. Saved {args.out}")
