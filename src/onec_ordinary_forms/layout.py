"""Layout diagnostics and projection for ordinary forms."""

from __future__ import annotations

from collections import Counter
from fractions import Fraction
import re
import sys

from .ordinary_stream import control_type_from_xml_tag, panel_content_size

SIDES = ("left", "top", "right", "bottom")


def rectangle(pos):
    if pos is None:
        raise ValueError("missing Position")
    left = int(pos.get("left", 0))
    top = int(pos.get("top", 0))
    return (left, top, int(pos.get("right", left + int(pos.get("width", 0)))),
            int(pos.get("bottom", top + int(pos.get("height", 0)))))


def anchor_sides(pos):
    """Return direct parent edges for verified shorthand anchors."""
    if "anchors" in pos.attrib:
        edges = set(pos.get("anchors").split())
        if not edges or edges.difference(SIDES) or pos.find("Bindings") is not None:
            raise ValueError("invalid anchors")
        return ("right" if "right" in edges and "left" not in edges else "left",
                "bottom" if "bottom" in edges and "top" not in edges else "top",
                "right" if "right" in edges else "left",
                "bottom" if "bottom" in edges else "top")
    links = {}
    for link in pos.findall("Bindings/Binding"):
        start = link.find("From")
        edge = link.get("coordinate")
        if (edge in SIDES and link.get("mode") == "0" and start is not None
                and start.get("target") == "parent" and start.get("relation") == "targetEdgeOffset"
                and link.find("To[@target='none']") is not None):
            if start.get("side") in SIDES:
                links[edge] = start.get("side")
    return tuple(links.get(side) for side in SIDES)


def verify_anchors(source, result):
    """Verify coordinates, offsets and reverse links on new controls."""
    problems = []
    actual = {node.get("id"): node for node in result.iter() if node.find("Position") is not None}
    for owner in [source, *source.iter("Panel")]:
        requested = [node for node in owner.findall("Pages/Page/*")
                     if node.find("Position[@anchors]") is not None]
        if not requested:
            continue
        if owner is source:
            size = int(source.findtext("Width")), int(source.findtext("Height"))
            parent = result
            profile = result.find("SerializationProfile/RootPanel")
        else:
            size = tuple(map(int, panel_content_size(owner)))
            parent = actual.get(owner.get("id"))
            profile = parent.find("SerializationProfile") if parent is not None else None
        groups = [] if profile is None else profile.findall("DependencyGroup")
        page_by_id = {n.get("id"): i for i, p in enumerate(parent.findall("Pages/Page")) for n in p} if parent is not None else {}
        requested_pages = {n.get("id"): i for i, p in enumerate(owner.findall("Pages/Page")) for n in p}
        for node in requested:
            name = node.get("name")
            stored = actual.get(node.get("id"))
            if stored is None:
                problems.append(f"{name} — missing from result")
                continue
            if page_by_id.get(node.get("id")) != requested_pages[node.get("id")]:
                problems.append(f"{name} — page or parent panel changed")
            original, saved = node.find("Position"), stored.find("Position")
            sides = anchor_sides(original)
            if rectangle(original) != rectangle(saved) or sides != anchor_sides(saved):
                problems.append(f"{name} — coordinates or anchors changed")
                continue
            for edge, side, value in zip(SIDES, sides, rectangle(original)):
                offset = value - {"left": 0, "top": 0, "right": size[0], "bottom": size[1]}[side]
                link = saved.find(f"Bindings/Binding[@coordinate='{edge}']/From")
                index = ("top", "bottom", "left", "right").index(side)
                if (link is None or link.get("offset") != str(offset) or len(groups) != 6
                        or not any(dep.get("targetId") == node.get("id") and dep.get("dimension") == edge
                                   for dep in groups[index].findall("Dependency"))):
                    problems.append(f"{name} — unverified anchor {edge} to {side}")
    return problems


def parse_size(value):
    if not value:
        return None
    match = re.fullmatch(r"([1-9][0-9]*)[xх×]([1-9][0-9]*)", value.lower())
    if not match:
        raise ValueError("Expected a size such as 1200x720")
    return tuple(map(int, match.groups()))


def form_size(root):
    return int(root.findtext("Width") or 0), int(root.findtext("Height") or 0)


