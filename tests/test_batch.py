"""Exercise file-only edits through the command line."""
from collections import Counter
import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

import pytest

from onec_ordinary_forms import cli
from onec_ordinary_forms.formbin import build_form_bin_container
from onec_ordinary_forms.layout import layout, rectangle
from onec_ordinary_forms.ordinary_model import parse_ordinary_form_model
from onec_ordinary_forms.ordinary_properties import PLATFORM_PALETTE
from onec_ordinary_forms.quick import load_xml

ROOT = Path(__file__).resolve().parents[1]
TABS = ROOT / "examples/tabs/Form.xml"


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def invoke(*args):
        monkeypatch.setattr(sys, "argv", ["ordinary-forms", *map(str, args)])
        cli.main()

    return invoke


def execute(run, operations, source="base.bin", out="result.bin"):
    Path("ops.json").write_text(json.dumps(operations), encoding="utf-8-sig")
    run("batch", source, "--ops", "ops.json", "-o", out)
    return load_xml(Path(out))


def add(name="Note", kind="LabelDecoration"):
    return dict(op="add", name=name, type=kind, rect=[8, 40, 100, 19], title="New")


@pytest.mark.parametrize("kind", ["LabelDecoration", "GroupBox", "Button", "CheckBox"])
def test_add_move_remove_root(run, kind):
    run("build", TABS, "-o", "base.bin")
    before = Path("base.bin").read_bytes()
    result = execute(run, [add(kind=kind), dict(op="move", name="Note", rect=[10, 50, 180, 22])])
    node = result.find(f"./Pages/Page/{kind}[@name='Note']")
    assert node.findtext("Title/Item") == "New"
    assert rectangle(node.find("Position")) == (10, 50, 190, 72)
    assert layout(result, (900, 600))[0][node] == ((10, 50, 190, 72), True)
    assert node.find("Position/Bindings/Binding[@coordinate='right']/From").get("offset") == "190"
    after = execute(run, [dict(op="remove", name="Note")], "result.bin", "clean.bin")
    assert after.find(".//*[@name='Note']") is None
    assert not any(d.get("targetId") == node.get("id") for d in after.iter("Dependency"))
    assert Path("base.bin").read_bytes() == before


def test_nested_pages_and_columns(run):
    run("build", TABS, "-o", "base.bin")
    result = execute(run, [
        dict(add(), panel="Панель", page="Подсказки", anchors="right bottom"),
        dict(op="move", name="Note", page="Товары", rect=[30, 50, 100, 25]),
        dict(op="add-column", table="Строки", name="Cost", type="N", index=1),
        dict(op="move-column", table="Строки", name="Cost", index=2),
        dict(op="remove-column", table="Строки", name="Товар"),
        dict(op="set", value="Строки.Cost.Width=35"),
    ])
    first, second = result.findall(".//Panel/Pages/Page")
    assert first.find("./LabelDecoration[@name='Note']") is not None
    assert second.find("./LabelDecoration[@name='Note']") is None
    cols = sorted(first.findall("Table/Columns/Column"), key=lambda c: int(c.get("order")))
    assert [c.get("name") for c in cols] == ["Код", "Cost", "Цена"]
    assert cols[1].findtext("Width") == "35"
    assert cols[1].find("Type/Pattern/PatternItem").get("code") == "N"
    assert not any("reverse anchor" in msg for msg in layout(result)[1])


@pytest.mark.parametrize("bad", [
    add(), dict(op="remove", name="Панель"), dict(op="add", name="X", type="Button"),
    dict(op="move", name="Note", rect=[False, 1, 5, 5]),
    dict(op="move", name="Note", rect=[1, 1, 0, 5]),
    dict(op="move-column", table="Строки", name="Код", index=999),
    dict(op="add-column", name="код", table="Строки"),
    dict(op="set", value="Строки.Код.Width=0"), dict(op="unknown"),
    dict(op="remove", name="Note", extra=True),
])
def test_failure_at_second_step_preserves_files(run, bad, capsys):
    run("build", TABS, "-o", "base.bin")
    source = Path("base.bin").read_bytes()
    Path("result.bin").write_bytes(b"old")
    with pytest.raises(SystemExit):
        execute(run, [add(), bad])
    assert "Operation 2" in capsys.readouterr().err
    assert Path("result.bin").read_bytes() == b"old"
    assert Path("base.bin").read_bytes() == source


def test_batch_rejects_source_or_plan_as_output(run):
    run("build", TABS, "-o", "base.bin")
    for path in ("base.bin", "ops.json"):
        with pytest.raises(SystemExit):
            execute(run, [add()], out=path)


