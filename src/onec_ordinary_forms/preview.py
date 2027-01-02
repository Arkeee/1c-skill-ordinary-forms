"""Self-contained, script-free HTML preview of an ordinary form."""

from __future__ import annotations

import base64
from html import escape
from itertools import count
from pathlib import Path
import re
import tempfile

from .layout import form_size, guide_records, layout, page_controls, parse_size
from .ordinary_stream import asset_path_in, get_multilang_text, panel_pages_representation_code
from .quick import load_xml

STYLE = """
*{box-sizing:border-box}
body{margin:0;color:#233649;background:#eff3f6;font:14px 'Segoe UI',sans-serif}
header{background:#18344b;color:white;padding:13px 22px;display:flex;align-items:center;gap:14px}
header b{font-size:16px}header span{color:#bfd2df;font-size:13px}
main{padding:22px;position:relative}
label{cursor:pointer;user-select:none}
.switch{position:absolute;opacity:0;width:1px;height:1px}
.switch:focus-visible+label{outline:2px solid #1377aa}
main>label{display:inline-block;padding:7px 14px;background:#dfe6eb;margin:0 6px 12px 0;border-radius:4px}
main>.switch:checked+label{background:#225e7f;color:white}
.screen,.sheet{display:none}
.switch:checked+label+.screen,.switch:checked+label+.sheet{display:block}
.screen{position:absolute;left:22px;top:76px;padding:0 22px 24px 0}
summary{cursor:pointer;color:#285b77;padding:0 0 12px}
details{max-width:760px}li{margin:4px 0}
.window{box-shadow:0 5px 16px #28445b24;border:1px solid #8e9ba8;width:max-content;background:#fcfaeb}
.caption{height:23px;background:#d1d1d1;font: bold 11px Tahoma,sans-serif;font-weight:600;padding:4px 8px;overflow:hidden;
white-space:nowrap;text-overflow:ellipsis;border-bottom:1px solid #aeb8bf}
.frame{position:relative;font:11px Tahoma,'Segoe UI',sans-serif;overflow:hidden;color:#202124}
.pages{display:flex;align-items:flex-start;height:100%}
.tab{min-width:0;background:#e2e3dd;border:1px solid #b1b2aa;border-radius:3px 3px 0 0;padding:1px 9px;
white-space:nowrap;height:19px;overflow:hidden;max-width:100%;text-overflow:ellipsis}
.switch:checked+.tab{border-top:1px solid #b1b2aa;background:#fffef9}
.sheet{position:absolute;inset:19px 0 0;background:#fcfaeb;border-top:1px solid #b1b2aa;overflow:hidden}
.single>.sheet{display:block;outline:none;inset:0;border:0;background:transparent}
.bottom{align-items:flex-end}.bottom>.sheet{inset:0 0 19px}
.item{position:absolute;overflow:hidden;white-space:pre-wrap;display:flex;align-items:center;line-height:1.2}
.item:hover{outline:1px solid #1986b1;outline-offset:-1px}
.Panel,.Table{display:block}.Panel{border:0}.tab{margin-right:5px}.sheet{outline:1px solid #b2b4ac;outline-offset:-1px;border:0}
.Button,.CommandBar,.head{background:linear-gradient(#fffef7,#eee8cf);border:1px solid #a7aaa4;white-space:nowrap}
.Button{justify-content:center;border-radius:3px}.CommandBar{gap:12px;padding:0 5px;background:#f6f2dc;border:0;border-bottom:1px solid #b2ac98}.CommandBar.right{justify-content:flex-end;border-bottom:0;border-top:1px solid #b2ac98}
.Table,.field{background:white;border:1px solid #929c9d}
.field .number{margin-left:auto}.field{padding:0 4px;color:#242424;white-space:nowrap;justify-content:space-between}
.head{border:0;border-bottom:1px solid #bfc6c9;display:flex;height:21px;min-width:100%}
.head span{border-right:1px solid #c8ccca;padding:3px 0;text-indent:4px;min-width:0;overflow:hidden;text-overflow:ellipsis}
.grid{height:100%;background:white}
.GroupBox{border:1px solid #adb4ae;align-items:start;padding-left:6px;color:#495f72;pointer-events:none}
.guide{display:none;position:absolute;pointer-events:none;z-index:5}
#guides:checked~.screen .guide{display:block}
.guide.x{top:0;bottom:0;border-left:1px dashed #0085ab}
.guide.y{left:0;right:0;border-top:1px dashed #0085ab}
.Splitter{background:#bbbbb4}.PictureDecoration{justify-content:center}.PictureDecoration img{max-width:100%;max-height:100%}
.approx{outline:1px dashed #ca7017;outline-offset:-1px}
#names:checked~.screen .item:after{content:attr(data-name);position:absolute;top:0;left:0;padding:1px 3px;
color:white;background:#1a5079eb;font:11px Consolas,monospace;pointer-events:none}
"""