def page_controls(owner, page, index):
    """Include direct panel children by zero-based layout group without moving XML nodes."""
    items = list(page)
    if owner.tag == "Panel":
        for node in owner:
            pos = node.find("Position")
            if pos is not None and pos.get("layoutGroup") == str(index):
                items.append(node)
    return items


def owner_boxes(pages, bounds, target, groups, problems, notes, ids, estimated):
    """Pages of one owner share coordinates. Different panels have separate origins."""
    boxes, links, shifts = {}, {}, {}
    dx, dy = (0, 0) if not target else (target[0] - bounds[0], target[1] - bounds[1])
    parent = dict(left=0, top=0, right=dx, bottom=dy)
    page_of = {n: i for i, items in enumerate(pages) for n in items}
    by_id = {n.get("id"): n for n in page_of if ids[n.get("id")] == 1}

    def matches_offset(node, edge, other, side, offset):
        try:
            if not re.fullmatch(r"[+-]?[0-9]{1,12}(?:[.][0-9]{1,18})?", offset):
                return False
            source = rectangle(node.find("Position"))[SIDES.index(edge)]
            dest = rectangle(other.find("Position"))[SIDES.index(side)]
            return source - dest == Fraction(offset)
        except ValueError:
            return False

    # Resolve both supports before interpolating. Parent midpoints use the
    # legacy side names from the XML codec. Keep half units until rounding.
    shifts.update({(None, side): delta for side, delta in parent.items()})
    shifts[None, "height"] = Fraction(dx, 2)
    shifts[None, "width"] = Fraction(dy, 2)
    weights = {}
    uncertain = set()
    midpoints = {}

    def estimate(key):
        if estimated is None or not target:
            return False
        uncertain.add(key)
        return True

    def add_pair(key, start, end):
        node, edge = key
        axis = SIDES.index(edge) % 2
        supports, offsets = [], []
        for part in (start, end):
            kind, side = part.get("target"), part.get("side")
            value = part.get("offset", "")
            if (part.get("relation") != "targetEdgeOffset"
                    or not re.fullmatch(r"[+-]?[0-9]{1,12}(?:[.][0-9]{1,18})?", value)):
                return False
            if kind == "parent":
                other = None
                if side not in (*SIDES[axis::2], ("height", "width")[axis]):
                    return False
            elif kind in ("self", "element"):
                other = node if kind == "self" else by_id.get(part.get("targetId"))
                if other is None or side not in SIDES[axis::2]:
                    return False
                if not matches_offset(node, edge, other, side, value):
                    if not estimate(key):
                        return False
                    notes.append(f"{node.get('name')} — estimated {edge}, inconsistent pair offset")
            else:
                return False
            supports.append((other, side))
            offsets.append(Fraction(value))
        first, last = offsets
        if first == last:
            # Coincident supports give a unique displacement only if both move together.
            links[key] = supports
            return True
        if supports[0] == supports[1]:
            return False
        links[key] = supports
        weights[key] = first / (first - last)
        return True

    for node in page_of:
        if not control_type_from_xml_tag(node.tag):
            continue
        name = node.get("name", node.tag)
        pos = node.find("Position")
        try:
            box = rectangle(pos)
            sides = anchor_sides(pos)
        except ValueError as exc:
            problems.append(f"{name} — {exc}")
            continue
        boxes[node] = box
        if "anchors" in pos.attrib:
            shifts.update({(node, edge): parent[side] for edge, side in zip(SIDES, sides)})
            continue
        for binding in pos.findall("Bindings/Binding"):
            edge = binding.get("coordinate")
            if edge not in SIDES:
                continue
            start = binding.find("From")
            end = binding.find("To")
            key = node, edge
            if binding.get("mode") != "0" or start is None:
                shifts[key] = None
                continue
            if end is not None and end.get("target") != "none":
                if not add_pair(key, start, end):
                    shifts[key] = None
                continue
            kind, side = start.get("target"), start.get("side")
            if kind == "none":
                continue
            # Legacy XML calls the horizontal midpoint "height" (slot 5)
            # and the vertical midpoint "width" (slot 4).
            axis = SIDES.index(edge) % 2
            if (kind == "parent" and start.get("relation") == "targetEdgeOffset"
                    and side == ("height", "width")[axis]):
                value = start.get("offset", "")
                if re.fullmatch(r"[+-]?[0-9]{1,12}(?:\.[0-9]{1,18})?", value):
                    midpoint = Fraction((target or bounds)[axis], 2)
                    shifts[key] = (midpoint + Fraction(value)) // 1 - box[SIDES.index(edge)]
                else:
                    shifts[key] = None
            elif (kind in ("element", "self") and start.get("relation") == "targetEdgeOffset"
                  and side == ("height", "width")[axis]):
                other = node if kind == "self" else by_id.get(start.get("targetId"))
                value = start.get("offset", "")
                try:
                    ref = rectangle(other.find("Position")) if other is not None else None
                except ValueError:
                    ref = None
                if ref is None or not re.fullmatch(r"[+-]?[0-9]{1,12}(?:[.][0-9]{1,18})?", value):
                    shifts[key] = None
                    continue
                center = Fraction(ref[axis] + ref[axis + 2], 2) + Fraction(value)
                if center // 1 != box[SIDES.index(edge)]:
                    shifts[key] = None
                    continue
                if other is node:
                    # An edge at a fixed distance from its own center keeps the span.
                    links[key] = [(node, SIDES[(SIDES.index(edge) + 2) % 4])]
                    continue
                links[key] = [(other, s) for s in SIDES[axis::2]]
                midpoints[key] = center % 1
            elif (start.get("relation") != "targetEdgeOffset" or side not in SIDES
                    or SIDES.index(edge) % 2 != SIDES.index(side) % 2):
                shifts[key] = None
            elif kind == "parent":
                shifts[key] = parent[side]
                if len(groups) == 6 and node.get("id"):
                    group = groups[("top", "bottom", "left", "right").index(side)]
                    if not any(d.get("targetId") == node.get("id") and d.get("dimension") == edge
                               for d in group.findall("Dependency")):
                        problems.append(f"{name} — missing reverse anchor {edge} to parent {side}")
                        shifts[key] = None
            elif kind in ("self", "element"):
                other = node if kind == "self" else by_id.get(start.get("targetId"))
                if other is None:
                    notes.append(f"{name} — unresolved {edge} anchor to {start.get('targetId')}")
                    shifts[key] = None
                elif page_of[node] != page_of[other] and not matches_offset(
                        node, edge, other, side, start.get("offset", "")):
                    notes.append(f"{name} — inconsistent cross-page offset on {edge}")
                    # For a preview only, keep the measured gap and follow the target.
                    if estimate(key):
                        links[key] = [(other, side)]
                    else:
                        shifts[key] = None
                else:
                    links[key] = [(other, side)]
            else:
                shifts[key] = None

    def shift(key):
        # Iterative postorder keeps long chains safe and isolates cycles.
        pending = [(key, False)]
        active = set()
        while pending:
            current, ready = pending.pop()
            if current in shifts:
                continue
            if current not in links:
                shifts[current] = 0 if current[0] in boxes else None
            elif ready:
                active.remove(current)
                values = [shifts[support] for support in links[current]]
                if any(support in uncertain for support in links[current]):
                    uncertain.add(current)
                if None in values:
                    shifts[current] = None
                elif current in midpoints:
                    shifts[current] = (Fraction(sum(values), 2) + midpoints[current]) // 1
                elif current not in weights:
                    shifts[current] = values[0] if values[0] == values[-1] else None
                else:
                    a, b = values
                    delta = a + weights[current] * (b - a)
                    shifts[current] = (2 * delta.numerator + delta.denominator) // (2 * delta.denominator)
            elif current in active:
                problems.append(f"{current[0].get('name')} — cyclic anchor at {current[1]}")
                shifts[current] = None
            else:
                active.add(current)
                pending.append((current, True))
                pending.extend((support, False) for support in links[current])
        return shifts[key]

    for node, box in boxes.items():
        offsets = [shift((node, edge)) for edge in SIDES]
        if node.findtext("Visible") in ("0", "false"):
            continue
        if target and None in offsets:
            notes.append(f"{node.get('name')} — complex anchors, showing design position")
            yield node, box, False
        else:
            if estimated is not None and any((node, edge) in uncertain for edge in SIDES):
                estimated.add(node)
            yield node, tuple(v + delta for v, delta in zip(box, offsets)) if target else box, True


