"""Native SVG geometry shared by file export and the offline inspector."""

from collections import Counter
import copy
import re
import xml.etree.ElementTree as ET

from .layout import SIDES, anchor_sides, form_size, layout, page_controls, rectangle
from .ordinary_stream import get_multilang_text, panel_pages_representation_code
from .preview import bar_labels, input_defaults, picture, right_bar

PROBE = 8192


def sub(parent, tag, **attrs):
    return ET.SubElement(parent, tag, {k.replace("_", "-"): str(v) for k, v in attrs.items()})


def text(parent, value, x=5, y=15, color="#263342", **attrs):
    sub(parent, "text", x=x, y=y, fill=color, **attrs).text = value


def caption(node):
    return get_multilang_text(node, "Title") or node.get("name") or node.tag


def color(node, tag, default):
    value = node.findtext(tag, "")
    return value if re.fullmatch("#[0-9a-fA-F]{6}", value) else default


def columns(node):
    items = node.findall("Columns/Column")
    if all(c.get("order", "").isdigit() for c in items):
        items.sort(key=lambda c: int(c.get("order")))
    return items


def paint(svg, node, assets, defaults):
    tag = node.tag
    field = tag in ("InputField", "ChoiceField", "TextDocumentField", "ListBox")
    fill = "#fff" if field or tag == "Table" else "#efefe8"
    stroke = "#9ca5a9"
    if tag in ("LabelDecoration", "RadioButton", "CheckBox", "PictureDecoration"):
        fill = stroke = "transparent"
    elif tag == "GroupBox":
        fill = "none"
    elif tag == "Splitter":
        fill = "#b5babc"
    sub(svg, "rect", width="100%", height="100%", fill=color(node, "BackColor", fill),
        stroke=stroke, rx=3 if tag == "Button" else 0)
    ink = color(node, "TextColor", "#202933")
    if tag == "Panel" or tag == "Splitter":
        return
    if tag == "Table":
        sub(svg, "rect", width="100%", height="100%", fill="#fff")
        sub(svg, "rect", width="100%", height=21, fill="url(#rows)")
        visible = [c for c in columns(node) if c.findtext("Visible") not in ("0", "false")]
        widths = []
        for col in visible:
            try:
                widths.append(max(1, min(10000, float(col.findtext("Width", "10")))))
            except ValueError:
                widths.append(10)
        left, total = 0, sum(widths)
        for col, width in zip(visible, widths):
            x = f"{100 * left / total:.6f}%"
            sub(svg, "line", x1=x, x2=x, y1=0, y2=22, stroke="#d0d6d8")
            head = sub(svg, "svg", x=x, width=f"{100 * width / total:.6f}%", height=22, overflow="hidden")
            text(head, caption(col), color=ink)
            left += width
        return
    if tag == "PictureDecoration":
        match = re.search(r' src="(data:image/[^"]+)"', picture(node, assets))
        if match:
            sub(svg, "image", href=match[1], width="100%", height="100%")
            return
    if tag == "CommandBar":
        value = "     ".join(bar_labels(node)) or caption(node)
        if right_bar(node):
            text(svg, value, "100%", "50%", dx=-6, text_anchor="end", dominant_baseline="central")
            return
    elif tag == "InputField":
        value, icon = defaults[node]
        if value == "0" and not icon:
            text(svg, value, "100%", "50%", dx=-4, text_anchor="end", dominant_baseline="central")
            return
        if icon:
            text(svg, icon, "100%", "50%", dx=-4, text_anchor="end", dominant_baseline="central")
    elif field:
        value = node.findtext("DataPath", "")
        ink = "#687682"
        if tag in ("ChoiceField", "InputField"):
            text(svg, "▾" if tag == "ChoiceField" else "…", "100%", "50%", dx=-6,
                 text_anchor="end", dominant_baseline="central")
    else:
        value = {"RadioButton": "○ ", "CheckBox": "☐ ", "PictureDecoration": "▧ "}.get(tag, "") + caption(node)
    if tag == "GroupBox":
        text(svg, value, color=ink)
    else:
        button = tag == "Button"
        text(svg, value, "50%" if button else 4, "50%", ink,
             text_anchor="middle" if button else "start", dominant_baseline="central")


def connections(node):
    pos = node.find("Position")
    if "anchors" in pos.attrib:
        try:
            return [(e, "parent", side) for e, side in zip(SIDES, anchor_sides(pos))]
        except ValueError:
            return []
    result = []
    for binding in pos.findall("Bindings/Binding"):
        edge = binding.get("coordinate")
        if edge not in SIDES:
            continue
        for anchor in binding:
            kind, side = anchor.get("target"), anchor.get("side")
            if kind in ("element", "self", "parent") and side in (*SIDES, "width", "height"):
                dest = anchor.get("targetId") if kind == "element" else kind
                result.append((edge, dest, side))
    return result