def title(node):
    return escape(get_multilang_text(node, "Title") or node.get("name") or node.tag)


def picture(node, assets):
    filename = node.find("Picture")
    if assets and filename is not None and filename.get("file"):
        path = asset_path_in(assets, filename.get("file"))
        if path.is_file() and path.stat().st_size <= 4_000_000:
            data = path.read_bytes()
            for signature, fmt in ((b"\x89PNG\r\n\x1a\n", "png"), (b"GIF8", "gif"), (b"\xff\xd8\xff", "jpeg")):
                if data.startswith(signature):
                    payload = base64.b64encode(data).decode("ascii")
                    return f'<img alt="{title(node)}" src="data:image/{fmt};base64,{payload}">'
    return "▧ " + title(node)


def input_defaults(root):
    """Empty form values only. A data path is a binding, not a displayed value."""
    def kind(item):
        parts = item.findall("Pattern/PatternItem") if item is not None else []
        return parts[0].get("code") if len(parts) == 1 else None

    types = {a.get("name"): kind(a.find("Type")) for a in root.findall("Attributes/Attribute")}
    result = {}
    for node in root.iter("InputField"):
        code = kind(node.find("ValueType")) or types.get(node.findtext("DataPath"))
        value = "0" if code == "N" else "  .  .      :  :" if code == "D" else ""
        choice = node.findtext("ChoiceButton") in ("true", "1")
        result[node] = value, ("▦" if code == "D" else "…") if choice else ""
    return result


def bar_labels(node):
    labels = [get_multilang_text(b, "Title") or b.get("standardCommand") or b.get("name", "")
              for b in node.findall("Buttons//Button") if b.get("visible") not in ("0", "false")
              and b.get("kind") != "2"]
    if node.findtext("Autofill") in ("true", "1"):
        if node.get("actionSource"):
            return ["⊕", "⧉", "✎", "×", "OK", "↑", "↓", "А↓", "Я↓", *labels]
        return ["❔", *labels]
    return labels


def right_bar(node):
    graph = node.find("SerializationProfile/ActionGraph")
    return node.findtext("ButtonAlignment") == "right" or (graph is not None and graph.get("actionAlignment") == "2")


def content(node, assets, defaults=None):
    tag = node.tag
    if tag == "Table":
        headers = []
        for col in node.findall("Columns/Column"):
            if col.findtext("Visible") in ("false", "0"):
                continue
            try:
                width = max(1, min(10000, float(col.findtext("Width") or "10")))
            except ValueError:
                width = 10
            headers.append(f'<span style="flex:{width:g}" title="{title(col)}">{title(col)}</span>')
        return '<div class="head">' + "".join(headers) + '</div><div class="grid"></div>'
    if tag == "CommandBar":
        return "".join(f"<span>{escape(label)}</span>" for label in bar_labels(node)) or title(node)
    if tag == "PictureDecoration":
        return picture(node, assets)
    if tag == "InputField":
        value, icon = (defaults or {}).get(node, ("", ""))
        return ('<span class="number">' if value == "0" else '<span>') + value + '</span>' + icon
    if tag in ("ChoiceField", "TextDocumentField", "ListBox"):
        return "<span>" + escape(node.findtext("DataPath") or "") + "</span>" + (
            "▾" if tag == "ChoiceField" else "…" if tag == "InputField" else "")
    if tag == "Splitter":
        return ""
    return {"CheckBox": "☐ ", "RadioButton": "○ "}.get(tag, "") + title(node)