def guide_records(document):
    """Read counted guide lists without modifying the XML or the original records."""
    from .cli import form_root_panel_info
    from .ordinary_model import parse_ordinary_form_model

    def records(info):
        if not isinstance(info, list):
            return ()
        for i, row in enumerate(info):
            if (not i or not isinstance(row, list) or not row
                    or (row[0], len(row)) not in (("1", 8), ("2", 9))
                    or row[4] != "1" or not str(info[i-1]).isdigit()):
                continue
            count = int(info[i-1])
            if count >= 4 and i + count <= len(info):
                return info[i:i + count]
        return ()

    result = {None: records(form_root_panel_info(document[1]))}
    for control in parse_ordinary_form_model(document).flatten():
        if control.type == "Panel":
            info = control.raw[2]
            result[control.object_id] = records(info[1] if isinstance(info, list) and len(info) > 1 else None)
    return result


def page_guides(owner, pages, bounds, size, records, lines, notes):
    """Project right/bottom guides by the owner's size delta. Other guides stay fixed."""
    name = owner.get("name", "Form")
    key = owner.get("id") if owner.tag == "Panel" else None
    rows = records.get(key, ()) if records is not None and (key or owner.tag == "Form") else ()
    if not rows:
        path = "SerializationProfile/" + ("RootPanel/" if owner.tag == "Form" else "")
        rows = [("2", g.get(attr), axis, "1", str(i), g.get("page", "0"), "0", "0", "0")
                for g in owner.findall(path + "PageLayout")
                for i, (attr, axis) in enumerate(zip(("left", "top", "width", "height"), "1010"), 1)]
        if not rows and records is not None:
            notes.append(f"{name} — no recognized guide list")
    for row in rows:
        # Legacy profile 18 uses eight slots, with the same first eight fields.
        if (not isinstance(row, (tuple, list)) or not row
                or (row[0], len(row)) not in (("1", 8), ("2", 9))
                or row[3] != "1" or row[2] not in ("0", "1")
                or row[4] not in ("0", "1", "2", "3", "4")
                or (row[4] != "0" and int(row[4]) % 2 != int(row[2]))
                or not str(row[5]).isdigit() or int(row[5]) >= len(pages)
                or not re.fullmatch(r"-?[0-9]+", str(row[1]))):
            notes.append(f"{name} — unsupported guide or page")
            continue
        page = int(row[5])
        axis = 0 if row[2] == "1" else 1
        coordinate = int(row[1])
        if row[4] in ("3", "4"):
            coordinate += size[axis] - bounds[axis]
        if not 0 <= coordinate <= size[axis]:
            notes.append(f"{name} — guide outside page {page + 1} at {size[0]}×{size[1]}")
        if lines is not None:
            lines.setdefault(pages[page], []).append((axis, coordinate))


