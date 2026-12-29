"""CLI commands, panel pages and safety checks."""

from pathlib import Path
import sys
import xml.etree.ElementTree as ET

import pytest

from onec_ordinary_forms import cli
from onec_ordinary_forms.formbin import build_form_bin_container, parse_form_bin_container
from onec_ordinary_forms.layout import inspect_layout, verify_anchors
from onec_ordinary_forms.liststream import parse_list_stream_document
from onec_ordinary_forms.ordinary_stream import asset_path_in, geometry_stream_from_xml
from onec_ordinary_forms.quick import load_xml


@pytest.fixture
def run(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)

    def invoke(*args):
        monkeypatch.setattr(sys, "argv", ["ordinary-forms", *map(str, args)])
        cli.main()

    return invoke


@pytest.fixture
def form(run):
    run("new", "demo", "--title", "Прайс", "--columns", "Код,Товар,Цена")
    return Path("demo/Form.bin")


def test_brief_and_batch(run, form, capsys):
    original = form.read_bytes()
    run("brief", form, "--find", "товар", "--limit", 1)
    report = capsys.readouterr().out
    assert "Строки.Товар" in report and "width 30" in report
    assert "ValueDescriptor" not in report and "Строки.Цена" not in report
    run("edit", form, "-o", "result.bin", "--set", "Строки.Товар.Ширина=75",
        "--set", "Строки.Товар.ТолькоПросмотр=да", "--set", "Строки.Цена.Видимость=нет",
        "--set", "Заголовок.Заголовок=Прайс в рублях")
    result = load_xml(Path("result.bin"))
    assert result.findtext(".//LabelDecoration/Title/Item") == "Прайс в рублях"
    assert result.findtext(".//Column[@name='Цена']/Visible") == "false"
    product = result.find(".//Column[@name='Товар']")
    assert product.findtext("Width") == "75"
    assert product.findtext("ReadOnly") == "true"
    assert form.read_bytes() == original
    run("brief", "result.bin", "--find", "Строки")
    summary = capsys.readouterr().out
    assert "Table Строки" in summary and "read-only" in summary and "hidden" in summary


def test_english_edits_with_localized_names(run, form, capsys):
    run("brief", form, "--find", "ТабличноеПоле")
    assert "Table Строки" in capsys.readouterr().out
    run("edit", form, "-o", "result.bin", "--set", "Строки.Код.width=64",
        "--set", "Строки.Код.READONLY=Yes", "--set", "Строки.Код.Visible=no",
        "--set", "Заголовок.title=Prices")
    result = load_xml(Path("result.bin"))
    column = result.find(".//Column[@name='Код']")
    assert column.findtext("Width") == "64"
    assert column.findtext("ReadOnly") == "true"
    assert column.findtext("Visible") == "false"
    assert result.findtext(".//LabelDecoration/Title/Item") == "Prices"


@pytest.mark.parametrize("bad", [
    "Строки.Нет.Ширина=1", "Строки.Код.Ширина=0", "Строки.Код.ТолькоПросмотр=возможно",
    "Строки.Код.Тип=Строка", "строки.ТОВАР.Width=23", "Строки.Товар.width=90", "нет знака равенства",
])
def test_bad_request_keeps_previous_file(run, form, bad):
    out = Path("out.bin")
    out.write_bytes(b"previous")
    with pytest.raises(SystemExit) as exc:
        run("edit", form, "-o", out, "--set", "Строки.Товар.Ширина=60", "--set", bad)
    assert exc.value.code == 2 and out.read_bytes() == b"previous"


def test_reject_replacement_and_duplicate_names(run, form):
    original = form.read_bytes()
    with pytest.raises(SystemExit):
        run("edit", form, "-o", form, "--set", "Строки.Товар.Ширина=70")
    with pytest.raises(SystemExit):
        run("new", form.parent)
    with pytest.raises(SystemExit):
        run("new", "other", "--columns", "Код,код")
    assert form.read_bytes() == original and not Path("other").exists()


