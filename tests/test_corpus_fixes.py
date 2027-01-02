"""Small non-private regressions for cases found by tools/form_matrix.py."""

from __future__ import annotations

import copy
from pathlib import Path
from types import SimpleNamespace
import xml.etree.ElementTree as ET

import pytest

from onec_ordinary_forms import batch, cli, quick
from onec_ordinary_forms.bracket import control_index_from_root
from onec_ordinary_forms.ordinary_model import parse_ordinary_form_model
from onec_ordinary_forms.value_codec import localized_text_from_record

TABS = Path(__file__).resolve().parents[1] / "examples/tabs/Form.xml"


@pytest.fixture
def sample(tmp_path):
    out = tmp_path / "source.bin"
    cli.build_bin(SimpleNamespace(xml=TABS, out_bin=out, asset_root=None, verify=True))
    return cli.read_source(out.read_bytes(), tmp_path / "assets")


def test_first_column_is_not_the_table_caption(sample, tmp_path):
    table = sample.xml.find(".//Table")
    assert table.find("Title") is None
    source = tmp_path / "source.bin"
    result = tmp_path / "result.bin"
    quick.edit(SimpleNamespace(source=source, out=result, operations=[
        f"#{table.get('id')}.Код.Title=New value", f"#{table.get('id')}.Код.Visible=false"]))
    actual = quick.load_xml(result).find(".//Table")
    assert actual.find("Title") is None
    assert actual.findtext("Columns/Column/Title/Item") == "New value"
    assert actual.findtext("Columns/Column/Visible") == "false"


def test_multilingual_title_and_empty_header(sample):
    block = ["1", "2", ['"en"', '"First"'], ['"ru"', '"Second"']]
    updated = cli.update_caption(block, 'New "caption"')
    assert localized_text_from_record(updated) == 'New "caption"'
    assert updated[2] == block[2] and block[3][1] == '"Second"'
    sample.document[1][1][0] = block
    assert control_index_from_root(sample.document)["data"]["-pages-"] == ["Second"]
    sample.document[1][1][0] = ["1", "0"]
    assert control_index_from_root(sample.document)["data"]["-pages-"] == ["Main"]


def test_label_style_patch_does_not_normalize_border(sample):
    expected = copy.deepcopy(sample.xml)
    label = expected.find(".//LabelDecoration")
    label.find("TextColor").clear()
    label.find("TextColor").text = "#13579B"
    if label.find("Font") is not None:
        label.remove(label.find("Font"))
    ET.SubElement(label, "Font", kind="AutoFont", height="14")
    model = parse_ordinary_form_model(sample.document)
    base = cli.find_base_info_record(model.controls[0].raw[2])
    base[6] = ["3", "3", ["-22"]]
    old = copy.deepcopy(base)
    stream = cli.patched_form_stream_from_base(expected, sample, None)
    root = cli.parse_list_stream_document(stream.decode("utf-8-sig")).value
    base = cli.find_base_info_record(parse_ordinary_form_model(root).controls[0].raw[2])
    assert base[:3] == old[:3] and base[5:] == old[5:]
    assert base[3] != old[3] and base[4] != old[4]


def test_title_on_captionless_group():
    root = ET.fromstring('<Form><Pages><Page><GroupBox name="Frame" id="1">'
                         '<ShowTitle>false</ShowTitle></GroupBox></Page></Pages></Form>')
    quick.apply(root, ["Frame.Title=Details"])
    assert root.find(".//GroupBox/ShowTitle") is None
    assert root.findtext(".//GroupBox/Title/Item") == "Details"


@pytest.mark.parametrize("kind", ["18", "20", "21"])
def test_compact_owner_preserves_stale_dependencies_and_trailer(sample, kind):
    info = [[], kind, "1", ["0", "6", "2"], "0", "0", "0", "0", "0", ["3", "1", [], "0"]]
    original = copy.deepcopy(info)
    sample.xml.find(".//Position/Bindings/Binding/From").set("targetId", "7")
    assert batch.next_control_id(sample, {"5": []}, info) == 8
    record = copy.deepcopy(parse_ordinary_form_model(sample.document).controls[0].raw)
    record[1] = "8"
    batch.update_dependencies(info, record, False)
    assert info != original
    batch.update_dependencies(info, record, True)
    assert info == original


