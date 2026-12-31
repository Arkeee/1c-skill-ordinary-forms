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


@pytest.mark.parametrize("group", ["0", "1", "99", None])
def test_direct_panel_child_anchor_scope(group):
    root = anchored()
    page = root.find("Pages/Page")
    table, button = list(page)
    page.remove(table)
    page.remove(button)
    panel = ET.SubElement(page, "Panel", name="Container", id="3")
    ET.SubElement(panel, "Position", left="0", top="0", width="202", height="120",
                  anchors="left right top bottom")
    pages = ET.SubElement(panel, "Pages")
    ET.SubElement(pages, "Page", name="First")
    ET.SubElement(pages, "Page", name="Second").append(button)
    if group is not None:
        table.find("Position").set("layoutGroup", group)
    panel.append(table)
    before = ET.tostring(root)
    boxes, _, notes = layout(root, (300, 180))
    assert boxes[button][1] == (group in ("0", "1"))
    if group in ("0", "1"):
        assert boxes[button][0] == (124, 5, 164, 24)
        assert not notes
    else:
        assert any("unresolved" in note for note in notes)
    doc = html.fromstring(render_html(root))
    sheets = doc.xpath("//div[@data-name='Container']//div[@class='sheet']")
    assert [i for i, sheet in enumerate(sheets) if sheet.xpath(".//*[@data-name='First']")] == (
        [int(group)] if group in ("0", "1") else [])
    assert ET.tostring(root) == before


def test_cross_page_offset_and_page_local_overlap():
    root = anchored()
    page = root.find("Pages/Page")
    table, button = list(page)
    page.remove(table)
    second = ET.SubElement(root.find("Pages"), "Page")
    second.append(table)
    overlap = ET.SubElement(second, "Button", name="Overlap", id="4")
    ET.SubElement(overlap, "Position", left="124", top="5", width="40", height="19")
    boxes, issues, notes = layout(root, (300, 180))
    assert boxes[button] == ((124, 5, 164, 24), True)
    assert not issues and not notes
    button.find("Position/Bindings/Binding/From").set("offset", "5")
    boxes, _, notes = layout(root, (300, 180))
    assert not boxes[button][1]
    assert any("inconsistent cross-page offset" in msg for msg in notes)


def test_different_panel_origin_does_not_resolve_matching_id():
    root = anchored()
    page = root.find("Pages/Page")
    table, button = list(page)
    page.remove(table)
    panel = ET.SubElement(page, "Panel", name="Inner", id="3")
    ET.SubElement(panel, "Position", left="20", top="5", width="150", height="90")
    ET.SubElement(ET.SubElement(panel, "Pages"), "Page").append(table)
    boxes, _, notes = layout(root, (300, 180))
    assert not boxes[button][1]
    assert any("unresolved" in msg for msg in notes)


@pytest.mark.parametrize("reverse", [True, False])
def test_pair_with_moving_sibling(reverse):
    root = anchored()
    button = root.find(".//Button")
    link = button.find("Position/Bindings/Binding")
    ET.SubElement(link, "To", target="parent", relation="targetEdgeOffset", side="right", offset="-116")
    if reverse:
        link[0].tag, link[1].tag = "To", "From"
    boxes, issues, notes = layout(root, (300, 180))
    # Table moves 40, parent moves 100. Interpolate at 4/120 of the span.
    assert boxes[button] == ((126, 5, 166, 24), True)
    assert not issues and not notes


@pytest.mark.parametrize("target,offset", [("missing", "-116"), ("1", "-116"), ("2", "-40")])
def test_pair_missing_inconsistent_or_cyclic(target, offset):
    root = anchored()
    button = root.find(".//Button")
    link = button.find("Position/Bindings/Binding")
    ET.SubElement(link, "To", target="element", targetId=target, relation="targetEdgeOffset",
                  side="right", offset=offset)
    boxes, issues, notes = layout(root, (300, 180))
    assert boxes[button] == ((84, 5, 124, 24), False)
    assert notes
    assert any("cyclic" in issue for issue in issues) == (target == "2")


def test_sibling_midpoint_uses_both_edges_and_rounds_down():
    root = anchored()
    button = root.find(".//Button")
    link = button.find("Position/Bindings/Binding/From")
    link.attrib.update(side="height", offset="42")
    boxes, _, notes = layout(root, (303, 100))
    assert boxes[button] == ((104, 5, 144, 24), True)
    assert not notes


def test_own_midpoint_keeps_odd_height():
    root = anchored()
    button = root.find(".//Button")
    links = button.find("Position/Bindings")
    for edge, kind, side, offset in [("top", "parent", "bottom", "-95"),
                                      ("bottom", "self", "width", "10")]:
        b = ET.SubElement(links, "Binding", mode="0", coordinate=edge)
        ET.SubElement(b, "From", target=kind, relation="targetEdgeOffset", side=side, offset=offset)
    assert layout(root, (200, 150))[0][button] == ((84, 55, 124, 74), True)