def test_matrix_covers_platform_members():
    expected = Counter((tag, section, field["name"]) for tag, item in PLATFORM_PALETTE.items()
                for section, key in (("property", "properties"), ("event", "events"))
                for field in item[key])
    data = (ROOT / "docs/palette.md").read_text(encoding="utf-8").splitlines()
    rows = [line.strip("| ").split(" | ") for line in data if " | property | " in line or " | event | " in line]
    assert len(rows) == sum(expected.values()) == 498
    assert Counter(tuple(row[:3]) for row in rows) == expected


@pytest.mark.parametrize("kind,initial,value", [("B", "0", "1"), ("N", "2", "3.5"), ("S", "A", 'B"C')])
def test_typed_radio_preserves_type(run, kind, initial, value):
    Path("Form.xml").write_text(f'<Form version="0.1"><Pages><Page name="Main">'
        f'<RadioButton name="Mode" id="5"><SelectedValue type="{kind}">{initial}</SelectedValue>'
        '</RadioButton></Page></Pages></Form>', encoding="utf-8")
    run("build", "Form.xml", "-o", "base.bin")
    run("edit", "base.bin", "--set", "#5.SelectedValue=" + value, "-o", "out.bin")
    node = load_xml(Path("out.bin")).find(".//RadioButton/SelectedValue")
    assert node.get("type") == kind and node.text == value


@pytest.mark.parametrize("compact", [True, False])
def test_range_profiles_and_invalid_limits(run, compact):
    Path("Form.xml").write_text('<Form version="0.1"><Pages><Page name="Main">'
        '<TrackBar name="Track" id="2"><BigStep>3</BigStep></TrackBar>'
        '<ProgressBar name="Bar" id="3"><MaximumValue>90</MaximumValue></ProgressBar>'
        '</Page></Pages></Form>', encoding="utf-8")
    run("build", "Form.xml", "-o", "base.bin")
    if compact:
        src = cli.read_source(Path("base.bin").read_bytes(), Path("assets"))
        body = parse_ordinary_form_model(src.document).controls[0].raw[2][1]
        body[1] = "4"
        body.pop()
        Path("base.bin").write_bytes(build_form_bin_container(cli.serialize_source(src), src.module))
    run("edit", "base.bin", "--set", "Track.BigStep=9", "--set", "Bar.ShowPercent=true", "-o", "out.bin")
    result = cli.read_source(Path("out.bin").read_bytes(), Path("checked"))
    assert len(parse_ordinary_form_model(result.document).controls[0].raw[2][1]) == (9 if compact else 10)
    assert result.xml.findtext(".//TrackBar/BigStep") == "9"
    assert result.xml.findtext(".//ProgressBar/ShowPercent") == "true"
    with pytest.raises(SystemExit):
        run("edit", "out.bin", "--set", "Bar.MinimumValue=100", "-o", "bad.bin")
    assert not Path("bad.bin").exists()


def test_add_bound_input_to_panel(run):
    run("build", ROOT / "examples/authoring/Form.xml", "-o", "base.bin")
    op = dict(op="add", type="InputField", name="Value", panel="ПанельРезультата",
              page="СтраницаТаблица", path="ДанныеТаблицыJSON", rect=[5, 5, 150, 20])
    result = execute(run, [op])
    field = result.find(".//Panel/Pages/Page/InputField")
    assert field.findtext("DataPath") == op["path"]
    assert field.get("dataLinkSlot") == "1"
    with pytest.raises(SystemExit):
        execute(run, [dict(op="remove", name="Value")], "result.bin", "bad.bin")
    with pytest.raises(SystemExit):
        execute(run, [dict(op, path="Unknown")], "base.bin", "bad.bin")
    assert not Path("bad.bin").exists()


def test_sparse_ranks_preserve_existing_column_records(run):
    model = load_xml(TABS)
    for col, rank in zip(model.findall(".//Column"), ("8", "0", "3")):
        col.set("order", rank)
    cli.write_pretty_xml(model, Path("new.xml"))
    run("build", "new.xml", "-o", "base.bin")
    spec = dict(table="Строки", name="New")
    execute(run, [dict(op="add-column", index=0, **spec),
                  dict(op="move-column", index=2, **spec),
                  dict(op="remove-column", **spec)])
    old = cli.read_source(Path("base.bin").read_bytes(), Path("before"))
    new = cli.read_source(Path("result.bin").read_bytes(), Path("after"))
    assert new.document == old.document
    assert old.module == new.module


def test_reject_duplicate_operation_keys(run):
    run("build", TABS, "-o", "base.bin")
    Path("ops.json").write_text('[{"op":"add","op":"remove","name":"Note"}]')
    with pytest.raises(SystemExit):
        run("batch", "base.bin", "--ops", "ops.json", "-o", "out.bin")
    assert not Path("out.bin").exists()


