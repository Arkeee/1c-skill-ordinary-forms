"""Exercise an export without installing it or writing inside it."""

from __future__ import annotations

from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import redirect_stderr
from decimal import Decimal
import hashlib
import io
import json
import os
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import xml.etree.ElementTree as ET

from . import dump_form_bin
from .cli import build_bin, same_xml_section
from .formbin import build_form_bin_container, parse_form_bin_container
from .liststream import dumps_list_out_stream, parse_list_stream_document
from .quick import positive
from .layout import layout, parse_size


def form_paths(folder):
    def fail(error):
        raise error

    for directory, _, names in os.walk(folder, onerror=fail):
        for name in names:
            if name.casefold() == "form.bin":
                yield Path(directory) / name


def streams(binary):
    return {f.name: f.payload for f in parse_form_bin_container(binary).files}


def check_one(task):
    path, edit, size = task
    stats = Counter()
    digest = None
    errors = io.StringIO()
    stage = "read"
    try:
        with tempfile.TemporaryDirectory(prefix="oof-") as work, redirect_stderr(errors):
            folder = Path(work)
            xml, output = folder / "Form.xml", folder / "copy.bin"
            source = path.read_bytes()
            digest = hashlib.sha256(source).digest()
            dump_form_bin(path, xml)
            root = ET.parse(xml).getroot()
            stats.update(parsed=1, tables=len(root.findall(".//Table")),
                         columns=len(root.findall(".//Table/Columns/Column")),
                         panels=len(root.findall(".//Panel")))
            stage = "build"
            args = SimpleNamespace(xml=xml, out_bin=output, base=path, asset_root=None,
                                   allow_layout_loss=False, verify=True)
            build_bin(args)
            if output.read_bytes() != source:
                raise ValueError("No-op build changed bytes")
            stats["byte_matches"] += 1
            # A no-op build can reuse the original bytes. Exercise the actual
            # stream writer and container builder separately on every file.
            stage = "repack"
            original = streams(source)
            if set(original) != {"form", "module"}:
                raise ValueError("Repacking would drop extra streams")
            tree = parse_list_stream_document(original["form"].decode("utf-8-sig"), allow_trailing=True)
            suffix = "\r\n" + tree.trailing if tree.trailing else ""
            encoded = (dumps_list_out_stream(tree.value) + suffix).encode("utf-8-sig")
            repacked = streams(build_form_bin_container(encoded, original["module"]))
            parsed = parse_list_stream_document(repacked["form"].decode("utf-8-sig"), allow_trailing=True)
            if parsed != tree or repacked["module"] != original["module"]:
                raise ValueError("Stream tree, trailing data or module changed")
            stats["repacked"] += 1
            if size:
                from .preview import render_html
                from .layout import guide_records
                stage = "preview"
                records = guide_records(tree.value)
                boxes, issues, notes = layout(root, size, records=records)
                render_html(root, size, xml.with_suffix(""), records)
                stats.update(previews=1, visible=len(boxes), layout_findings=int(bool(issues)),
                             layout_notes=int(bool(notes)), unprojected=sum(not ok for _, ok in boxes.values()))
            if edit:
                stage = "edit"
                width = root.find(".//Table/Columns/Column/Width")
                if width is None:
                    stats["no_width"] += 1
                else:
                    stats["attempted"] += 1
                    width.text = str(Decimal(width.text) + 1)
                    ET.ElementTree(root).write(xml, encoding="utf-8")
                    build_bin(args)
                    before, after = original, streams(output.read_bytes())
                    if after.pop("form") == before.pop("form") or before != after:
                        raise ValueError("Expected only the form stream to change")
                    result = folder / "checked.xml"
                    dump_form_bin(output, result)
                    if not same_xml_section(root, ET.parse(result).getroot()):
                        raise ValueError("Unexpected XML difference after edit")
                    stats["edited"] += 1
    except (Exception, SystemExit) as exc:
        stats["failed"] += 1
        detail = errors.getvalue() or str(exc)
        return stats, digest, f"{stage}: {type(exc).__name__} {detail[:300].strip()}"
    return stats, digest, None


def audit(args):
    files = sorted(form_paths(args.folder))
    if not files:
        raise ValueError("No Form.bin files found")
    size = parse_size(args.size)
    tasks = [(p, args.edit, size) for p in files]
    counts = Counter(files=len(files), failed=0, parsed=0, byte_matches=0)
    if args.edit:
        counts.update(edited=0, attempted=0, no_width=0)
    unique = set()
    pool = ProcessPoolExecutor(args.jobs) if args.jobs > 1 else None
    try:
        results = pool.map(check_one, tasks, chunksize=4) if pool else map(check_one, tasks)
        for i, (stats, digest, error) in enumerate(results, 1):
            counts.update(stats)
            if digest:
                unique.add(digest)
            if error and counts["failed"] <= args.limit:
                print(f"{files[i-1].relative_to(args.folder)}: {error}", file=sys.stderr, flush=True)
            if i % 500 == 0:
                print(f"{i}/{len(files)} checked, {counts['failed']} failed", file=sys.stderr, flush=True)
    finally:
        if pool:
            pool.shutdown()
    counts["unique"] = len(unique)
    print(json.dumps(counts, sort_keys=True))
    if counts["failed"]:
        raise SystemExit(1)


def register_audit(commands):
    parser = commands.add_parser("audit", help="Check all Form.bin files under a folder on temporary copies")
    parser.add_argument("folder", type=Path)
    parser.add_argument("--edit", action="store_true", help="Also increment and verify the first explicit column width")
    parser.add_argument("--size", help="Render in memory and count layout findings at WIDTHxHEIGHT")
    parser.add_argument("--jobs", type=positive, default=1, help="Worker processes (default 1)")
    parser.add_argument("--limit", type=positive, default=10, help="Maximum error details on stderr")
    parser.set_defaults(func=audit)