def test_coincident_supports_require_equal_motion():
    root = anchored()
    table = root.find(".//Table")
    first, last = table.find("Position/Bindings/Binding")
    first.attrib.update(side="right", offset="-120")
    assert layout(root, (300, 100))[0][table] == ((4, 5, 180, 90), True)
    first.set("side", "left")
    assert not layout(root, (300, 100))[0][table][1]


def test_preview_only_estimate_marks_inconsistent_gap():
    root = anchored()
    page = root.find("Pages/Page")
    table, button = list(page)
    page.remove(button)
    ET.SubElement(root.find("Pages"), "Page").append(button)
    button.find("Position/Bindings/Binding/From").set("offset", "5")
    assert not layout(root, (300, 100))[0][button][1]
    estimates = set()
    boxes, _, notes = layout(root, (300, 100), estimated=estimates)
    assert estimates == {button} and notes
    assert boxes[button][0] == (124, 5, 164, 24)
    doc = html.fromstring(render_html(root, (300, 100)))
    assert len(doc.xpath("//*[@data-name='Second' and contains(@title,'Estimated position')]")) == 1


def test_page_guides_resize_and_stay_scoped():
    root = anchored()
    pages = root.find("Pages")
    second = ET.SubElement(pages, "Page")
    profile = ET.SubElement(ET.SubElement(root, "SerializationProfile"), "RootPanel")
    ET.SubElement(profile, "PageLayout", page="1", left="5", top="6", width="192", height="90")
    lines = {}
    _, _, notes = layout(root, (300, 180), lines=lines)
    assert not notes
    assert lines == {second: [(0, 5), (1, 6), (0, 292), (1, 170)]}
    doc = html.fromstring(render_html(root, (300, 180)))
    assert len(doc.xpath("//input[@id='guides']")) == 1
    assert len(doc.xpath("//i[@style='left:292px']")) == 1


def test_binary_guide_records_and_splitter(run):
    run("build", TABS, "-o", "Form.bin")
    records = {}
    root = load_xml(Path("Form.bin"), records=records)
    assert len(records[None]) == 4
    run("preview", "Form.bin", "-o", "view.html", "--size", "900x550")
    doc = html.fromstring(Path("view.html").read_text(encoding="utf-8"))
    assert doc.xpath("//i[@class='guide x']")
    panel = root.find(".//Panel")
    assert len(records[panel.get("id")]) == 8


def test_custom_guide_invalid_page_and_splitter_thickness():
    root = anchored()
    page = root.find("Pages/Page")
    splitter = ET.SubElement(page, "Splitter", name="Divider")
    ET.SubElement(splitter, "Position", left="130", top="2", width="4", height="90",
                  anchors="left right top bottom")
    records = {None: [["2", "65", "1", "1", "0", "0", "0", "0", "0"],
                      ["2", "65", "0", "1", "0", "9", "0", "0", "0"]]}
    lines = {}
    boxes, _, notes = layout(root, (300, 180), records=records, lines=lines)
    assert lines == {page: [(0, 65)]}
    assert boxes[splitter][0] == (130, 2, 234, 172)
    assert any("unsupported guide" in m for m in notes)
    assert any("splitter thickness" in m for m in notes)
    splitter.find("Position").set("anchors", "left top bottom")
    assert not any("thickness" in m for m in layout(root, (300, 180))[2])


def test_legacy_eight_slot_guide_list():
    from onec_ordinary_forms.layout import guide_records
    root = anchored()
    rows = [["1", str(value), axis, "1", str(i), "0", "0", margin]
            for i, (value, axis, margin) in enumerate(
                [(8, "1", "0"), (33, "0", "0"), (192, "1", "8"), (92, "0", "8")], 1)]
    info = [[], "18", "4", *rows, "0", "4294967295"]
    records = guide_records(["0", ["16", [], ["guid", ["0", info]]]])
    lines = {}
    layout(root, (300, 180), records=records, lines=lines)
    assert lines[root.find("Pages/Page")] == [(0, 8), (1, 33), (0, 292), (1, 172)]


@pytest.mark.parametrize("size,expected", [((400, 250), "below MinWidth"),
                                           ((900, 600), "above MaxHeight")])
def test_explicit_limits_on_nested_control(size, expected):
    root = load_xml(TABS)
    table = root.find(".//Table")
    ET.SubElement(table, "MinWidth").text = "500"
    ET.SubElement(table, "MaxHeight").text = "320"
    assert not layout(root)[1]
    assert any(expected in issue for issue in layout(root, size)[1])
    assert expected in render_html(root, size)


def test_auto_and_invalid_size_limits():
    root = anchored()
    table = root.find(".//Table")
    ET.SubElement(table, "MinWidth").text = "10"
    ET.SubElement(table, "MaxWidth").text = "5"
    assert any("exceeds" in issue for issue in layout(root)[1])
    ET.SubElement(table, "AutoMaxWidth").text = "true"
    _, issues, notes = layout(root)
    assert not issues and any("automatic" in msg for msg in notes)
    ET.SubElement(table, "MinHeight").text = "-1"
    assert any("negative" in issue for issue in layout(root)[1])