def describe(node):
    props = {}
    if node.tag == "CommandBar":
        props["ActionSource"] = node.get("actionSource", "Форма")
    if node.get("id"):
        props["ID"] = node.get("id")
    for child in node:
        if child.tag in ("Pages", "Position", "SerializationProfile", "State", "ValueDescriptor"):
            continue
        if child.tag == "Events":
            for event in child.findall("Event"):
                props["Event · " + event.get("name", "")] = event.text or ""
        elif child.tag == "Columns":
            for i, col in enumerate(columns(node), 1):
                flags = []
                if col.findtext("Visible") in ("false", "0"):
                    flags.append("hidden")
                if col.findtext("ReadOnly") in ("true", "1"):
                    flags.append("read-only")
                if col.findtext("DataPath") and col.findtext("DataPath") != col.get("name"):
                    flags.append(col.findtext("DataPath"))
                props[f"Column {i} · " + col.get("name", "")] = " · ".join(
                    [caption(col), col.findtext("Width", "?"), *flags])
        elif child.tag == "Picture":
            props["Picture"] = child.get("file", "Embedded")
        elif child.tag == "Buttons":
            props["Commands"] = ", ".join(caption(b) for b in child.findall(".//Button"))
        elif not len(child) or child.find("Item") is not None:
            value = get_multilang_text(node, child.tag) if len(child) else child.text
            if value:
                props[child.tag] = value[:240]
    return props


def identity(node, counts):
    name = node.get("name", "").casefold()
    return name if name and counts[name] == 1 else f"{name}#{node.get('id', '')}"


def draw(root, size=None, assets=None, records=None, *, interactive=False):
    """Render a snapshot. Only the interactive variant carries inspector metadata."""
    original = form_size(root)
    width, height = size or original
    if min(*original, width, height) <= 0:
        raise ValueError("Preview requires positive form dimensions")
    root = copy.deepcopy(root) if interactive else root
    hidden = set()
    for node in root.iter():
        if node.find("Position") is not None and node.findtext("Visible") in ("0", "false"):
            hidden.add(node)
            if interactive:
                node.find("Visible").text = "true"
    lines, estimated = {}, set()
    boxes, _, notes = layout(root, size, records=records, estimated=estimated, lines=lines)
    counts = Counter(n.get("name", "").casefold() for n in boxes)
    probe, guides, approx = {}, {}, set()
    if interactive:
        probe = layout(root, (original[0]+PROBE, original[1]+PROBE), estimated=approx,
                       records=records, lines=guides)[0]
    svg = ET.Element("svg", xmlns="http://www.w3.org/2000/svg", width=str(width),
                     height=str(height), attrib={"font-family": "Tahoma, sans-serif", "font-size": "11"})
    sub(svg, "title").text = caption(root)
    header = sub(sub(svg, "defs"), "linearGradient", id="rows", x1=0, y1=0, x2=0, y2=1)
    sub(header, "stop", offset="0%", stop_color="#fffef7")
    sub(header, "stop", offset="100%", stop_color="#eee8cf")
    defaults = input_defaults(root)
    sub(svg, "rect", width="100%", height="100%", fill="#fcfaeb")
    data = {"title": caption(root), "size": original, "nodes": [], "notes": notes[:50], "probe": PROBE}

    def pages(owner, container, path):
        items = owner.findall("Pages/Page")
        mode = panel_pages_representation_code(owner, default="1")
        tabs = len(items) > 1 or (owner is not root and mode != "0")
        bottom = mode == "2"
        tab_x = 0
        for index, page in enumerate(items):
            if tabs:
                step = 18 + 6 * len(caption(page))
                tab = sub(container, "svg", x=tab_x, y="100%" if bottom else 0,
                          width=step, height=19, overflow="hidden", data_tab=index)
                tab_x += step + 5
                if bottom:
                    tab.set("transform", "translate(0,-19)")
                sub(tab, "rect", width="100%", height=19, fill="#fff" if not index else "#e1e4df",
                    stroke="#a9b0ad")
                text(tab, caption(page), y=14)
                sub(tab, "rect", width="100%", height=2, fill="#dc981a" if not index else "transparent")
            if not interactive and index:
                continue
            sheet = sub(container, "g", transform=f"translate(0,{19 if tabs and not bottom else 0})",
                        data_page=index, data_tabs=int(tabs), display="none" if index else "inline")
            for n in page_controls(owner, page, index):
                if n in boxes and (interactive or n not in hidden):
                    control(n, sheet, path + [page.get("name", str(index))])
            if interactive:
                for i, (axis, coordinate) in enumerate(lines.get(page, [])):
                    far = guides[page][i][1]
                    sub(sheet, "line", stroke="#1686b0", stroke_dasharray="4 3", display="none",
                        data_guide=axis, data_pos=coordinate, data_far=far)

    def control(node, sheet, path):
        (x, y, r, b), ok = boxes[node]
        key = len(data["nodes"])
        element = sub(sheet, "svg", x=x, y=y, width=max(1, r-x), height=max(1, b-y),
                      overflow="hidden", data_node=key)
        sub(element, "title").text = node.get("name", node.tag)
        if interactive:
            base = rectangle(node.find("Position"))
            future, valid = probe[node]
            props = describe(node)
            if node in hidden:
                props["Visible"] = "false"
            links = connections(node)
            data["nodes"].append(dict(name=node.get("name", ""), kind=node.tag,
                key=identity(node, counts), path=path, props=props, links=links,
                box=base, initial=boxes[node][0], delta=[v-u for u, v in zip(base, future)],
                approx=not ok or not valid or node in estimated or node in approx, hidden=node in hidden))
        paint(element, node, assets, defaults)
        if node.tag == "Panel":
            pages(node, element, path + [node.get("name", "")])

    pages(root, svg, [])
    return ET.tostring(svg, encoding="unicode"), data
