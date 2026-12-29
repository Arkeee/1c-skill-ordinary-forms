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


def page_boxes(page, bounds, target, groups, problems, notes):
    """Resolve edge displacements within a single page, including fixed spans and sibling chains."""
    boxes, links, shifts = {}, {}, {}
    dx, dy = (0, 0) if not target else (target[0] - bounds[0], target[1] - bounds[1])
    parent = dict(left=0, top=0, right=dx, bottom=dy)
    by_id = {n.get("id"): n for n in page if n.get("id")}
    def parent_pair(edge, start, end):
        # The edge divides a span between two anchors. Offsets are signed
        # distances from the two ends of the same span, in either order.
        if any(a.get("target") != "parent" or a.get("relation") != "targetEdgeOffset"
               for a in (start, end)):
            return None
        a, b = start.get("side"), end.get("side")
        if {a, b} != {edge, SIDES[(SIDES.index(edge) + 2) % 4]}:
            return None
        values = [part.get("offset", "") for part in (start, end)]
        if not all(re.fullmatch(r"[+-]?[0-9]{1,12}(?:\.[0-9]{1,18})?", value) for value in values):
            return None
        first, last = map(Fraction, values)
        if first == last:
            return None
        delta = (first * parent[b] - last * parent[a]) / (first - last)
        return (2 * delta.numerator + delta.denominator) // (2 * delta.denominator)

    for node in page:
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
                shifts[key] = parent_pair(edge, start, end)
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
                else:
                    links[key] = other, side
            else:
                shifts[key] = None

    def shift(key):
        chain = set()
        while key in links and key not in shifts:
            if key in chain:
                problems.append(f"{key[0].get('name')} — cyclic anchor at {key[1]}")
                shifts[key] = None
                break
            chain.add(key)
            key = links[key]
        delta = shifts.get(key, 0 if key[0] in boxes else None)
        for previous in chain:
            shifts[previous] = delta
        return delta

    for node, box in boxes.items():
        offsets = [shift((node, edge)) for edge in SIDES]
        if node.findtext("Visible") in ("0", "false"):
            continue
        if target and None in offsets:
            notes.append(f"{node.get('name')} — complex anchors, showing design position")
            yield node, box, False
        else:
            yield node, tuple(v + delta for v, delta in zip(box, offsets)) if target else box, True


def layout(root, size=None):
    """Return placements keyed by the XML element so duplicate names remain distinct."""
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
        for page in owner.findall("Pages/Page"):
            visible = []
            for child, box, exact in page_boxes(page, bounds, target, groups, problems, notes):
                placements[child] = (box, exact)
                name = child.get("name", child.tag)
                left, top, right, bottom = box
                if exact:
                    if left >= right or top >= bottom:
                        problems.append(f"{name} — non-positive size{suffix}")
                    if left < 0 or top < 0 or (width > 0 and right > width) or (height > 0 and bottom > height):
                        problems.append(f"{name} — outside bounds{suffix}")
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


def inspect_layout(root, size=None):
    _, problems, notes = layout(root)
    if size and size != form_size(root):
        _, resized, warnings = layout(root, size)
        problems.extend(issue for issue in resized if issue not in problems)
        notes.extend(note for note in warnings if note not in notes)
    return problems, notes


def lint(args):
    from .quick import load_xml
    problems, notes = inspect_layout(load_xml(args.source), parse_size(args.size))
    for problem in problems[:args.limit]:
        print(problem, file=sys.stderr)
    for note in notes[:args.limit]:
        print(note)
    print(f"Layout issues: {len(problems)}. Notes: {len(notes)}.")
    if problems:
        raise SystemExit(1)