def check_size_limits(node, width, height, suffix, problems, notes):
    """Check explicit design limits only. Runtime auto sizing is not predicted."""
    name = node.get("name", node.tag)
    for axis, extent in (("Width", width), ("Height", height)):
        limits = {}
        for prefix in ("Min", "Max"):
            field = prefix + axis
            value = node.findtext(field)
            if value is None:
                continue
            if prefix == "Max" and node.findtext("Auto" + field) in ("true", "1"):
                notes.append(f"{name} — automatic {field}, manual limit not applied")
                continue
            try:
                limit = int(value)
            except ValueError:
                problems.append(f"{name} — invalid {field}")
                continue
            if limit > 0:
                limits[prefix] = limit
            elif limit < 0:
                problems.append(f"{name} — negative {field}")
        if limits.get("Min", 0) > limits.get("Max", float("inf")):
            problems.append(f"{name} — Min{axis} exceeds Max{axis}")
        elif extent < limits.get("Min", 0) and "Min" in limits:
            problems.append(f"{name} — {axis} {extent} below Min{axis} {limits['Min']}{suffix}")
        elif extent > limits.get("Max", float("inf")):
            problems.append(f"{name} — {axis} {extent} above Max{axis} {limits['Max']}{suffix}")


def layout(root, size=None, *, estimated=None, records=None, lines=None):
    """Pass an empty set to enable and collect approximate placements for preview."""
    problems, notes, placements = [], [], {}
    original = form_size(root)
    if size and min(original) <= 0:
        raise ValueError("Resizing requires form Width and Height")
    nodes = [n for n in root.iter() if n.get("name") and n.find("Position") is not None]
    ids = Counter(n.get("id") for n in nodes if n.get("id"))
    for ident, count in ids.items():
        if count > 1:
            problems.append(f"duplicate id={ident}")
    for table in root.iter("Table"):
        names = Counter(c.get("name", "").casefold() for c in table.findall("Columns/Column"))
        for name, count in names.items():
            if count > 1:
                problems.append(f"{table.get('name')} — duplicate column {name}")

    def visit(owner, bounds, target):
        path = "SerializationProfile/" + ("RootPanel/" if owner is root else "")
        groups = owner.findall(path + "DependencyGroup")
        width, height = target or bounds
        suffix = f" at {width}×{height}" if target else ""
        children = owner.findall("Pages/Page")
        page_guides(owner, children, bounds, (width, height), records, lines, notes)
        pages = [page_controls(owner, page, index) for index, page in enumerate(children)]
        projected = {n: (box, ok) for n, box, ok in
                     owner_boxes(pages, bounds, target, groups, problems, notes, ids, estimated)}
        for items in pages:
            visible = []
            for child in items:
                if child not in projected:
                    continue
                box, exact = projected[child]
                if estimated is not None and owner in estimated and exact:
                    estimated.add(child)
                name = child.get("name", child.tag)
                left, top, right, bottom = box
                if estimated is not None and child in estimated and (left >= right or top >= bottom):
                    problems.append(f"{name} — non-positive estimate{suffix}, showing design position")
                    box, exact = rectangle(child.find("Position")), False
                    estimated.discard(child)
                placements[child] = (box, exact)
                if exact:
                    check_size_limits(child, right - left, bottom - top, suffix, problems, notes)
                    if left >= right or top >= bottom:
                        problems.append(f"{name} — non-positive size{suffix}")
                    if left < 0 or top < 0 or (width > 0 and right > width) or (height > 0 and bottom > height):
                        problems.append(f"{name} — outside bounds{suffix}")
                    if child.tag == "Splitter" and target:
                        x, y, x2, y2 = rectangle(child.find("Position"))
                        if x2 - x != y2 - y:
                            vertical = x2 - x < y2 - y
                            thickness = right - left if vertical else bottom - top
                            if thickness != min(x2 - x, y2 - y):
                                notes.append(f"{name} — splitter thickness changed{suffix}")
                    if child.tag not in ("GroupBox", "Splitter"):
                        for other, (x, y, x2, y2) in visible:
                            if max(left, x) < min(right, x2) and max(top, y) < min(bottom, y2):
                                problems.append(f"{name} and {other} — overlap{suffix}")
                        visible.append((name, box))
                if child.tag == "Panel":
                    x, y, x2, y2 = rectangle(child.find("Position"))
                    old = x2 - x, y2 - y
                    try:
                        inner = tuple(map(int, panel_content_size(child) or old))
                    except ValueError:
                        inner = old
                    new = (right-left-old[0]+inner[0], bottom-top-old[1]+inner[1]) if target and exact else None
                    visit(child, inner, new)

    visit(root, original, size if size != original else None)
    if nodes and not any(p.get("anchors") or p.find("Bindings/Binding/From[@target='parent']") is not None
                         for p in root.findall("Pages/Page/*/Position")):
        notes.append("No top-level anchors to the window. Check resizing.")
    return placements, problems, notes


def inspect_layout(root, size=None, records=None):
    _, problems, notes = layout(root, records=records)
    if size and size != form_size(root):
        _, resized, warnings = layout(root, size, records=records)
        problems.extend(issue for issue in resized if issue not in problems)
        notes.extend(note for note in warnings if note not in notes)
    return problems, notes


def lint(args):
    from .quick import load_xml
    records = {} if args.source.suffix.lower() != ".xml" else None
    root = load_xml(args.source, records=records)
    problems, notes = inspect_layout(root, parse_size(args.size), records)
    for problem in problems[:args.limit]:
        print(problem, file=sys.stderr)
    for note in notes[:args.limit]:
        print(note)
    print(f"Layout issues: {len(problems)}. Notes: {len(notes)}.")
    if problems:
        raise SystemExit(1)
