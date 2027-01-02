"""Fixture-only tests for coordinate-free authoring and Designer metadata."""

import json
from pathlib import Path
import sys
import xml.etree.ElementTree as ET

import pytest

from onec_ordinary_forms import cli
from onec_ordinary_forms.layout import inspect_layout, rectangle
from onec_ordinary_forms.quick import load_xml


@pytest.fixture
def run(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)

    def invoke(*args):
        monkeypatch.setattr(sys, "argv", ["ordinary-forms", "generate", *map(str, args)])
        cli.main()

    return invoke


def recipe(fields):
    return {"title": "Orders", "fields": fields, "tables": [
        {"name": "Goods", "columns": ["Code", {"name": "Price", "type": "N"}]},
        {"name": "Services", "columns": [{"name": "Active", "type": "B"}]}],
        "buttons": ["Save", "Close"]}


def store(spec):
    Path("form.json").write_text(json.dumps(spec), encoding="utf-8-sig")


@pytest.mark.parametrize("count,width", [(1, 350), (6, 380), (7, 840), (21, 820), (53, 420)])
def test_grid_and_tabs(run, count, width):
    store(recipe([f"Field{i}" for i in range(count)]))
    run("out", "--spec", "form.json", "--width", width)
    xml = load_xml(Path("out/Form.xml"))
    root = load_xml(Path("out/Form.bin"))
    assert len(root.findall(".//InputField")) == count
    assert len(root.findall(".//Table")) == 2
    assert len(root.findall(".//Button")) == 2
    assert not Path("out/Form/Module.bsl").exists()
    assert int(root.findtext("Height")) < 700
    assert not inspect_layout(root, (width + 200, 860))[0]
    assert not inspect_layout(xml, (width + 200, 860))[0]
    assert rectangle(xml.find(".//Button[@name='Close']/Position"))[2] == width - 12
    if count > 1:
        entries = xml.findall(".//InputField/Position")
        assert (entries[0].get("top") == entries[1].get("top")) == (width >= 800)
    if count > 20:
        assert len(root.findall("./Pages/Page/Panel")) == 2


@pytest.mark.parametrize("obj", [
    {}, {"title": "No content"}, recipe(["A", "a"]), recipe(["Save"]),
    recipe([{"name": "A", "type": "Unknown"}]), recipe(["1Bad"]),
    {"title": "A", "tables": [{"name": "T", "columns": []}]},
    {"title": "A", "tables": [{"name": "T", "columns": ["abc", "ABC"]}]},
    {"title": "A", "fields": [{"name": "A", "left": 2}]},
])
def test_bad_specs_do_not_publish(run, obj):
    store(obj)
    with pytest.raises(SystemExit) as exc:
        run("out", "--spec", "form.json")
    assert exc.value.code == 2 and not Path("out").exists()


def test_size_and_existing_output_guard(run):
    store(recipe(["Customer"]))
    for flag in ("--width", "--height"):
        with pytest.raises(SystemExit):
            run("out", "--spec", "form.json", flag, "100")
        assert not Path("out").exists()
    run("out", "--spec", "form.json", "--height", 500)
    original = Path("out/Form.bin").read_bytes()
    with pytest.raises(SystemExit):
        run("out", "--spec", "form.json", "--title", "Changed")
    assert Path("out/Form.bin").read_bytes() == original


def uid(i):
    return f"00000000-0000-4000-8000-{i:012d}"


def attribute(parent, name, i, *types):
    field = ET.SubElement(parent, "Attribute", uuid=uid(i))
    props = ET.SubElement(field, "Properties")
    ET.SubElement(props, "Name").text = name
    data = ET.SubElement(props, "Type")
    for kind in types:
        ET.SubElement(data, "Type").text = kind
    return props


def metadata(owner="Document"):
    for folder in ("Catalogs", "Documents"):
        Path(folder).mkdir(exist_ok=True)
    ref = ET.Element("MetaDataObject")
    info = ET.SubElement(ET.SubElement(ref, "Catalog"), "InternalInfo")
    generated = ET.SubElement(info, "GeneratedType", name="CatalogRef.Customer", category="Ref")
    ET.SubElement(generated, "TypeId").text = uid(12)
    ET.ElementTree(ref).write("Catalogs/Customer.xml")
    root = ET.Element("MetaDataObject", xmlns="urn:designer")
    obj = ET.SubElement(root, owner, uuid=uid(1))
    info = ET.SubElement(obj, "InternalInfo")
    generated = ET.SubElement(info, "GeneratedType", category="Object")
    ET.SubElement(generated, "TypeId").text = uid(2)
    ET.SubElement(ET.SubElement(obj, "Properties"), "Name").text = "Order"
    children = ET.SubElement(obj, "ChildObjects")
    props = attribute(children, "Customer", 3, "cfg:CatalogRef.Customer")
    ET.SubElement(props, "Use").text = "ForItem"
    attribute(children, "Approved", 4, "xs:boolean")
    attribute(children, "Unknown", 5, "xs:decimal", "xs:dateTime")
    section = ET.SubElement(children, "TabularSection", uuid=uid(6))
    info = ET.SubElement(section, "InternalInfo")
    ET.SubElement(ET.SubElement(info, "GeneratedType", category="TabularSection"), "TypeId").text = uid(7)
    ET.SubElement(ET.SubElement(section, "Properties"), "Name").text = "Goods"
    attribute(ET.SubElement(section, "ChildObjects"), "Price", 8, "xs:decimal")
    path = Path("Documents/Order.xml")
    ET.ElementTree(root).write(path)
    return path


