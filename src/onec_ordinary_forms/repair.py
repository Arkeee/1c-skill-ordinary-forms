"""Restore missing reverse parent anchors in a verified copy of a Form.bin."""

from collections import Counter
import os
from pathlib import Path
import tempfile

from .cli import form_root_panel_info, read_source, serialize_source, six_dependency_groups
from .formbin import build_form_bin_container, parse_form_bin_container
from .layout import rectangle, form_size
from .ordinary_model import parse_ordinary_form_model
from .ordinary_stream import panel_content_size, PANEL_PROFILE_DIMENSION_CODES


def repair_links(source):
    """Only add a reciprocal record when parent edges and gaps agree."""
    root = source.xml
    ids = Counter(n.get("id") for n in root.iter() if n.find("Position") is not None)
    if any(count > 1 for count in ids.values()):
        raise ValueError("Duplicate control IDs prevent safe repair")
    panels = {c.object_id: c.raw[2] for c in parse_ordinary_form_model(source.document).flatten()
              if c.type == "Panel"}
    changes = []
    skipped = 0
    for owner in [root, *root.iter("Panel")]:
        if owner is root:
            info = form_root_panel_info(source.document[1])
            size = form_size(root)
        else:
            raw = panels.get(owner.get("id"))
            info = raw[1] if isinstance(raw, list) and len(raw) > 1 else None
            try:
                size = panel_content_size(owner)
            except ValueError:
                size = None
        parsed = six_dependency_groups(info) if isinstance(info, list) and len(info) > 2 else None
        if not parsed or info[1] not in ("25", "26") or not size:
            skipped += 1
            continue
        groups, cursor = parsed
        width, height = map(int, size)
        limits = dict(left=0, top=0, right=width, bottom=height)
        start = len(changes)
        children = {n.get("id"): n for n in owner.findall("Pages/Page/*")
                    if n.find("Position") is not None}
        for node in children.values():
            pos = node.find("Position")
            left, top, right, bottom = rectangle(pos)
            values = dict(left=left, top=top, right=right, bottom=bottom)
            for edge, code in PANEL_PROFILE_DIMENSION_CODES.items():
                links = pos.findall(f"Bindings/Binding[@coordinate='{edge}']")
                if len(links) != 1 or links[0].get("mode") != "0":
                    continue
                link = links[0]
                if len(link) != 2 or link[0].tag != "From" or link[1].tag != "To":
                    continue
                anchors = [a for a in link if a.get("target") != "none"]
                parents = [a for a in anchors if a.get("target") == "parent"]
                if not parents:
                    continue
                sides = {a.get("side") for a in parents}
                axis = {"left", "right"} if edge in ("left", "right") else {"top", "bottom"}
                if not sides <= axis or len(sides) != len(parents):
                    continue
                record = ["0", node.get("id"), code]
                expected = {int(PANEL_PROFILE_DIMENSION_CODES[side]) for side in sides}
                present = {i for i, g in enumerate(groups) if record in g}
                missing = expected - present
                if not missing:
                    continue
                if (len(missing) != 1 or present - expected or min(width, height) <= 0
                        or any(a.get("relation") != "targetEdgeOffset"
                               or a.get("offset") != str(values[edge] - limits[a.get("side")])
                               for a in parents)):
                    skipped += 1
                    continue
                if len(parents) != len(anchors):
                    # Only the parent gets a reverse record. Verify the other support independently.
                    other = next(a for a in anchors if a.get("target") != "parent")
                    target = children.get(other.get("targetId"))
                    side = other.get("side")
                    if (target is None or other.get("target") != ("self" if target is node else "element")
                            or side not in axis or (target is node and side == edge)
                            or other.get("relation") != "targetEdgeOffset"):
                        skipped += 1
                        continue
                    bounds = dict(zip(("left", "top", "right", "bottom"), rectangle(target.find("Position"))))
                    if other.get("offset") != str(values[edge] - bounds[side]):
                        skipped += 1
                        continue
                index = next(iter(missing))
                groups[index].append(record)
                changes.append(f"{node.get('name')}.{edge} -> parent.{('top','bottom','left','right')[index]}")
        if len(changes) != start:
            info[2:cursor] = [item for group in groups for item in (str(len(group)), *group)]
    return changes, skipped


def repair(args):
    output = args.out
    if output and (output.exists() or output.resolve() == args.source.resolve()):
        raise ValueError("Choose a new output file. Existing files are never replaced")
    with tempfile.TemporaryDirectory() as work:
        source = read_source(args.source.read_bytes(), Path(work) / "before")
        source.ensure_editable()
        changes, skipped = repair_links(source)
        print(f"Missing reverse links: {len(changes)}. Skipped owners or conflicts: {skipped}.")
        for change in changes[:12]:
            print(change)
        if not output or not changes:
            return
        files = parse_form_bin_container(source.binary).files
        times = {f.name: (f.created, f.modified) for f in files}
        data = build_form_bin_container(serialize_source(source), source.module, file_times=times)
        checked = read_source(data, Path(work) / "after")
        if (checked.document != source.document or checked.module != source.module
                or checked.trailing != source.trailing or repair_links(checked)[0]):
            raise ValueError("Repair verification failed")
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=output.parent) as temp:
            candidate = Path(temp) / "checked.bin"
            candidate.write_bytes(data)
            # Windows rename and POSIX hard links both reject an existing destination.
            if os.name == "nt":
                candidate.rename(output)
            else:
                os.link(candidate, output)
        print(f"Verified copy: {output}")
