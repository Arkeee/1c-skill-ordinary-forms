from __future__ import annotations

import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

from lxml import html
import pytest

from onec_ordinary_forms import cli
from onec_ordinary_forms.layout import layout
from onec_ordinary_forms.ordinary_stream import font_record_from_xml
from onec_ordinary_forms.preview import render_html
from onec_ordinary_forms.quick import load_xml

TABS = Path(__file__).resolve().parents[1] / "examples/tabs/Form.xml"


@pytest.fixture
def run(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    def invoke(*args):
        monkeypatch.setattr(sys, "argv", ["ordinary-forms", *map(str, args)])
        cli.main()

    return invoke


@pytest.mark.parametrize("binary", [False, True])
def test_preview_pages_and_sizes(run, binary):
    source = TABS
    if binary:
        run("build", TABS, "-o", "Form.bin")
        source = Path("Form.bin")
    before = source.read_bytes()
    run("preview", source, "-o", "view.html", "--size", "900x550")
    doc = html.fromstring(Path("view.html").read_text(encoding="utf-8"))
    assert not doc.xpath("//script|//iframe|//link|//object")
    assert len(doc.xpath("//div[@class='screen']")) == 2
    assert len(doc.xpath("//label[@class='tab']")) == 4
    ids = doc.xpath("//input/@id")
    assert len(ids) == len(set(ids)) and set(ids) == set(doc.xpath("//label/@for"))
    for name in set(doc.xpath("//input[@type='radio']/@name")):
        assert len(doc.xpath("//input[@checked and @name=$n]", n=name)) == 1
    assert len(doc.xpath("//div[@class='head']/span")) == 6
    tables = doc.xpath("//div[@data-name='Строки']/@style")
    assert "width:562px;height:278px" in tables[0]
    assert "width:862px;height:468px" in tables[1]
    assert before == source.read_bytes()


def test_preview_escapes_form_text_and_hides_columns():
    root = load_xml(TABS)
    root.find("Title/Item").text = '</div><script>alert("bad")</script>'
    root.find(".//Panel").set("name", '" onclick="test')
    ET.SubElement(root.find(".//Column"), "Visible").text = "false"
    doc = html.fromstring(render_html(root))
    assert not doc.xpath("//script|//*[@onclick]")
    assert "<script>" in doc.text_content()
    assert len(doc.xpath("//div[@class='head']/span")) == 2


def test_preview_error_preserves_output(run):
    dst = Path("view.html")
    dst.write_text("previous")
    for args in [(TABS, "-o", TABS), (TABS, "-o", dst, "--size", "0x20"), ("bad.bin", "-o", dst)]:
        with pytest.raises(SystemExit) as exc:
            run("preview", *args)
        assert exc.value.code == 2
    assert dst.read_text() == "previous"


def anchored():
    return ET.fromstring("""
    <Form><Width>200</Width><Height>100</Height><Pages><Page>
     <Table name="First" id="1"><Position left="4" top="5" right="80" bottom="90"><Bindings>
      <Binding mode="0" coordinate="right">
       <From target="parent" relation="targetEdgeOffset" side="left" offset="80"/>
       <To target="parent" relation="targetEdgeOffset" side="right" offset="-120"/>
      </Binding>
      <Binding mode="0" coordinate="bottom">
       <From target="parent" relation="targetEdgeOffset" side="bottom" offset="-10"/>
      </Binding>
     </Bindings></Position></Table>
     <Button name="Second" id="2"><Position left="84" top="5" right="124" bottom="24"><Bindings>
      <Binding mode="0" coordinate="left">
       <From target="element" targetId="1" relation="targetEdgeOffset" side="right" offset="4"/>
      </Binding>
      <Binding mode="0" coordinate="right">
       <From target="self" targetId="2" relation="targetEdgeOffset" side="left" offset="40"/>
      </Binding>
     </Bindings></Position></Button>
    </Page></Pages></Form>""")


def test_partial_edges_proportions_and_sibling_chain():
    root = anchored()
    boxes, issues, notes = layout(root, (300, 180))
    assert not issues and not notes
    assert boxes[root.find(".//Table")] == ((4, 5, 120, 170), True)
    assert boxes[root.find(".//Button")] == ((124, 5, 164, 24), True)


def test_center_and_cycle():
    root = anchored()
    link = root.find(".//Button/Position/Bindings/Binding/From")
    link.attrib.update(target="parent", side="height", offset="-16")
    boxes, _, _ = layout(root, (301, 100))
    assert boxes[root.find(".//Button")] == ((134, 5, 174, 24), True)
    link.attrib.update(target="self", side="right")
    boxes, issues, notes = layout(root, (301, 100))
    assert not boxes[root.find(".//Button")][1]
    assert any("cyclic" in issue for issue in issues)
    assert notes


def test_reverse_parent_dependency(run):
    run("build", TABS, "-o", "Form.bin")
    root = load_xml(Path("Form.bin"))
    root.find(".//Panel/SerializationProfile/DependencyGroup").clear()
    assert any("reverse anchor" in issue for issue in layout(root)[1])


def test_font_name_is_not_a_height():
    record = ["6", "1", "1", ["0"], '"MS Sans Serif"', "0"]
    node = ET.Element("LabelDecoration")
    cli.add_font_node_from_record(node, record)
    assert node.find("Font").get("height") is None
    assert font_record_from_xml(node.find("Font")) == record


def test_activex_wrapping_is_stable():
    node = ET.Element("ActiveXControl")
    raw = ["0", "0", ["0", "id", "0", "0", "#base64:YWJj\r\r\nZA=="]]
    cli.add_activex_properties(node, {"type": node.tag}, {"raw": raw})
    assert node.findtext("State/StateBlob") == "YWJjZA=="
    assert cli.same_xml_section(node, ET.fromstring(cli.pretty_xml_bytes(node)))


def test_duplicate_column_names_and_fractional_width(run):
    root = load_xml(TABS)
    columns = root.findall(".//Column")
    columns[1].set("name", columns[0].get("name"))
    columns[1].find("Width").text = "21.00000000000001"
    cli.write_pretty_xml(root, Path("new.xml"))
    run("build", "new.xml", "-o", "base.bin")
    run("dump", "base.bin", "-o", "source.xml")
    expected = load_xml(Path("source.xml"))
    columns = expected.findall(".//Column")
    assert columns[0].get("name") == columns[1].get("name")
    columns[1].find("Width").text = "22.00000000000001"
    cli.write_pretty_xml(expected, Path("source.xml"))
    run("build", "source.xml", "--base", "base.bin", "-o", "result.bin")
    assert cli.same_xml_section(expected, load_xml(Path("result.bin")))
    with pytest.raises(SystemExit):
        run("edit", "base.bin", "-o", "ambiguous.bin", "--set", "Строки.Код.Width=23")
    assert not Path("ambiguous.bin").exists()


def test_audit_counters_and_failures(run, capsys):
    for name in ("one", "two"):
        run("build", TABS, "-o", f"{name}/Form.bin")
    Path("Form.bin").write_bytes(b"corrupt")
    capsys.readouterr()
    with pytest.raises(SystemExit) as exc:
        run("audit", ".", "--edit", "--size", "900x550")
    assert exc.value.code == 1
    result = json.loads(capsys.readouterr().out)
    assert result["files"] == 3 and result["failed"] == 1
    assert result["byte_matches"] == result["parsed"] == result["repacked"] == 2
    assert result["attempted"] == result["edited"] == result["previews"] == 2
    assert Path("Form.bin").read_bytes() == b"corrupt"


def test_empty_collection(run):
    with pytest.raises(SystemExit) as exc:
        run("audit", ".")
    assert exc.value.code == 2