def test_unscoped_guide_survives_insert_and_delete(sample):
    panel = sample.xml.find(".//Panel")
    raw = next(c.raw for c in parse_ordinary_form_model(sample.document).flatten() if c.type == "Panel")
    info = raw[2][1]
    i = cli.find_panel_state_index(info) + 4
    guide = ["2", "28", "1", "1", "0", "2147483647", "0", "0", "0"]
    info[i + 2:i + 2] = [guide]
    info[i] = str(int(info[i]) + 1)
    original = copy.deepcopy(info)
    changed = copy.deepcopy(panel)
    ET.SubElement(changed.find("Pages"), "Page", name="Extra")
    assert cli.patch_panel_pages_info(info, changed, panel)
    assert info.count(guide) == 1
    assert cli.patch_panel_pages_info(info, panel, changed)
    assert info == original


def test_column_duplicate_only_blocks_ambiguous_target(sample):
    table = sample.xml.find(".//Table")
    raw = next(n.raw for n in parse_ordinary_form_model(sample.document).flatten() if n.type == "Table")
    table.findall("Columns/Column")[1].set("name", "Код")
    with pytest.raises(ValueError, match="Ambiguous"):
        batch.column(sample, raw, table, {"op": "remove-column", "name": "Код"})
    result = batch.column(sample, raw, table, {"op": "add-column", "name": "Other"})
    assert result[-1][0] == "other"


@pytest.mark.parametrize("kind,length", [("19", 46), ("23", 52)])
@pytest.mark.parametrize("scalar", [True, False])
def test_column_width_updates_both_slots(sample, kind, length, scalar):
    raw = next(c.raw for c in parse_ordinary_form_model(sample.document).flatten() if c.type == "Table")
    columns = cli.table_view_from_item_data({"raw": raw})[23]
    body = cli.unwrap_table_column(columns[1])[4]
    body[0] = kind
    del body[length:]
    assert len(body) == length and body[4] == body[45]
    before = copy.deepcopy(body)
    edited = copy.deepcopy(sample.xml)
    edited.find(".//Table/Columns/Column/Width").text = "37"
    if scalar:
        assert cli.patch_column_values(edited, sample)
    else:
        path = ".//Table/Columns/Column"
        assert cli.patch_table_column(columns[1], edited.find(path), sample.xml.find(path)) is not None
    before[4] = before[45] = "37"
    assert body == before


@pytest.mark.parametrize("kind,second", [("19", "12"), ("18", "24")])
def test_column_width_preserves_unconfirmed_slots(kind, second):
    body = [kind] + ["0"] * 45
    body[4], body[45] = "24", second
    cli.set_column_slot(body, 4, "37")
    assert (body[4], body[45]) == ("37", second)


@pytest.mark.parametrize("location", ["0", "1", "2"])
@pytest.mark.parametrize("readonly", [True, False])
def test_column_read_only_independent_of_location(sample, location, readonly):
    raw = next(c.raw for c in parse_ordinary_form_model(sample.document).flatten() if c.type == "Table")
    data = {"raw": raw}
    record = cli.table_view_from_item_data(data)[23][1]
    body = cli.unwrap_table_column(record)[4]
    # Designer 8.3.27: 12590592 -> 12590594, location is a separate slot.
    body[9] = "12590592" if readonly else "12590594"
    body[26] = location
    col = sample.xml.find(".//Table/Columns/Column")
    if location != "0":
        ET.SubElement(col, "Location").text = location
    if not readonly:
        ET.SubElement(col, "ReadOnly").text = "true"
    before = copy.deepcopy(body)
    edited = copy.deepcopy(sample.xml)
    target = edited.find(".//Table/Columns/Column")
    if readonly:
        ET.SubElement(target, "ReadOnly").text = "true"
    else:
        target.find("ReadOnly").text = "false"
    assert cli.patch_column_values(edited, sample)
    before[9] = "12590594" if readonly else "12590592"
    assert body == before
    parsed = cli.table_columns_from_item_data(data)[0]
    assert (parsed["read_only"], parsed["location"]) == (str(int(readonly)), location)
    generated = cli.unwrap_table_column(cli.table_column_record(target, 0))[4]
    assert (generated[9], generated[26]) == (before[9], location)
    body[9] = "12590592" if readonly else "12590594"
    assert cli.patch_table_column(record, target, col) is not None
    assert body == before