def test_preserve_padding_module_and_intentional_clear(run, form):
    payload = parse_form_bin_container(form.read_bytes()).files
    data = next(f.payload for f in payload if f.name == "form")
    binary = build_form_bin_container(data, b"//module")
    form.write_bytes(binary + b"padding")
    run("dump", form, "-o", "source.xml")
    module = Path("source/Module.bsl")
    assert module.read_bytes().endswith(b"//module")
    module.unlink()
    run("build", "source.xml", "--base", form, "-o", "same.bin")
    assert Path("same.bin").read_bytes() == form.read_bytes()
    module.write_bytes(b"")
    run("build", "source.xml", "--base", form, "-o", "empty.bin")
    files = parse_form_bin_container(Path("empty.bin").read_bytes()).files
    assert not next(f.payload for f in files if f.name == "module").removeprefix(b"\xef\xbb\xbf")


def test_edit_preserves_extra_text_in_form_stream(run, form):
    files = parse_form_bin_container(form.read_bytes()).files
    data = next(f.payload for f in files if f.name == "form")
    form.write_bytes(build_form_bin_container(data + b"\r\n{42}", b""))
    run("edit", form, "--set", "Строки.Код.Ширина=21", "-o", "changed.bin")
    result = parse_form_bin_container(Path("changed.bin").read_bytes()).files
    assert next(f.payload for f in result if f.name == "form").endswith(b"\r\n{42}")


def test_tabs_layout_after_read_and_broken_reverse_link(run):
    source = Path(__file__).resolve().parents[1] / "examples/tabs/Form.xml"
    run("build", source, "-o", "tabs.bin")
    run("lint", "tabs.bin", "--size", "1200x720")
    root, result = load_xml(source), load_xml(Path("tabs.bin"))
    cli.auto_assign_missing_ids(root)
    assert verify_anchors(root, result) == []
    first, second = result.findall(".//Panel/Pages/Page")
    label = second.find("LabelDecoration")
    assert first.find("Table") is not None and label is not None
    second.remove(label)
    first.append(label)
    assert any("page" in err for err in verify_anchors(root, result))
    group = result.find(".//Panel/SerializationProfile/DependencyGroup")
    group.clear()
    assert any("anchor" in err for err in verify_anchors(root, result))


def test_configurator_page_record():
    # Designer reads exactly seven numbers after the four geometry counts.
    pos = ET.fromstring('<Position left="6" top="6" width="562" height="20" anchors="left top right"/>')
    geometry = geometry_stream_from_xml("Label", pos, page_index=1, page_order=0, parent_size=("574", "290"))
    assert geometry[12:] == ["0"] * 6 + ["1", "0", "1", "1", "1"]


def test_resize_intersection_and_duplicate_columns(form):
    root = load_xml(form.with_suffix(".xml"))
    assert inspect_layout(root, (1200, 720)) == ([], [])
    root.find(".//LabelDecoration/Position").set("anchors", "left right top bottom")
    root.findall(".//Column")[1].set("name", "код")
    issues, _ = inspect_layout(root, (1200, 720))
    assert any("duplicate" in issue for issue in issues)
    assert any("overlap" in issue and "1200×720" in issue for issue in issues)


def test_container_corruption_and_resource_limits(form):
    with pytest.raises(ValueError, match="Cyclic"):
        parse_form_bin_container(form.read_bytes().replace(b"7fffffff", b"00000010", 1))
    with pytest.raises(ValueError, match="Truncated"):
        parse_form_bin_container(form.read_bytes().replace(b"00000018", b"00000300", 1))
    with pytest.raises(ValueError, match="BOM"):
        build_form_bin_container(b"{}", b"\xef\xbb\xbf" * 2)
    with pytest.raises(ValueError, match="asset path"):
        asset_path_in(form.parent, "../outside.png")


def test_scanner_quotes_and_multiline_payload():
    doc = parse_list_stream_document('{"а""б",[1,#base64:ab\r\ncd]} remainder', allow_trailing=True)
    assert doc.value == ['"а""б"', ["1", "#base64:ab\r\ncd"]]
    assert doc.trailing == "remainder"


def test_invalid_xml_is_reported_without_traceback(run, capsys):
    Path("bad.xml").write_bytes(b"<Invalid/>")
    with pytest.raises(SystemExit) as exc:
        run("build", "bad.xml", "-o", "out.bin")
    assert exc.value.code == 2 and not Path("out.bin").exists()
    assert "Error" in capsys.readouterr().err
