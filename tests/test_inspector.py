"""Exercise the CLI, portable SVG and embedded inspector data."""

import base64
import hashlib
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

from lxml import html
import pytest

from onec_ordinary_forms import cli
from onec_ordinary_forms.drawing import draw, PROBE
from onec_ordinary_forms.inspector import inspector
from onec_ordinary_forms.layout import layout
from onec_ordinary_forms.quick import load_xml

TABS = Path(__file__).resolve().parents[1] / "examples/tabs/Form.xml"


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def invoke(*args):
        monkeypatch.setattr(sys, "argv", ["ordinary-forms", *map(str, args)])
        cli.main()

    return invoke


def models(doc):
    return json.loads(doc.xpath("//script[@id='models']")[0].text)


def test_svg_first_page_and_control_geometry(run):
    run("build", TABS, "-o", "Form.bin")
    run("preview", "Form.bin", "-o", "view.svg", "--size", "900x550")
    svg = ET.parse("view.svg").getroot()
    assert svg.tag == "{http://www.w3.org/2000/svg}svg"
    assert svg.get("width") == "900" and svg.get("height") == "550"
    assert not svg.findall(".//{*}script") and not svg.findall(".//{*}foreignObject")
    assert "Цена" in list(svg.itertext()) and "Данные" not in list(svg.itertext())
    assert any(n.get("width") == "862" and n.get("height") == "468" for n in svg.iter())


def test_comparison_matches_xml_and_binary_and_preserves_input(run):
    run("build", TABS, "-o", "base.bin")
    run("edit", "base.bin", "--set", "Строки.Код.Width=65", "-o", "edited.bin")
    before = Path("edited.bin").read_bytes()
    run("preview", "edited.bin", "--before", "base.bin", "--size", "760x460", "-o", "diff.html")
    doc = html.fromstring(Path("diff.html").read_bytes().decode())
    old, new = models(doc)
    assert old["initialSize"] == new["initialSize"] == [760, 460]
    for m, width in ((old, 30), (new, 65)):
        table = next(n for n in m["nodes"] if n["name"] == "Строки")
        assert table["props"]["Column 1 · Код"] == f"Код · {width}"
        assert len(table["links"]) == 4
        assert table["initial"] == [6, 6, 728, 384]
    assert len(doc.xpath("//*[@id='rows0' or @id='rows1']")) == 2
    assert Path("edited.bin").read_bytes() == before


def test_dynamic_geometry_for_nested_table_matches_layout():
    root = load_xml(TABS)
    _, model = draw(root, interactive=True)
    table = next(n for n in model["nodes"] if n["kind"] == "Table")
    for size in [(500, 300), (600, 360), (1200, 720)]:
        expected = layout(root, size)[0][root.find(".//Table")][0]
        projected = [v + round(table["delta"][i] * (size[i % 2] - model["size"][i % 2]) / PROBE)
                     for i, v in enumerate(table["box"])]
        assert tuple(projected) == expected


def test_untrusted_text_cannot_inject_scripts_or_svg():
    root = load_xml(TABS)
    payload = '</script><script>alert("bad")</script><img src=x onerror="bad">'
    root.find("Title/Item").text = payload
    root.find(".//Panel").set("name", payload)
    root.find(".//Column/Title/Item").text = payload
    doc = html.fromstring(inspector((root, None, None)))
    assert not doc.xpath("//img|//iframe|//*[@onerror]|//script[@src]")
    assert len(doc.xpath("//script")) == 2
    assert models(doc)[0]["title"] == payload
    script = doc.xpath("//script[not(@type)]")[0].text
    digest = base64.b64encode(hashlib.sha256(script.encode()).digest()).decode()
    policy = doc.xpath("//meta[@http-equiv]/@content")[0]
    assert "script-src 'sha256-" + digest + "'" in policy
    assert "default-src 'none'" in policy


def test_hidden_items_are_optional_without_mutating_xml():
    root = load_xml(TABS)
    ET.SubElement(root.find(".//Table"), "Visible").text = "false"
    before = ET.tostring(root)
    assert "Цена" not in draw(root)[0]
    _, data = draw(root, interactive=True)
    assert next(n for n in data["nodes"] if n["kind"] == "Table")["hidden"]
    assert before == ET.tostring(root)


@pytest.mark.parametrize("args", [
    ["--before", "missing.bin", "-o", "result.html"],
    ["--interactive", "-o", "result.svg"],
    ["--before", "result.html", "-o", "result.html"],
    ["--before", "missing.bin", "-o", "result.svg"],
])
def test_bad_request_keeps_destination(run, args):
    out = Path(args[-1])
    out.write_bytes(b"untouched")
    with pytest.raises(SystemExit):
        run("preview", TABS, *args)
    assert out.read_bytes() == b"untouched"