def screen(root, size, ids, assets, records):
    defaults = input_defaults(root)
    lines = {}
    estimated = set()
    boxes, issues, notes = layout(root, size, estimated=estimated, records=records, lines=lines)
    width, height = size or form_size(root)
    if min(width, height) <= 0:
        raise ValueError("Preview requires positive form Width and Height")

    def pages(owner):
        items = owner.findall("Pages/Page")
        mode = panel_pages_representation_code(owner, default="1")
        single = len(items) == 1 and (owner is root or mode == "0")
        style = "single" if single else "bottom" if mode == "2" else ""
        group = next(ids)
        parts = [f'<div class="pages {style}">']
        for index, page in enumerate(items):
            if not single:
                key = next(ids)
                checked = " checked" if index == 0 else ""
                parts.append(f'<input type="radio" class="switch" name="p{group}" id="p{key}"{checked}>'
                             f'<label class="tab" title="{title(page)}" for="p{key}">{title(page)}</label>')
            parts.append('<div class="sheet">')
            for axis, value in lines.get(page, ()):
                direction, prop = ("x", "left") if axis == 0 else ("y", "top")
                parts.append(f'<i class="guide {direction}" style="{prop}:{value}px"></i>')
            parts.extend(control(n) for n in page_controls(owner, page, index) if n in boxes)
            parts.append("</div>")
        return "".join(parts) + "</div>"

    def control(node):
        (x, y, right, bottom), exact = boxes[node]
        w, h = right - x, bottom - y
        name = escape(node.get("name", node.tag))
        tag = escape(node.tag)
        classes = "item " + tag + ("" if exact and node not in estimated else " approx")
        if tag in ("InputField", "ChoiceField", "TextDocumentField", "ListBox"):
            classes += " field"
        if tag == "CommandBar" and right_bar(node):
            classes += " right"
        css = f"left:{x}px;top:{y}px;width:{max(1,w)}px;height:{max(1,h)}px"
        for key, prop in (("BackColor", "background"), ("TextColor", "color")):
            color = node.findtext(key) or ""
            if re.fullmatch("#[0-9a-fA-F]{6}", color):
                css += f";{prop}:{color}"
        hint = f"{name} · {tag} · ({x}, {y}) · {w}×{h}"
        if node in estimated:
            hint += " · Estimated position"
        elif not exact:
            hint += " · Unresolved, design position"
        if node.findtext("DataPath"):
            hint += " · " + escape(node.findtext("DataPath"))
        value = pages(node) if tag == "Panel" else content(node, assets, defaults)
        return f'<div class="{classes}" title="{hint}" data-name="{name}" style="{css}">{value}</div>'

    messages = issues + notes
    report = f'<details><summary>{len(issues)} layout issues · {len(notes)} notes</summary><ul>'
    report += "".join(f"<li>{escape(text)}</li>" for text in messages[:100])
    if len(messages) > 100:
        report += "<li>Showing the first 100. Use lint for more.</li>"
    caption = escape(get_multilang_text(root, "Title") or "Ordinary form")
    return (report + '</ul></details><div class="window">'
            f'<div class="caption" style="width:{width}px">{caption}</div>'
            f'<div class="frame" style="width:{width}px;height:{height}px">{pages(root)}</div></div>')


def render_html(root, size=None, assets=None, records=None):
    ids = count()
    original = form_size(root)
    sizes = [original, size] if size and size != original else [original]
    parts = ['<!doctype html><html lang="en"><meta charset="utf-8">',
             """<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'; img-src data:">""",
             '<title>Ordinary form preview</title><style>', STYLE, '</style><body>',
             '<header><b>Ordinary form</b><span>Layout estimate · hover for geometry · dashed edges mark estimated or unresolved resizing</span></header>',
             '<main><input id="names" type="checkbox" class="switch"><label for="names">Show names</label>']
    if (records and any(records.values())) or root.find(".//PageLayout") is not None:
        parts.append('<input id="guides" type="checkbox" class="switch"><label for="guides">Guides</label>')
    for i, current in enumerate(sizes):
        checked = " checked" if current == sizes[-1] else ""
        parts.append(f'<input type="radio" name="size" id="s{i}" class="switch"{checked}>'
                     f'<label for="s{i}">{current[0]} × {current[1]}</label><div class="screen">')
        parts.append(screen(root, current if i else None, ids, assets, records))
        parts.append("</div>")
    return "".join(parts) + "</main></body></html>"


def read_preview(path, work):
    from .cli import read_source
    if path.suffix.lower() == ".xml":
        return load_xml(path), path.with_suffix(""), None
    source = read_source(path.read_bytes(), work)
    return source.xml, work, guide_records(source.document)


def preview(args):
    out = args.out
    svg = out.suffix.lower() == ".svg"
    if out.suffix.lower() not in (".html", ".htm", ".svg") or out.resolve() in {
            path.resolve() for path in (args.source, args.before) if path}:
        raise ValueError("Choose a separate .html or .svg output file")
    if svg and (args.interactive or args.before):
        raise ValueError("Use HTML for comparison or interactive mode")
    size = parse_size(args.size)
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent) as work:
        folder = Path(work)
        current = read_preview(args.source, folder / "assets")
        root, assets, records = current
        if svg:
            from .drawing import draw
            result = draw(root, size, assets, records)[0]
        elif args.interactive or args.before:
            from .inspector import inspector
            before = read_preview(args.before, folder / "before") if args.before else None
            result = inspector(current, size, before)
        else:
            result = render_html(root, size, assets, records)
        candidate = folder / "preview"
        candidate.write_bytes(result.encode("utf-8"))
        candidate.replace(out)
    print(f"Preview saved to {out}")


def register_preview(commands):
    parser = commands.add_parser("preview", help="Render an offline HTML preview with selectable pages")
    parser.add_argument("source", type=Path)
    parser.add_argument("-o", "--out", required=True, type=Path)
    parser.add_argument("--size", help="Also show the layout at WIDTHxHEIGHT")
    parser.add_argument("--interactive", action="store_true", help="Inspect controls and resize offline")
    parser.add_argument("--before", type=Path, help="Compare against another form in interactive HTML")
    parser.set_defaults(func=preview)