def test_numeric_id_and_name_cannot_edit_the_same_field_twice(run):
    run("build", TABS, "-o", "base.bin")
    with pytest.raises(SystemExit):
        run("edit", "base.bin", "--set", "#4.Код.Width=35", "--set", "Строки.Код.Width=40",
            "-o", "result.bin")
    assert not Path("result.bin").exists()



@pytest.mark.parametrize("tag,event,code", [
    ("Button", "Нажатие", "0"),
    ("Table", "ПриВыводеСтроки", "47"),
    ("InputField", "ОкончаниеВводаТекста", "10"),
])
def test_patch_control_event_uses_control_id(run, tag, event, code):
    Path("Form.xml").write_text(f'<Form version="0.1"><Pages><Page name="Main">'
        f'<{tag} name="Test" id="1"><Position left="4" top="5" width="60" height="18"/>'
        f'</{tag}></Page></Pages></Form>', encoding="utf-8")
    run("build", "Form.xml", "-o", "base.bin")
    run("dump", "base.bin", "-o", "edit.xml")
    root = load_xml(Path("edit.xml"))
    node = root.find(".//" + tag)
    ET.SubElement(ET.SubElement(node, "Events"), "Event", name=event).text = "Handler"
    cli.write_pretty_xml(root, Path("edit.xml"))
    run("build", "edit.xml", "--base", "base.bin", "-o", "patched.bin")
    saved = load_xml(Path("patched.bin")).find(".//" + tag + "/Events/Event")
    assert saved.get("id") == code and saved.get("name") == event and saved.text == "Handler"



@pytest.mark.parametrize("kind,event,expected", [
    ("Table", "ПослеУдаления", "51"),
    ("InputField", "АвтоПодборТекста", "11"),
    ("SpreadsheetDocumentField", "ПроверкаПеретаскивания", "4"),
    ("Label", "Нажатие", "0"),
    ("ChoiceField", "Очистка", "3"),
])
def test_control_event_code_is_not_taken_from_the_handler(kind, event, expected):
    from onec_ordinary_forms.ordinary_stream import event_platform_id

    node = ET.Element("Event", name=event)
    node.text = "Handler"
    assert event_platform_id(node, kind) == expected
    assert cli.infer_platform_event_name(kind, "Handler", event_id=expected) == event
    node.set("id", "999")
    assert event_platform_id(node, kind) == "999"


def test_existing_command_bar_autofill_patch_preserves_constant(run):
    Path("Form.xml").write_text('<Form version="0.1"><Pages><Page name="Main">'
        '<CommandBar name="Actions" id="3"><Autofill>true</Autofill></CommandBar>'
        '</Page></Pages></Form>', encoding="utf-8")
    run("build", "Form.xml", "-o", "base.bin")
    run("dump", "base.bin", "-o", "edit.xml")
    model = load_xml(Path("edit.xml"))
    model.find(".//CommandBar/Autofill").text = "false"
    cli.write_pretty_xml(model, Path("edit.xml"))
    run("build", "edit.xml", "--base", "base.bin", "-o", "out.bin")
    before = cli.read_source(Path("base.bin").read_bytes(), Path("before"))
    after = cli.read_source(Path("out.bin").read_bytes(), Path("after"))
    raw = parse_ordinary_form_model(before.document).controls[0].raw
    assert raw[2][1][6] == "1"
    raw[2][1][3] = "0"
    assert before.document == after.document


def test_module_reference_blocks_removal_even_by_id(run):
    run("build", TABS, "-o", "base.bin")
    src = cli.read_source(Path("base.bin").read_bytes(), Path("before"))
    Path("base.bin").write_bytes(build_form_bin_container(src.form, b"// Note"))
    with pytest.raises(SystemExit):
        execute(run, [add(), dict(op="remove", name="#6")])
    assert not Path("result.bin").exists()


def test_unknown_radio_kind_refuses_edit(run):
    Path("Form.xml").write_text('<Form version="0.1"><Pages><Page name="Main">'
        '<RadioButton name="Mode" id="5"/></Page></Pages></Form>', encoding="utf-8")
    run("build", "Form.xml", "-o", "base.bin")
    src = cli.read_source(Path("base.bin").read_bytes(), Path("before"))
    parse_ordinary_form_model(src.document).controls[0].raw[2][4] = ['"#"', "0"]
    original = build_form_bin_container(cli.serialize_source(src), src.module)
    Path("base.bin").write_bytes(original)
    with pytest.raises(SystemExit):
        run("edit", "base.bin", "--set", "#5.SelectedValue=2", "-o", "out.bin")
    assert Path("base.bin").read_bytes() == original and not Path("out.bin").exists()