def test_binding_and_type_ids_are_distinct(run):
    path = metadata()
    original = path.read_bytes()
    run("out", "--metadata", path, "--fields", "Customer,Approved", "--section", "Goods:Price", "--bind")
    src = cli.read_source(Path("out/Form.bin").read_bytes(), Path("assets"))
    root = src.xml
    assert root.find(".//Attribute/Type/Pattern/PatternItem").get("uuid") == uid(2)
    assert root.find(".//InputField").get("dataLinkUuid") == uid(3)
    assert root.findtext(".//InputField/DataBindingMode") == "8585207b"
    assert root.find(".//CheckBox").get("dataLinkUuid") == uid(4)
    assert root.find(".//Table").get("dataLinkUuid") == uid(6)
    assert root.find(".//Column").get("uuid") == uid(8)
    from onec_ordinary_forms.ordinary_model import parse_ordinary_form_model
    records = {c.name: c.raw for c in parse_ordinary_form_model(src.document).flatten()}
    assert records["Customer"][2][1][1][1] == uid(12)
    assert records["Goods"][2][1][1][1] == uid(7)
    assert path.read_bytes() == original


def test_unsupported_types_require_explicit_skip(run):
    path = metadata()
    with pytest.raises(SystemExit):
        run("out", "--metadata", path)
    assert not Path("out").exists()
    run("out", "--metadata", path, "--skip-unsupported")
    omissions = json.loads(Path("out/omissions.json").read_text())
    assert [r["member"] for r in omissions] == ["Unknown"]
    assert len(load_xml(Path("out/Form.bin")).findall(".//Attribute")) == 3


@pytest.mark.parametrize("kind", ["choice", "list"])
def test_local_lists(run, kind):
    run("out", "--metadata", metadata(), "--kind", kind, "--fields", "Approved,Customer")
    root = load_xml(Path("out/Form.bin"))
    assert [n.get("name") for n in root.findall(".//Column")] == ["Approved", "Customer"]
    assert root.find(".//Table").get("dataLinkKind") == "1"
    assert root.findtext(".//Table/ReadOnly") == "true"


def test_invalid_metadata_selections(run):
    path = metadata("Catalog")
    for options in (["--fields", "NoSuchName"], ["--fields", "Approved,approved"],
                    ["--kind", "group", "--fields", "Customer"], ["--fields", "-", "--section", "Goods:Missing"],
                    ["--kind", "list", "--bind"], ["--kind", "record"]):
        with pytest.raises(SystemExit):
            run("out", "--metadata", path, *options)
        assert not Path("out").exists()
    run("out", "--metadata", path, "--kind", "group", "--fields", "Approved", "--bind")
    assert load_xml(Path("out/Form.bin")).find(".//FormObject").get("stateMode") == "1"


def test_missing_reference_is_not_a_string(run):
    path = metadata()
    Path("Catalogs/Customer.xml").unlink()
    with pytest.raises(SystemExit):
        run("out", "--metadata", path, "--fields", "Customer", "--skip-unsupported")
    assert not Path("out").exists()


def test_order_command_sources(run):
    spec = Path(__file__).resolve().parents[1] / "examples/generate/order.json"
    run("out", "--spec", spec, "--width", 760)
    root = load_xml(Path("out/Form.bin"))
    bars = root.findall(".//CommandBar")
    assert [b.get("actionSource") for b in bars] == [None, "Goods", "Services", None]
    assert [b.findtext("Autofill") for b in bars] == ["true", "true", "true", "false"]
    assert bars[-1].get("name") == "ОсновныеДействияФормы"
    execute, separator, close = bars[-1].findall(".//Button")
    assert execute.findtext("Title/Item") == "Выполнить"
    assert separator.get("kind") == "2"
    assert close.get("standardCommand") == "Закрыть"
    close_action = bars[-1].find(f".//Action[@uuid='{close.get('actionUuid')}']")
    assert json.loads(close_action.get("kind"))[1:4] == ["2", "00000000-0000-0000-0000-000000000000", "142"]
    action = bars[-1].find(f".//Action[@uuid='{execute.get('actionUuid')}']")
    assert action.get("handler") == "КнопкаВыполнитьНажатие"
    module = Path("out/Form/Module.bsl").read_bytes()
    assert "Процедура КнопкаВыполнитьНажатие(Кнопка)" in module.decode("utf-8-sig")
    assert cli.read_source(Path("out/Form.bin").read_bytes(), Path("check")).module == module
    assert not root.findall("./Pages/Page/Button")

    records = {}
    root = load_xml(Path("out/Form.bin"), records=records)
    assert [row[1] for row in records[None]] == ["8", "33", "752", "401"]
    for size in ((640, 380), (941, 547), (1200, 720)):
        assert inspect_layout(root, size, records=records) == ([], [])
