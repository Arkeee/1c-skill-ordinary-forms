"""Generate the evidence table using synthetic forms and optional local exports."""

from collections import Counter
from concurrent.futures import ProcessPoolExecutor
from contextlib import redirect_stderr
from pathlib import Path
import argparse
import io
import tempfile
from types import SimpleNamespace
import xml.etree.ElementTree as ET

from lxml import etree

from onec_ordinary_forms.audit import form_paths
from onec_ordinary_forms.cli import CONTROL_EVENT_NAME_BY_TYPE_AND_ID, build_bin, write_pretty_xml
from onec_ordinary_forms.ordinary_stream import control_type_from_xml_tag
from onec_ordinary_forms.quick import controls, load_xml
from onec_ordinary_forms.ordinary_properties import PLATFORM_PALETTE

# Platform identifiers are data. Only map fields with a corresponding model meaning.
FIELDS = dict(line.split() for line in """
Заголовок Title
Подсказка ToolTip
Рамка Border
ЦветРамки BorderColor
ЦветФона BackColor
ЦветТекста TextColor
Шрифт Font
Доступность Enabled
ТолькоПросмотр ReadOnly
Картинка Picture
Кнопки Buttons
СочетаниеКлавиш Shortcut
ПоложениеКартинки PicturePosition
РазмерКартинки PictureSize
МногострочныйРежим MultiLine
ГоризонтальноеПоложение HorizontalAlign
ВертикальноеПоложение VerticalAlign
КнопкаВыбора ChoiceButton
КнопкаОткрытия OpenButton
КнопкаОчистки ClearButton
КнопкаСпискаВыбора ChoiceListButton
СписокВыбора ChoiceList
РежимПароля PasswordMode
АвтоОтметкаНезаполненного AutoMarkIncomplete
АвтоВыборНезаполненного AutoSelectIncomplete
РежимВыбораИзСписка ChoiceMode
Гиперссылка Hyperlink
ПервыйВГруппе FirstInGroup
ВыбираемоеЗначение SelectedValue
АвтоЗаполнение Autofill
Страницы Pages
ОтображениеЗакладок PagesRepresentation
ГоризонтальныеЛинии HorizontalLines
ВертикальныеЛинии VerticalLines
Колонки Columns
Шапка Header
Подвал Footer
ФиксацияСлева LeftFixedColumns
ФиксацияСправа RightFixedColumns
ЧередованиеЦветовСтрок AlternateRowColors
ИзменятьСоставСтрок AllowChangeRows
ИзменятьНастройкуКолонок AllowColumnSetup
ИзменятьПозициюКолонок AllowChangeColumnOrder
АвтоВводНовойСтроки AutoInsertNewRow
ГоризонтальнаяПолосаПрокрутки HorizontalScrollBar
ВертикальнаяПолосаПрокрутки VerticalScrollBar
РежимВводаСтрок InputRowsMode
РежимВыделения SelectionMode
МаксимальноеЗначение MaximumValue
МинимальноеЗначение MinimumValue
Ориентация Orientation
Шаг Step
БольшойШаг BigStep
ШагРазметки MarkStep
ОтображатьПроценты ShowPercent
СтильОтображения DisplayStyle
CLSID Clsid
Состояние State
ПоддержкаМасштаба ScaleSupport
МаксимальнаяВысота MaxHeight
МаксимальнаяШирина MaxWidth
АвтоМаксимальнаяШирина AutoMaxWidth
АвтоМаксимальнаяВысота AutoMaxHeight
РастягиватьПоВертикали VerticalStretch
РастягиватьПоГоризонтали HorizontalStretch
ЦветТекстаКнопки ButtonTextColor
ЦветФонаКнопки ButtonBackColor
ЦветФонаПоля FieldBackColor
РазрешитьПеретаскивание AllowDrag
РазрешитьНачалоПеретаскивания AllowDragStart
""".strip().splitlines())

VALUES = {"Title": "Sample", "ToolTip": "Hint", "Border": "0", "MinimumValue": "3",
          "MaximumValue": "81", "Step": "3", "BigStep": "12", "MarkStep": "2",
          "Orientation": "0", "DisplayStyle": "1", "PagesRepresentation": "bottom",
          "MaxHeight": "90", "MaxWidth": "150", "SelectedValue": "1"}


def observed(path):
    counts = Counter()
    for node in controls(load_xml(path)):
        counts.update((node.tag, child.tag) for child in node)
        counts.update((node.tag, "@" + e.get("name", "")) for e in node.findall("Events/Event"))
    return counts


