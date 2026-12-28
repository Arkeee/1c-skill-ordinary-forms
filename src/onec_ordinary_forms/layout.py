"""Диагностика расположения элементов обычной формы без запуска 1С."""

from __future__ import annotations

from collections import Counter
import re
import sys

from .ordinary_stream import control_type_from_xml_tag, panel_content_size

SIDES = ("left", "top", "right", "bottom")


def rectangle(pos):
    if pos is None:
        raise ValueError("нет Position")
    left = int(pos.get("left", 0))
    top = int(pos.get("top", 0))
    return (left, top, int(pos.get("right", left + int(pos.get("width", 0)))),
            int(pos.get("bottom", top + int(pos.get("height", 0)))))


def anchor_sides(pos):
    """Только однозначные связи четырёх границ с родителем."""
    if "anchors" in pos.attrib:
        edges = set(pos.get("anchors").split())
        if not edges or edges.difference(SIDES) or pos.find("Bindings") is not None:
            raise ValueError("некорректные anchors")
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
    """Сверяем координаты, отступы и встречные ссылки у новых элементов."""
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
                problems.append(f"{name} — отсутствует в результате")
                continue
            if page_by_id.get(node.get("id")) != requested_pages[node.get("id")]:
                problems.append(f"{name} — изменилась страница или родительская панель")
            original, saved = node.find("Position"), stored.find("Position")
            sides = anchor_sides(original)
            if rectangle(original) != rectangle(saved) or sides != anchor_sides(saved):
                problems.append(f"{name} — изменились координаты или привязки")
                continue
            for edge, side, value in zip(SIDES, sides, rectangle(original)):
                offset = value - {"left": 0, "top": 0, "right": size[0], "bottom": size[1]}[side]
                link = saved.find(f"Bindings/Binding[@coordinate='{edge}']/From")
                index = ("top", "bottom", "left", "right").index(side)
                if (link is None or link.get("offset") != str(offset) or len(groups) != 6
                        or not any(dep.get("targetId") == node.get("id") and dep.get("dimension") == edge
                                   for dep in groups[index].findall("Dependency"))):
                    problems.append(f"{name} — не подтверждена привязка {edge} к {side}")
    return problems


def inspect_layout(root, size=None):
    """Каждая страница проверяется отдельно. Отдельно указываем пределы расчёта."""
    problems, notes = [], []
    original = (int(root.findtext("Width") or 0), int(root.findtext("Height") or 0))
    if size and min(original) <= 0:
        raise ValueError("Для пересчёта укажите Width и Height формы")
    nodes = [n for n in root.iter() if n.get("name") and n.find("Position") is not None]
    ids = Counter(n.get("id") for n in nodes if n.get("id"))
    for ident, count in ids.items():
        if count > 1:
            problems.append(f"Повторяется id={ident}")
    for table in root.iter("Table"):
        names = Counter(c.get("name", "").casefold() for c in table.findall("Columns/Column"))
        for name, count in names.items():
            if count > 1:
                problems.append(f"{table.get('name')} — повторяется колонка {name}")
    unprojected = 0

    def page_check(page, bounds, target):
        nonlocal unprojected
        visible = []
        for child in page:
            if not control_type_from_xml_tag(child.tag) or child.findtext("Visible") in ("0", "false"):
                continue
            name = child.get("name", child.tag)
            pos = child.find("Position")
            try:
                box = rectangle(pos)
                anchors = anchor_sides(pos)
            except ValueError as exc:
                problems.append(f"{name} — {exc}")
                continue
            if target:
                if None in anchors:
                    if pos.find("Bindings/Binding/From[@target='parent']") is not None or any(
                            a.get("target") not in (None, "none") for a in pos.findall("Bindings/Binding/*")):
                        unprojected += 1
                        continue
                else:
                    shifts = {"left": 0, "top": 0, "right": target[0] - bounds[0],
                              "bottom": target[1] - bounds[1]}
                    box = tuple(v + shifts[a] for v, a in zip(box, anchors))
            left, top, right, bottom = box
            width, height = target or bounds
            suffix = f" при {width}×{height}" if target else ""
            if left >= right or top >= bottom:
                problems.append(f"{name} — неположительный размер{suffix}")
            if left < 0 or top < 0 or (width > 0 and right > width) or (height > 0 and bottom > height):
                problems.append(f"{name} — выход за границы{suffix}")
            if child.tag not in ("GroupBox", "Splitter"):
                for other, (x, y, x2, y2) in visible:
                    if max(left, x) < min(right, x2) and max(top, y) < min(bottom, y2):
                        problems.append(f"{name} и {other} — пересечение{suffix}")
                visible.append((name, box))
            if child.tag == "Panel":
                start = rectangle(pos)
                old = (start[2] - start[0], start[3] - start[1])
                try:
                    content = panel_content_size(child)
                except ValueError:
                    content = None
                if content:
                    inner = tuple(map(int, content))
                    new = (right - left - old[0] + inner[0], bottom - top - old[1] + inner[1]) if target else None
                    old = inner
                else:
                    new = (right - left, bottom - top) if target else None
                for nested in child.findall("Pages/Page"):
                    page_check(nested, old, new)

    pages = root.findall("Pages/Page")
    for page in pages:
        page_check(page, original, None)
        if size and size != original:
            page_check(page, original, size)
    if unprojected:
        notes.append(f"Пропущено при пересчёте из-за сложных привязок — {unprojected}")
    if nodes and not any(p.get("anchors") or p.find("Bindings/Binding/From[@target='parent']") is not None
                         for p in root.findall("Pages/Page/*/Position")):
        notes.append("Не найдены привязки верхнего уровня к окну. Проверьте растяжение.")
    return problems, notes


def lint(args):
    from .quick import load_xml
    size = None
    if args.size:
        match = re.fullmatch(r"([1-9][0-9]*)[xх×]([1-9][0-9]*)", args.size.lower())
        if not match:
            raise ValueError("Размер задаётся в виде 1200x720")
        size = tuple(map(int, match.groups()))
    problems, notes = inspect_layout(load_xml(args.source), size)
    for problem in problems[:args.limit]:
        print(problem, file=sys.stderr)
    for note in notes:
        print(note)
    print(f"Замечаний по макету — {len(problems)}")
    if problems:
        raise SystemExit(1)
