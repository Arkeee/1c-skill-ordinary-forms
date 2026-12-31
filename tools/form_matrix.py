"""Run file-only regression scenarios on temporary copies of a Designer export."""
from __future__ import annotations

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import contextlib
import copy
from decimal import Decimal
import hashlib
import io
import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import xml.etree.ElementTree as ET

from onec_ordinary_forms import cli
from onec_ordinary_forms.audit import check_one, form_paths
from onec_ordinary_forms import batch, quick
from onec_ordinary_forms.formbin import parse_form_bin_container
from onec_ordinary_forms.layout import layout


def expect_error(operation):
    try:
        operation()
    except ValueError:
        return
    raise AssertionError("Invalid input accepted")


def baseline(path, data, counts, folder):
    stats, digest, error = check_one((path, True, (1200, 720)))
    counts.update(stats)
    if error or digest != hashlib.sha256(data).digest():
        raise AssertionError(error or "Source changed")
    for name, damaged in (("bad_header", b"bad"), ("truncated", data[:len(data)//2]),
                          ("cycle", data.replace(b"7fffffff", b"00000010", 1))):
        expect_error(lambda: parse_form_bin_container(damaged))
        counts[name] += 1
    root = quick.load_xml(path)
    for size in (None, (800, 600), (1600, 900)):
        boxes, issues, notes = layout(root, size)
        counts["layout_"+str(size)] += 1
        counts["findings_"+str(size)] += bool(issues)
        counts["unresolved_"+str(size)] += sum(not ok for _, ok in boxes.values())
    expect_error(lambda: quick.apply(root, ["Broken"]))
    expect_error(lambda: quick.apply(root, ["MissingAuditControl.Width=0"]))
    counts["invalid_commands"] += 1
    first = next(quick.controls(root), None)
    if first is not None:
        root.find("Pages/Page").append(copy.deepcopy(first))
        expect_error(lambda: quick.target(root, [first.get("name")]))
        counts["duplicate"] += 1


def cycle(path, data, counts, folder, name, operations):
    plan = folder / "ops.json"
    plan.write_text(json.dumps(operations), encoding="utf-8")
    out = folder / (name + ".bin")
    out.write_bytes(b"previous")
    try:
        batch.batch(SimpleNamespace(source=path, ops=plan, out=out))
    except ValueError as exc:
        if out.read_bytes() != b"previous":
            raise AssertionError("Rejected operation overwrote destination")
        counts[name + "_rejected"] += 1
        raise AssertionError(f"{name} operation rejected: {exc}") from exc
    before, after = [parse_form_bin_container(x).files for x in (data, out.read_bytes())]
    original, result = [{s.name: s.payload for s in streams} for streams in (before, after)]
    if original["module"] != result["module"]:
        raise AssertionError("Module changed")
    old, new = [cli.parse_list_stream_document(s["form"].decode("utf-8-sig"), allow_trailing=True)
                for s in (original, result)]
    if name == "controls" and old.value[1][0] == "18":
        if int(old.value[1][10]) > int(new.value[1][10]):
            raise AssertionError("ID counter decreased")
        old.value[1][10] = new.value[1][10]
    if old != new:
        raise AssertionError("Unrelated stream change: " + name)
    counts[name] += 1


def structure(path, data, counts, folder):
    root = quick.load_xml(path)
    table = next((t for t in quick.controls(root) if t.tag == "Table" and t.find("Columns/Column") is not None), None)
    if table is not None:
        col = dict(table="#" + table.get("id"), name="AuditColumn71")
        cycle(path, data, counts, folder, "columns", [
            dict(op="add-column", index=0, type="N", **col),
            dict(op="move-column", index=1, **col), dict(op="remove-column", **col)])
    panels = [n for n in quick.controls(root) if n.tag == "Panel" and len(n.findall("Pages/Page")) >= 2]
    control = dict(name="AuditLabel71")
    add = dict(op="add", type="LabelDecoration", title="Test", rect=[4, 4, 64, 18], **control)
    move = dict(op="move", rect=[5, 6, 70, 19], **control)
    if panels:
        pages = panels[0].findall("Pages/Page")
        add.update(panel="#" + panels[0].get("id"), page=pages[0].get("name"))
        move.update(page=pages[1].get("name"))
        counts["with_tabs"] += 1
    cycle(path, data, counts, folder, "controls", [add, move, dict(op="remove", **control)])
    if panels and counts["controls"]:
        counts["across_tabs"] += 1


def properties(path, data, counts, folder):
    from onec_ordinary_forms.ordinary_model import parse_ordinary_form_model
    from onec_ordinary_forms.ordinary_stream import localized_text_record
    from onec_ordinary_forms.formbin import build_form_bin_container
    source = cli.read_source(data, folder / "base")
    original = copy.deepcopy(source.document)
    controls = list(quick.controls(source.xml))
    raw = {n.object_id: n.raw for n in parse_ordinary_form_model(original).flatten()}
    labels = [n for n in controls if n.tag in ("LabelDecoration", "Button", "GroupBox", "CheckBox")]
    labels.sort(key=lambda n: n.tag != "LabelDecoration")
    if labels:
        node = labels[0]
        ident = node.get("id")
        rec = raw[ident]
        base = cli.find_base_info_record(rec[2])
        if base is None:
            counts["no_base"] += 1
        else:
            title = "Audit71"
            expected = copy.deepcopy(source.xml)
            edited = quick.target(expected, ["#" + ident])
            flag = "true" if node.findtext("Visible") == "false" else "false"
            changes = quick.apply(expected, [f"#{ident}.Title={title}", f"#{ident}.Visible={flag}"])
            base[1] = "1" if flag == "true" else "0"
            body = rec[2][1][0] if node.tag == "CheckBox" else rec[2][1]
            previous = body[2]
            if isinstance(previous, list) and len(previous) >= 3 and previous[0] == "1":
                translated = [r for r in previous[2:] if r[0] == '"ru"']
                if translated:
                    translated[0][1] = '"Audit71"'
                else:
                    previous.append(['"ru"', '"Audit71"'])
                    previous[1] = str(len(previous)-2)
            else:
                body[2] = localized_text_record(title)
            if node.tag == "LabelDecoration":
                for tag in ("TextColor", "Font"):
                    if edited.find(tag) is not None:
                        edited.remove(edited.find(tag))
                ET.SubElement(edited, "TextColor").text = "#13579B"
                ET.SubElement(edited, "Font", kind="AutoFont", height="14")
                # Expected records are independent of the functions under test.
                base[3] = ["4", "0", [str(0x9B5713)], "0"]
                base[4] = ["6", "3", "0", ["0"], "14"]
            form = cli.patched_form_stream_from_base(expected, source, folder / "base")
            result = cli.read_source(build_form_bin_container(form, source.module,
                                     file_times=cli.container_file_times_from_xml(expected)), folder / "checked")
            actual = quick.target(result.xml, ["#" + ident])
            if node.tag == "LabelDecoration":
                if actual.findtext("TextColor") != "#13579B" or actual.find("Font").get("height") != "14":
                    raise AssertionError("Style lost")
                for tag in ("TextColor", "Font"):
                    for n in (edited, actual):
                        n.remove(n.find(tag))
            quick.verify_edits(expected, result.xml, changes)
            if result.document != original or result.module != source.module or result.trailing != source.trailing:
                raise AssertionError("Unrelated control stream change: " + node.tag)
            counts["caption_visibility"] += 1
            counts["color_font"] += node.tag == "LabelDecoration"
    rare = []
    for item in controls:
        if item.tag == "RadioButton" and (v := item.find("SelectedValue")) is not None:
            value = {"B": "0" if v.text == "1" else "1", "S": "Sample71",
                     "N": "71" if v.text != "71" else "72"}[v.get("type")]
            rare.append(f"#{item.get('id')}.SelectedValue={value}")
        if item.tag == "ProgressBar":
            rare.append(f"#{item.get('id')}.ShowPercent=" + ("false" if item.findtext("ShowPercent") == "true" else "true"))
        if item.tag == "TrackBar":
            rare.append(f"#{item.get('id')}.BigStep=23")
    if rare:
        quick.edit(SimpleNamespace(source=path, out=folder/"rare.bin", operations=rare))
        counts["rare"] += 1
        counts["rare_changes"] += len(rare)
    for table in controls:
        if table.tag != "Table":
            continue
        cols = table.findall("Columns/Column")
        names = Counter(c.get("name", "").casefold() for c in cols)
        col = next((c for c in cols if c.get("name") and "." not in c.get("name")
                    and names[c.get("name").casefold()] == 1), None)
        if col is None:
            continue
        prefix = "#" + table.get("id") + "." + col.get("name") + "."
        edits = [prefix + "Title=Audit71", prefix + "Width=" + str(int(Decimal(col.findtext("Width"))) + 1)]
        for tag, default in (("ReadOnly", "false"), ("Visible", "true")):
            edits.append(prefix + tag + ("=false" if col.findtext(tag, default) == "true" else "=true"))
        quick.edit(SimpleNamespace(source=path, out=folder/"edit.bin", operations=edits))
        counts["column_flags"] += 1
        break


def tabs(path, data, counts, folder):
    from onec_ordinary_forms.ordinary_model import parse_ordinary_form_model
    from onec_ordinary_forms.formbin import build_form_bin_container
    source = cli.read_source(data, folder / "base")
    panel = next((p for p in source.xml.iter("Panel") if p.find("Pages/Page") is not None), None)
    if panel is None:
        return
    counts["panel_forms"] += 1
    original = copy.deepcopy(source.document)
    raw = next(c.raw for c in parse_ordinary_form_model(source.document).flatten()
               if c.object_id == panel.get("id"))
    info = raw[2][1]
    ref = panel
    modified = copy.deepcopy(panel)
    pages = modified.find("Pages")
    a, b = [ET.SubElement(pages, "Page", name=n) for n in ("AuditTabA71", "AuditTabB71")]
    for step in ("append", "swap", "delete"):
        if step == "swap":
            pages.remove(a)
            pages.append(a)
        if step == "delete":
            pages.remove(a)
            pages.remove(b)
        if not cli.patch_panel_pages_info(info, modified, ref):
            raise ValueError("Unsupported panel state")
        payload = build_form_bin_container(cli.serialize_source(source), source.module)
        checked = cli.read_source(payload, folder / "checked")
        result = quick.target(checked.xml, ["#" + panel.get("id")])
        if [p.get("name") for p in result.findall("Pages/Page")] != [p.get("name") for p in pages]:
            raise AssertionError("Page sequence mismatch")
        if checked.document != source.document or checked.module != source.module or checked.trailing != source.trailing:
            raise AssertionError("Panel round trip changed streams")
        counts["tabs_" + step] += 1
        ref = copy.deepcopy(modified)
    if source.document != original:
        raise AssertionError("Panel cycle changed unrelated records")
    counts["tabs"] += 1


def integrity(path, data, counts, folder):
    """Confirm resource identities and inject a reversible missing link on copies."""
    from onec_ordinary_forms.formbin import build_form_bin_container
    from onec_ordinary_forms.repair import repair_links

    source = cli.read_source(data, folder / "base")
    def snapshot(root):
        return [(n.tag, sorted(n.attrib.items()), n.text) for n in root.iter()
                if n.tag in ("Event", "Action", "Picture", "StateBlob", "ValueDescriptor")]

    resources = snapshot(source.xml)
    counts["module_forms"] += bool(source.module.removeprefix(b"\xef\xbb\xbf"))
    counts["event_forms"] += any(r[0] in ("Event", "Action") for r in resources)
    counts["picture_forms"] += any(r[0] == "Picture" for r in resources)
    if repair_links(source)[0]:
        raise AssertionError("Unexpected automatic change to an original input")
    info = cli.form_root_panel_info(source.document[1])
    groups = cli.six_dependency_groups(info) if info and info[1] in ("25", "26") else None
    if groups and any(groups[0][:4]):
        counts["damaged"] += 1
        rows, cursor = groups
        next(group for group in rows[:4] if group).pop()
        original = info[2:cursor]
        shortened = [v for group in rows for v in (str(len(group)), *group)]
        info[2:cursor] = shortened
        changes, _ = repair_links(source)
        if changes:
            if info[2:cursor] != original or len(changes) != 1:
                raise AssertionError("Repair did not restore the original dependencies")
            counts["restored"] += 1
        else:
            if info[2:2 + len(shortened)] != shortened:
                raise AssertionError("Refusal changed the damaged copy")
            info[2:2 + len(shortened)] = original
            counts["repair_refused"] += 1
    binary = build_form_bin_container(cli.serialize_source(source), source.module)
    after = cli.read_source(binary, folder / "checked")
    if (after.document != source.document or after.trailing != source.trailing
            or source.module != after.module or snapshot(after.xml) != resources):
        raise AssertionError("Resource or stream drift")
    counts["resources"] += 1


def run(task):
    index, path, suite = task
    stats = Counter()
    digest = None
    try:
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        with tempfile.TemporaryDirectory() as work, contextlib.redirect_stdout(io.StringIO()):
            SUITES[suite](path, data, stats, Path(work))
        return index, digest, stats, None
    except (Exception, SystemExit) as exc:
        return index, digest, stats, f"{type(exc).__name__} {str(exc)[:180]}"


SUITES = {"baseline": baseline, "structure": structure, "properties": properties, "tabs": tabs, "integrity": integrity}


def run_suites(task):
    index, path, suites = task
    stats, errors = Counter(), {}
    digest = None
    for suite in suites:
        _, current, metrics, error = run((index, path, suite))
        if digest is not None and current != digest:
            errors["source"] = "Source changed between scenarios"
        digest = current
        stats.update({suite + "/" + key: value for key, value in metrics.items()})
        if error:
            errors[suite] = error
    if hashlib.sha256(path.read_bytes()).hexdigest() != digest:
        errors["source"] = "Source changed during scenarios"
    return index, digest, stats, errors


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path)
    parser.add_argument("--suite", choices=["all", *SUITES], default="all")
    parser.add_argument("--jobs", type=quick.positive, default=4)
    parser.add_argument("--log", type=Path, required=True)
    args = parser.parse_args()
    files = sorted(form_paths(args.folder))
    if not files:
        parser.error("No forms found")
    suites = list(SUITES) if args.suite == "all" else [args.suite]
    tasks = [(i, f, suites) for i, f in enumerate(files)]
    counts = Counter(files=len(files), errors=0)
    with ProcessPoolExecutor(args.jobs) as pool, args.log.open("x", encoding="utf-8") as log:
        for i, digest, stats, error in pool.map(run_suites, tasks, chunksize=2):
            counts.update(stats)
            if error:
                counts["errors"] += 1
            print(json.dumps([i, digest, stats, error]), file=log, flush=True)
            if (i+1) % 1000 == 0:
                print(i+1, counts["errors"], flush=True)
    print(json.dumps(counts, sort_keys=True))
    return int(bool(counts["errors"]))


if __name__ == "__main__":
    raise SystemExit(main())