def set_field(node, field, value):
    if field.startswith("@"):
        events = ET.SubElement(node, "Events")
        ET.SubElement(events, "Event", name=field[1:]).text = value
        return
    child = node.find(field)
    if child is None:
        child = ET.SubElement(node, field)
    if field in ("Title", "ToolTip"):
        child.clear()
        child = ET.SubElement(child, "Item", lang="ru")
    if field == "SelectedValue":
        child.set("type", "B")
    child.text = value


def read_field(node, field):
    if field.startswith("@"):
        return node.findtext(f"Events/Event[@name='{field[1:]}']")
    return node.findtext(field + ("/Item" if field in ("Title", "ToolTip") else ""))


def probe(tag, field, value, folder, edit):
    root = ET.fromstring('<Form version="0.1"><Width>300</Width><Height>200</Height>'
                         '<Pages><Page name="Main"/></Pages></Form>')
    node = ET.SubElement(root.find("Pages/Page"), tag, name="SampleControl", id="1")
    ET.SubElement(node, "Position", left="5", top="5", width="160", height="90")
    if tag == "Panel":
        ET.SubElement(ET.SubElement(node, "Pages"), "Page", name="Tab")
    args = SimpleNamespace(xml=folder/"Form.xml", out_bin=folder/"base.bin", base=None,
                           asset_root=None, verify=True, allow_layout_loss=False)
    try:
        with redirect_stderr(io.StringIO()):
            if edit:
                write_pretty_xml(root, args.xml)
                build_bin(args)
                root = load_xml(args.out_bin)
                node = root.find("Pages/Page/" + tag)
                args.base, args.out_bin = args.out_bin, folder/"changed.bin"
                if read_field(node, field) == value:
                    return "default"
            set_field(node, field, value)
            write_pretty_xml(root, args.xml)
            build_bin(args)
            saved = load_xml(args.out_bin).find("Pages/Page/" + tag)
            if saved is None or read_field(saved, field) != value:
                return "mismatch"
            if field.startswith("@"):
                event = saved.find(f"Events/Event[@name='{field[1:]}']")
                if CONTROL_EVENT_NAME_BY_TYPE_AND_ID.get((control_type_from_xml_tag(tag), event.get("id"))) != field[1:]:
                    return "name-only"
            return "pass"
    except (ValueError, SystemExit, etree.LxmlError):
        return "rejected"


def rows(counts, folder):
    for tag, control in sorted(PLATFORM_PALETTE.items()):
        for section in ("properties", "events"):
            for member in control[section]:
                name = member["name"]
                event = section == "events"
                field = "@" + name if event else FIELDS.get(name)
                value = "ProbeHandler" if event else VALUES.get(field)
                if field and member.get("type") == "Булево":
                    value = "false" if field in ("Enabled", "Header", "HorizontalLines", "VerticalLines",
                        "AllowChangeRows", "ChoiceButton", "ClearButton", "Autofill") else "true"
                result = [probe(tag, field, value, folder, edit) for edit in (False, True)] if value else ["-", "-"]
                if result[1] == "default" and result[0] == "pass":
                    result[0] = "default"
                yield [tag, "event" if event else "property", name, field or "-",
                       str(counts[tag, field]) if field else "-", value or "-", *result]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("export", type=Path)
    parser.add_argument("--jobs", type=int, default=4)
    parser.add_argument("-o", type=Path, required=True)
    args = parser.parse_args()
    paths = list(form_paths(args.export))
    if not paths:
        parser.error("No Form.bin files")
    counts = Counter()
    with ProcessPoolExecutor(args.jobs) as pool:
        for result in pool.map(observed, paths, chunksize=8):
            counts.update(result)
    with tempfile.TemporaryDirectory() as work:
        data = list(rows(counts, Path(work)))
    print(len(paths), len(data), Counter(r[-2] for r in data), Counter(r[-1] for r in data))
    write_matrix(args.o, data, len(paths))


def write_matrix(output, data, file_count):
    header = f"""# Control palette evidence

Read counts are occurrences in XML dumps of {file_count} files. They include inferred names
and defaults. Zero means no observation. A dash means no mapping or no safe fixture.
Create and edit use separate one-control fixtures. A pass requires a verified build and
the indicated value after a fresh dump. Edit adds or replaces the property on a dumped
base. Default means the baseline already had the tested value. Rejected includes
unsupported fixtures and schema failures. Mismatch means the value was missing or changed.
Event probes use a neutral handler name. A name-only result retains the handler and event
name but lacks a matching explicit event ID mapping. The source palette repeats the
choice button picture property for ChoiceField and InputField. Both rows are retained.
No handler execution or platform acceptance
is implied. Platform identifiers retain their original language.

| Control | Kind | Platform member | XML | Read | Sample | Create | Edit |
|---|---|---|---|---:|---|---|---|
"""
    output.write_text(header + "".join("| " + " | ".join(r) + " |\n" for r in data), encoding="utf-8")


if __name__ == "__main__":
    main()