@pytest.mark.parametrize("nested", [False, True])
def test_repair_parent_anchor_roundtrip(run, nested):
    from onec_ordinary_forms.ordinary_model import parse_ordinary_form_model
    from onec_ordinary_forms.formbin import build_form_bin_container
    run("build", TABS, "-o", "good.bin")
    source = cli.read_source(Path("good.bin").read_bytes(), Path("assets"))
    if nested:
        panel = next(c for c in parse_ordinary_form_model(source.document).flatten() if c.type == "Panel")
        info = panel.raw[2][1]
    else:
        info = cli.form_root_panel_info(source.document[1])
    groups, cursor = cli.six_dependency_groups(info)
    groups[0].pop()
    info[2:cursor] = [v for g in groups for v in (str(len(g)), *g)]
    damaged = build_form_bin_container(cli.serialize_source(source), source.module)
    Path("broken.bin").write_bytes(damaged)
    run("repair-anchors", "broken.bin")
    assert not Path("fixed.bin").exists()
    run("repair-anchors", "broken.bin", "-o", "fixed.bin")
    assert Path("broken.bin").read_bytes() == damaged
    fixed = cli.read_source(Path("fixed.bin").read_bytes(), Path("checked"))
    assert fixed.document == cli.read_source(Path("good.bin").read_bytes(), Path("original")).document
    assert fixed.module == source.module
    run("repair-anchors", "fixed.bin", "-o", "again.bin")
    assert not Path("again.bin").exists()
    with pytest.raises(SystemExit):
        run("repair-anchors", "broken.bin", "-o", "broken.bin")
    assert Path("broken.bin").read_bytes() == damaged


def test_collapsed_estimate_falls_back_to_design_rectangle():
    root = anchored()
    page = root.find("Pages/Page")
    table, button = list(page)
    page.remove(button)
    ET.SubElement(root.find("Pages"), "Page").append(button)
    links = button.find("Position/Bindings")
    links[0][0].set("offset", "5")
    links[1][0].attrib.update(target="parent", side="left", offset="124")
    estimated = set()
    boxes, issues, _ = layout(root, (400, 180), estimated=estimated)
    assert boxes[button] == ((84, 5, 124, 24), False)
    assert button not in estimated
    assert any("non-positive estimate" in issue for issue in issues)


@pytest.mark.parametrize("offset,expected", [("30", 1), ("31", 0)])
def test_repair_pair_requires_consistent_gaps(run, offset, expected):
    from onec_ordinary_forms.repair import repair_links
    run("build", TABS, "-o", "good.bin")
    src = cli.read_source(Path("good.bin").read_bytes(), Path("assets"))
    info = cli.form_root_panel_info(src.document[1])
    groups, cursor = cli.six_dependency_groups(info)
    label = src.xml.find("Pages/Page/LabelDecoration")
    binding = label.find("Position/Bindings/Binding[@coordinate='bottom']")
    binding.find("From").set("offset", offset)
    binding.find("To").attrib.update(target="parent", side="bottom", offset="-330")
    record = ["0", label.get("id"), "1"]
    assert record in groups[0] and record not in groups[1]
    changes, _ = repair_links(src)
    assert len(changes) == expected
    assert (record in cli.six_dependency_groups(info)[0][1]) == bool(expected)


@pytest.mark.parametrize("kind,gap,expected", [
    ("self", "22", True), ("element", "-8", True),
    ("self", "21", False), ("element", "-9", False), ("missing", "-8", False),
])
def test_repair_mixed_parent_support(run, kind, gap, expected):
    from onec_ordinary_forms.repair import repair_links

    run("build", TABS, "-o", "good.bin")
    src = cli.read_source(Path("good.bin").read_bytes(), Path("assets"))
    info = cli.form_root_panel_info(src.document[1])
    groups, cursor = cli.six_dependency_groups(info)
    label = src.xml.find("Pages/Page/LabelDecoration")
    panel = src.xml.find("Pages/Page/Panel")
    binding = label.find("Position/Bindings/Binding[@coordinate='bottom']")
    target = {"self": label.get("id"), "element": panel.get("id"), "missing": "99999"}[kind]
    binding.find("To").attrib.update(target="self" if kind == "self" else "element",
                                     targetId=target, side="top", offset=gap, relation="targetEdgeOffset")
    record = ["0", label.get("id"), "1"]
    groups[0].remove(record)
    info[2:cursor] = [v for group in groups for v in (str(len(group)), *group)]
    before = repr(src.document)
    changes, _ = repair_links(src)
    assert len(changes) == int(expected)
    assert (record in cli.six_dependency_groups(info)[0][0]) == expected
    if not expected:
        assert repr(src.document) == before
    assert not repair_links(src)[0]
