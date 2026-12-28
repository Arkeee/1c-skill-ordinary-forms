import unittest
import base64
import json
import xml.etree.ElementTree as ET
from datetime import datetime
from pathlib import Path
from struct import pack, unpack
from tempfile import TemporaryDirectory
from types import SimpleNamespace

from onec_ordinary_forms import __version__, build_form_bin, dump_form_bin, validate_form_xml
from onec_ordinary_forms.corpus import build_corpus_report, classify_exported_forms
from onec_ordinary_forms.cli import (
    build_bin,
    add_back_color,
    add_border_color,
    add_chart_properties,
    add_command_bar_button_descriptor,
    add_command_bar_buttons,
    add_geometry,
    add_picture_decoration_serialization_profile,
    add_font,
    add_form_properties,
    add_root_panel_base_color_node,
    add_text_color,
    add_pivot_chart_properties,
    child_page_index,
    find_base_info_record,
    format_xml_file,
    panel_pages_from_raw,
    pretty_xml_bytes,
    schema_path,
    validate_xml_file,
)
from onec_ordinary_forms.formbin import (
    CONTAINER_HEADER_SIZE,
    _read_document,
    build_form_bin_container,
    datetime_to_container_ticks,
    pack_form_bin,
    parse_form_bin_container,
    unpack_form_bin,
)
from onec_ordinary_forms.bracket import extract_control_index_from_bracket
from onec_ordinary_forms.liststream import dumps, dumps_list_out_stream, parse_list_stream_document
from onec_ordinary_forms.ordinary_model import parse_ordinary_form_model
from onec_ordinary_forms.ordinary_platform import ordinary_control_type
from onec_ordinary_forms.ordinary_platform import (
    PLATFORM_TRANSFER_RECORD_SIZE,
    PlatformCompositeFlagRecord,
    PlatformTransferRecord,
    pack_platform_transfer_records,
    parse_platform_composite_flag_registry,
    platform_composite_flag_registry,
    unpack_platform_transfer_records,
)
from onec_ordinary_forms.ordinary_properties import COMMAND_BAR_BUTTON_DESCRIPTOR, ORDINARY_CONTROL_DESCRIPTORS
from onec_ordinary_forms.ordinary_stream import (
    CORE_CONTROL_INFO_DESCRIPTORS,
    PLATFORM_CONTROL_FORMAT_IDS,
    VALUE_TABLE_TYPE_UUID,
    apply_geometry_bindings_to_raw,
    attribute_record_from_xml,
    auto_assign_missing_ids,
    color_record_from_xml,
    command_bar_control_info,
    extended_base_info_record_from_xml,
    form_stream_from_object_xml,
    geometry_stream_from_xml,
    type_pattern_from_xml,
)
from onec_ordinary_forms.value_codec import clean_atom, quote_atom
from onec_ordinary_forms.pipeline import dump_form_bin_to_xml


class CliSmokeTest(unittest.TestCase):
    def test_version_is_present(self) -> None:
        self.assertRegex(__version__, r"^\d+\.\d+\.\d+(?:(?:a|b|rc)\d+)?$")
        project = Path(__file__).resolve().parents[1] / "pyproject.toml"
        self.assertIn(f'version = "{__version__}"', project.read_text(encoding="utf-8").splitlines())

    def test_list_stream_strings_do_not_treat_backslash_as_escape(self) -> None:
        document = parse_list_stream_document('{"A:\\\\",{"B:\\\\"}}')

        self.assertEqual(document.value, ['"A:\\\\"', ['"B:\\\\"']])

    def test_bundled_schema_paths_include_configuration(self) -> None:
        self.assertTrue(schema_path("OrdinaryForm.xsd").is_file())
        self.assertTrue(schema_path("PlatformConfigStructure.xsd").is_file())

    def test_public_import_wrappers_dump_validate_and_build(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "Form.bin"
            source.write_bytes(build_form_bin_container(b'{{"MainCaption",1,1,{"ru","Main"}}}', b"module"))
            xml = root / "Forms" / "Form" / "Ext" / "Form.xml"
            rebuilt = root / "rebuilt.bin"

            from onec_ordinary_forms import build_form_bin, dump_form_bin, validate_form_xml

            dump_form_bin(source, xml)
            validate_form_xml(xml)
            build_form_bin(xml, rebuilt)

            rebuilt_files = {file.name: file.payload for file in parse_form_bin_container(rebuilt.read_bytes()).files}
            self.assertEqual(rebuilt_files["module"], b"\xef\xbb\xbf" + b"module")
            self.assertIn(b"Main", rebuilt_files["form"])

    def test_geometry_writer_preserves_raw_list_anchors(self) -> None:
        position = ET.fromstring(
            """
            <Position left="0" top="0" right="10" bottom="10">
              <Bindings>
                <Binding coordinate="left" mode="3">
                  <From value="1"/>
                  <To relation="rawList" count="3">
                    <Value index="1" kind="integer">3</Value>
                    <Value index="2" kind="list" count="1">
                      <Value index="1" kind="integer">0</Value>
                    </Value>
                    <Value index="3" kind="string">Anchor</Value>
                  </To>
                </Binding>
              </Bindings>
            </Position>
            """
        )

        geometry = geometry_stream_from_xml("InputField", position)

        self.assertEqual(geometry[8], ["3", "1", ["3", ["0"], "Anchor"]])

    def test_gantt_chart_and_track_bar_events_are_serialized(self) -> None:
        root = ET.fromstring(
            """<Form>
              <Title><Item lang="ru">Main</Item></Title>
              <Pages>
                <Page name="Main">
                  <TrackBar name="Месяц" id="1">
                    <Events><Event name="ПриИзменении">МесяцПриИзменении</Event></Events>
                  </TrackBar>
                  <GanttChart name="ДиаграммаГанта" id="2">
                    <Events><Event name="ПриОкончанииРедактированияИнтервала">ДиаграммаГантаПриОкончанииРедактированияИнтервала</Event></Events>
                  </GanttChart>
                </Page>
              </Pages>
            </Form>"""
        )

        form_text = form_stream_from_object_xml(root).decode("utf-8-sig")
        stream = parse_list_stream_document(form_text).value
        track = self._find_control(stream, "6c06cd5d-8481-4b6f-a90a-7a97a8bb8bef")
        gantt = self._find_control(stream, "e5fdc112-5c84-4a16-9728-72b85692b6e2")

        self.assertIn('"МесяцПриИзменении"', dumps(track))
        self.assertIn('"ДиаграммаГантаПриОкончанииРедактированияИнтервала"', dumps(gantt))

    def test_dump_build_preserves_container_ticks_via_xml_attributes(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "Form.bin"
            xml = root / "Form.xml"
            rebuilt = root / "rebuilt.bin"
            ticks = datetime_to_container_ticks(datetime(2024, 1, 2, 3, 4, 5))
            source.write_bytes(
                build_form_bin_container(
                    b'{{"MainCaption",1,1,{"ru","Main"}}}',
                    b"module",
                    file_times={"form": (ticks, ticks), "module": (ticks, ticks)},
                )
            )

            from onec_ordinary_forms.cli import build_bin, dump_bin

            dump_bin(type("Args", (), {"bin": str(source), "out": str(xml), "metadata_json": None})())
            xml_text = xml.read_text(encoding="utf-8")
            self.assertIn(f'containerCreatedTicks="{ticks}"', xml_text)
            self.assertIn(f'containerModifiedTicks="{ticks}"', xml_text)
            self.assertFalse((root / "Form" / "Form.bin.container.json").exists())
            build_bin(type("Args", (), {"xml": str(xml), "out_bin": str(rebuilt), "asset_root": None})())

            files = {file.name: file for file in parse_form_bin_container(rebuilt.read_bytes()).files}
            self.assertEqual(files["form"].created, ticks)
            self.assertEqual(files["form"].modified, ticks)
            self.assertEqual(files["module"].created, ticks)
            self.assertEqual(files["module"].modified, ticks)

    def test_ordinary_palette_describes_all_known_controls(self) -> None:
        self.assertEqual(len(ORDINARY_CONTROL_DESCRIPTORS), 27)
        self.assertEqual(ORDINARY_CONTROL_DESCRIPTORS["ActiveXControl"].platform_name, "ЭлементУправленияActiveX")
        self.assertIn("Title", ORDINARY_CONTROL_DESCRIPTORS["Label"].properties)
        self.assertIn("ChoiceButton", ORDINARY_CONTROL_DESCRIPTORS["InputField"].properties)
        self.assertIn("RegulationButton", ORDINARY_CONTROL_DESCRIPTORS["InputField"].properties)
        self.assertIn("ChoiceList", ORDINARY_CONTROL_DESCRIPTORS["ChoiceField"].properties)
        self.assertEqual(ORDINARY_CONTROL_DESCRIPTORS["Image"].xml_tag, "PictureDecoration")
        self.assertEqual(ORDINARY_CONTROL_DESCRIPTORS["ProgressBar"].platform_name, "Индикатор")
        self.assertEqual(ORDINARY_CONTROL_DESCRIPTORS["Dendrogram"].platform_name, "Дендрограмма")
        self.assertEqual(COMMAND_BAR_BUTTON_DESCRIPTOR.platform_name, "КнопкаКоманднойПанели")

    def test_ordinary_palette_uses_platform_members_from_82_help(self) -> None:
        button = ORDINARY_CONTROL_DESCRIPTORS["Button"]
        input_field = ORDINARY_CONTROL_DESCRIPTORS["InputField"]
        table = ORDINARY_CONTROL_DESCRIPTORS["Table"]

        self.assertIn("Нажатие", {event.name for event in button.platform_events})
        self.assertIn("ПриИзменении", {event.name for event in input_field.platform_events})
        self.assertIn("НачалоВыбора", {event.name for event in input_field.platform_events})
        self.assertIn("ПриВыводеСтроки", {event.name for event in table.platform_events})
        self.assertIn("КнопкаВыбора", {prop.name for prop in input_field.platform_properties})
        self.assertIn("АвтоВводНовойСтроки", {prop.name for prop in table.platform_properties})

    def test_activex_control_roundtrips_typed_state(self) -> None:
        root = ET.fromstring(
            """
            <Form version="1" containerCreatedTicks="0" containerModifiedTicks="0">
              <Title><Item lang="ru">Тест</Item></Title>
              <Width>800</Width>
              <Height>600</Height>
              <Pages>
                <Page name="Страница1">
                  <ActiveXControl name="ЭлементУправления1" id="42">
                    <Position left="95" top="64" right="736" bottom="507"/>
                    <Clsid>ca8a9780-280d-11cf-a24d-444553540000</Clsid>
                    <State>
                      <StateBlob slot="1" encoding="base64">AA4AAEBCAADJLQAA</StateBlob>
                      <StateBlob slot="2" encoding="base64">AQAJAAADHQAAAAAABQAAAAAAAwAAAB4ABQAAAAsCAAAAAAUAAAAMArsBgQIEAAAAJwH//wMAAAAAAA==</StateBlob>
                    </State>
                  </ActiveXControl>
                </Page>
              </Pages>
            </Form>
            """
        )
        stream = parse_list_stream_document(form_stream_from_object_xml(root).decode("utf-8-sig")).value
        controls = stream[1][2][2]
        self.assertEqual(controls[1][0], "621e95f1-064f-11d4-9400-008048da11f9")
        self.assertEqual(controls[1][2][1], "ca8a9780-280d-11cf-a24d-444553540000")
        self.assertEqual(controls[1][2][4][0], "#base64:AA4AAEBCAADJLQAA")
        payload = controls[1][2][8][0].replace("#base64:", "").replace("\r", "").replace("\n", "")
        self.assertEqual(base64.b64decode(payload)[:4], b"\x01\x00\x09\x00")

    def test_panel_info_uses_page_count_profile(self) -> None:
        root = ET.fromstring(
            """
            <Form version="1" containerCreatedTicks="0" containerModifiedTicks="0">
              <Title><Item lang="ru">Тест</Item></Title>
              <Width>800</Width>
              <Height>600</Height>
              <Pages>
                <Page name="Страница1">
                  <Panel name="Панель1" id="4">
                    <Position left="8" top="33" right="760" bottom="560" width="752" height="527"/>
                    <Pages>
                      <Page name="Страница1">
                        <ActiveXControl name="ЭлементУправления1" id="42">
                          <Position left="16" top="48" right="360" bottom="260"/>
                          <Clsid>ca8a9780-280d-11cf-a24d-444553540000</Clsid>
                        </ActiveXControl>
                      </Page>
                    </Pages>
                  </Panel>
                </Page>
              </Pages>
            </Form>
            """
        )
        stream = parse_list_stream_document(form_stream_from_object_xml(root).decode("utf-8-sig")).value
        panel_info = stream[1][2][2][1][2][1]

        self.assertEqual(panel_info[0][17], "1")
        self.assertEqual(panel_info[2:8], ["0"] * 6)
        state_table = next(
            item
            for item in panel_info
            if isinstance(item, list) and item and item[0] == "1" and len(item) > 2 and item[1] == "1"
        )
        self.assertEqual(state_table[1], "1")
        self.assertEqual(panel_info.count("4294967295"), 1)

    def test_platform_control_guids_drive_item_types(self) -> None:
        self.assertEqual(ordinary_control_type("0fc7e20d-f241-460c-bdf4-5ad88e5474a5"), "Label")
        self.assertEqual(ordinary_control_type("6ff79819-710e-4145-97cd-1618da79e3e2"), "Button")
        self.assertEqual(ordinary_control_type("151ef23e-6bb2-4681-83d0-35bc2217230c"), "Image")
        self.assertEqual(ordinary_control_type("09ccdc77-ea1a-4a6d-ab1c-3435eada2433"), "Panel")
        self.assertEqual(ordinary_control_type("621e95f1-064f-11d4-9400-008048da11f9"), "ActiveXControl")
        self.assertEqual(ordinary_control_type("381ed624-9217-4e63-85db-c4c3cb87daae"), "InputField")
        self.assertEqual(ordinary_control_type("e69bf21d-97b2-4f37-86db-675aea9ec2cb"), "CommandBar")
        self.assertEqual(ordinary_control_type("35af3d93-d7c7-4a2e-a8eb-bac87a1a3f26"), "CheckBox")
        self.assertEqual(ordinary_control_type("6c06cd5d-8481-4b6f-a90a-7a97a8bb8bef"), "TrackBar")
        self.assertEqual(ordinary_control_type("e3c063d8-ef92-41be-9c89-b70290b5368b"), "CalendarField")
        self.assertEqual(ordinary_control_type("14c4a229-bfc3-42fe-9ce1-2da049fd0109"), "TextDocumentField")
        self.assertEqual(ordinary_control_type("a26da99e-184a-4823-b0d6-62816d38dc4e"), "PivotChart")
        self.assertEqual(ordinary_control_type("ad37194e-555e-4305-b718-5dca84baf145"), "GeographicalSchemaField")
        self.assertEqual(ordinary_control_type("b1db1f86-abbb-4cf0-8852-fe6ae21650c2"), "ProgressBar")
        self.assertEqual(ordinary_control_type("42248403-7748-49da-b782-e4438fd7bff3"), "GraphicalSchemaField")
        self.assertEqual(ordinary_control_type("e5fdc112-5c84-4a16-9728-72b85692b6e2"), "GanttChart")
        self.assertEqual(ordinary_control_type("984981b1-622d-4ebc-94f7-885f0cdfb59a"), "Dendrogram")

    def test_platform_transfer_records_use_confirmed_16_byte_layout(self) -> None:
        records = [
            PlatformTransferRecord(1, 2, 3, 4),
            PlatformTransferRecord(0x10, 0x20, 0x30, 0x40),
        ]

        payload = pack_platform_transfer_records(records)

        self.assertEqual(len(payload), 4 + len(records) * PLATFORM_TRANSFER_RECORD_SIZE)
        self.assertEqual(unpack_platform_transfer_records(payload), records)
        with self.assertRaises(ValueError):
            unpack_platform_transfer_records(payload + b"\x00")

    def test_platform_composite_flag_registry_matches_list_stream_shape(self) -> None:
        records = [
            PlatformCompositeFlagRecord("1:48312c09-257f-4b29-b280-284dd89efc1e", True),
            PlatformCompositeFlagRecord("2:e5cabe59-d992-4d31-8086-3116931aff81", False),
        ]

        registry = platform_composite_flag_registry(records)

        self.assertEqual(registry, ["0", "2", ["1:48312c09-257f-4b29-b280-284dd89efc1e", "1"], ["2:e5cabe59-d992-4d31-8086-3116931aff81", "0"]])
        self.assertEqual(parse_platform_composite_flag_registry(registry), ("0", records))
        self.assertEqual(parse_platform_composite_flag_registry(dumps_list_out_stream(registry)), ("0", records))
        with self.assertRaises(ValueError):
            parse_platform_composite_flag_registry(["0", "2", [records[0].composite_id, "1"]])

    def test_pivot_chart_dump_uses_typed_field_and_source_wrappers(self) -> None:
        presentation = ["75", "1", "4", "1", "4", ["4", "0", ["10053120"], "0"], ["4", "0", ["0"], "1", "2", "0", "e5cabe59-d992-4d31-8086-3116931aff81", "0"], "3", ["1", "1", ['"ru"', '"Dimension"']], "1", "0", "0", "2"]
        presentation.extend(["0"] * (206 - len(presentation)))
        presentation.extend([['"N"', "2"], ['"U"'], '"A\r\nB\r\n2"'])
        item_data = {
            "raw": [
                "a26da99e-184a-4823-b0d6-62816d38dc4e",
                "70",
                ["3", ["0", ["11"], presentation]],
            ],
        }
        node = ET.Element("PivotChart")

        add_pivot_chart_properties(node, {"type": "PivotChart"}, item_data)

        self.assertEqual(node.findtext("PivotChartKind"), "4")
        field = node.find("Fields/Field")
        self.assertIsNotNone(field)
        self.assertEqual(field.get("role"), "dimension")
        self.assertEqual(field.get("title"), "Dimension")
        self.assertEqual(field.get("enabled"), "true")
        self.assertEqual(field.get("color"), "10053120")
        point = node.find("SourceData/Point")
        self.assertIsNotNone(point)
        self.assertEqual(point.get("valueType"), "N")
        self.assertEqual(point.get("value"), "2")
        self.assertEqual(point.text, "A\r\nB\r\n2")

    def test_chart_dump_uses_typed_chart_kind(self) -> None:
        item_data = {
            "raw": [
                "a8b97779-1a4b-4059-b09c-807f86d2a461",
                "39",
                ["11"],
                ["75", "1", "0", "1", "0", "0", "0", "3", ["1", "1", ['"ru"', '"Chart"']], "0", "0", "0", "1", ['"U"'], ['"U"'], "0", "1", "0", "-1", "0", "6"],
            ],
        }
        node = ET.Element("Chart")

        add_chart_properties(node, {"type": "Chart"}, item_data)

        self.assertEqual(node.findtext("ChartKind"), "6")

    def test_ordinary_model_keeps_control_tables_together(self) -> None:
        form = [
            "27",
            [
                "18",
                [["1", "1", ['"ru"', '"Main"']], "2", "4294967295"],
                [
                    "09ccdc77-ea1a-4a6d-ab1c-3435eada2433",
                    "10",
                    [
                        "1",
                        [
                            [
                                "19",
                                "1",
                                ["4", "4", ["0"], "4"],
                                ["4", "4", ["0"], "4"],
                                ["8", "3", "0", "1", "100"],
                                "0",
                                ["4", "4", ["0"], "4"],
                                ["4", "4", ["0"], "4"],
                                ["4", "4", ["0"], "4"],
                                ["4", "3", ["-7"], "3"],
                                ["4", "3", ["-21"], "3"],
                                ["3", "0", ["0"], "0", "0", "0", "48312c09-257f-4b29-b280-284dd89efc1e"],
                                ["1", "0"],
                                "0",
                                "0",
                                "100",
                                "2",
                                "1",
                                "1",
                                "2",
                                ["4", "4", ["0"], "4"],
                            ],
                            "26",
                            "0",
                            "0",
                            "0",
                            "0",
                            "0",
                            "0",
                            ["10", "1"],
                            "1",
                            "1",
                            ["1", "1", ["6", ["1", "1", ['"ru"', '"State"']], ["10"], "-1", "1", "1", '"State"', "1"]],
                            "1",
                            "1",
                            "0",
                            "4",
                            ["2", "6", "1", "1", "1", "0", "0", "0", "0"],
                            "0",
                            "4294967295",
                            "5",
                            "64",
                            "0",
                            ["4", "4", ["0"], "4"],
                            "0",
                            "0",
                            "57",
                            "0",
                            "0",
                        ],
                        ["0"],
                    ],
                    ["8", "1", "2", "3", "4"],
                    ["14", '"Panel"', "4294967295", "0", "0", "0"],
                    [
                        "1",
                        [
                            "0fc7e20d-f241-460c-bdf4-5ad88e5474a5",
                            "11",
                            ["3", [["19"], "11", ["1", "1", ['"ru"', '"Hello"']]], ["0"]],
                            ["8", "5", "6", "7", "8"],
                            ["14", '"Greeting"', "4294967295", "0", "0", "0"],
                            ["0"],
                        ],
                    ],
                ],
            ],
        ]

        model = parse_ordinary_form_model(form)

        self.assertEqual(len(model.controls), 1)
        panel = model.controls[0]
        self.assertEqual(panel.type, "Panel")
        self.assertEqual(panel.declared_child_count, 1)
        self.assertEqual(panel.actual_child_count, 1)
        self.assertEqual(panel.state_count, 1)
        self.assertEqual(panel.position_record_count, 1)
        self.assertEqual(panel.children[0].type, "Label")
        self.assertEqual(panel.children[0].title, "Hello")

    def test_scan_corpus_uses_portable_paths(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "nested" / "sample_obychnaya.epf"
            source.parent.mkdir()
            source.write_bytes(b"epf")

            report = build_corpus_report(root)

        self.assertEqual(report["totalExternalFiles"], 1)
        self.assertEqual(report["files"][0]["file"], "nested/sample_obychnaya.epf")
        self.assertEqual(report["files"][0]["kind"], "externalDataProcessor")
        self.assertGreater(report["files"][0]["candidateScore"], 0)
        self.assertEqual(report["root"], "<input-root>")

    def test_classify_exported_ordinary_form(self) -> None:
        with TemporaryDirectory() as temp_dir:
            form_dir = Path(temp_dir) / "ExternalDataProcessors" / "Tool" / "Forms" / "Form" / "Ext" / "Form"
            form_dir.mkdir(parents=True)
            (form_dir / "form").write_text('{"ru","Title"}', encoding="utf-8")
            (form_dir / "Form.bin").write_bytes(b"bin")
            (form_dir / "Module.bsl").write_text("", encoding="utf-8")
            picture = form_dir / "Items" / "Image" / "Picture.gif"
            picture.parent.mkdir(parents=True)
            picture.write_bytes(b"GIF89a")

            forms = classify_exported_forms(Path(temp_dir))

        self.assertEqual(len(forms), 1)
        self.assertEqual(forms[0].classification, "ordinary")
        self.assertTrue(forms[0].module)
        self.assertEqual(forms[0].picture_files, ["Items/Image/Picture.gif"])

    def test_form_bin_unpack_pack_round_trip(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "Form.bin"
            source.write_bytes(build_form_bin_container(b"form", b"module", toc_padding=b"toc-slack"))

            parts = root / "parts"
            unpack_form_bin(source, parts)
            rebuilt = root / "rebuilt.bin"
            pack_form_bin(parts, rebuilt)

            self.assertEqual(rebuilt.read_bytes(), source.read_bytes())
            self.assertEqual((parts / "Module.bsl").read_bytes(), b"\xef\xbb\xbf" + b"module")
            self.assertEqual((parts / "Form.xml").read_bytes(), b"form")

    def test_form_bin_container_writes_large_form_as_platform_single_block(self) -> None:
        form = b"x" * (0xA000 + 17)
        data = build_form_bin_container(form, b"module")
        container = parse_form_bin_container(data)

        self.assertEqual({file.name: file.payload for file in container.files}["form"], form)
        self.assertIn(f"{len(form):08x} {len(form):08x}".encode("ascii"), data)
        self.assertNotIn(f"{len(form):08x} 0000a000".encode("ascii"), data)

    def test_form_bin_container_uses_platform_document_order(self) -> None:
        form = b"x" * (0xA000 + 16)
        data = build_form_bin_container(form, b"module")
        toc = _read_document(data, CONTAINER_HEADER_SIZE)
        form_descriptor_offset, form_data_offset, form_marker = unpack("<3i", toc[:12])
        module_descriptor_offset, module_data_offset, marker = unpack("<3i", toc[12:24])

        self.assertEqual(form_marker, 0x7FFFFFFF)
        self.assertEqual(marker, 0x7FFFFFFF)
        self.assertLess(form_descriptor_offset, module_descriptor_offset)
        self.assertLess(module_descriptor_offset, module_data_offset)
        self.assertLess(module_data_offset, form_data_offset)
        self.assertEqual({file.name: file.payload for file in parse_form_bin_container(data).files}["form"], form)

    def test_form_bin_unpack_assembles_descriptor_split_streams(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "Form.bin"
            form = b'\xef\xbb\xbf{1,2}'
            module = b'\xef\xbb\xbf// module\r\n'
            source.write_bytes(build_form_bin_container(form, module))

            parts = root / "parts"
            unpack_form_bin(source, parts)
            rebuilt = root / "rebuilt.bin"
            pack_form_bin(parts, rebuilt)

            self.assertEqual(rebuilt.read_bytes(), source.read_bytes())
            self.assertEqual((parts / "Form.xml").read_bytes(), form)
            self.assertEqual((parts / "Module.bsl").read_bytes(), module)

    def test_form_bin_unpack_detects_bom_bracket_with_invalid_text_bytes(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "Form.bin"
            form = b'\xef\xbb\xbf{1,"\xff"}'
            module = b'\xef\xbb\xbf// module\r\n'
            source.write_bytes(build_form_bin_container(form, module))

            parts = root / "parts"
            unpack_form_bin(source, parts)

            self.assertEqual((parts / "Form.xml").read_bytes(), form)
            self.assertEqual((parts / "Module.bsl").read_bytes(), module)

    def test_list_stream_parser_preserves_trailing_text_boundary(self) -> None:
        document = parse_list_stream_document('{1,{"ru","Main"}}\n// module tail', allow_trailing=True)

        self.assertEqual(document.value, ["1", ['"ru"', '"Main"']])
        self.assertEqual(document.trailing, "// module tail")
        self.assertEqual(dumps(document.value), '{1,{"ru","Main"}}')

    def test_list_stream_parser_accepts_square_brackets_as_lists(self) -> None:
        document = parse_list_stream_document('[1,{"x","y"}]')

        self.assertEqual(document.value, ["1", ['"x"', '"y"']])
        self.assertEqual(dumps(document.value), '{1,{"x","y"}}')

    def test_list_out_stream_writer_uses_platform_crlf_layout(self) -> None:
        document = parse_list_stream_document('{1,{"ru","Main"},{2,{0},4}}')

        self.assertEqual(
            dumps_list_out_stream(document.value),
            '{1,\r\n{"ru","Main"},\r\n{2,\r\n{0},4}\r\n}',
        )

    def test_patch_geometry_ignores_slots_outside_binding_block(self) -> None:
        for tag, upper in (("Binding", 6), ("DimensionBinding", 4)):
            for slot in (-1, 0, upper + 1):
                with self.subTest(tag=tag, slot=slot):
                    position = ET.fromstring(
                        f'<Position><Bindings><{tag} slot="{slot}"/></Bindings></Position>'
                    )
                    original = list(map(str, range(20)))
                    geometry = original.copy()
                    apply_geometry_bindings_to_raw(position, geometry)
                    self.assertEqual(geometry, original)

    def test_geometry_dimension_binding_round_trips_as_dimension_record(self) -> None:
        geometry = ET.fromstring(
            """
            <Position>
              <Bindings>
                <DimensionBinding dimension="height" mode="0" target="self" targetId="20" side="bottom"/>
              </Bindings>
            </Position>
            """
        )
        raw_geometry = ["8", "1", "2", "3", "4", "1", ["0"], ["0"], ["0"], ["0"], ["0"], ["0"], "0", "0", "0", "0", "0"]

        apply_geometry_bindings_to_raw(geometry, raw_geometry)

        self.assertEqual(raw_geometry[13], ["0", "20", "1"])

    def test_geometry_writer_preserves_compact_two_dimension_profile(self) -> None:
        position = ET.fromstring(
            """
            <Position left="0" top="0" right="0" bottom="0">
              <Bindings>
                <Binding coordinate="top" value="155"/>
                <Binding coordinate="bottom" value="138"/>
                <Binding coordinate="left" value="21"/>
                <Binding coordinate="right" value="0"/>
                <Binding coordinate="verticalCenter" value="1"/>
                <Binding coordinate="horizontalCenter" value="1"/>
                <DimensionBinding dimension="height" value="0"/>
                <DimensionBinding dimension="minHeight" value="1"/>
              </Bindings>
            </Position>
            """
        )

        raw_geometry = geometry_stream_from_xml("Panel", position, page_index=0, page_order=13)

        self.assertEqual(raw_geometry, ["3", "0", "0", "0", "0", "13", "155", "138", "21", "0", "1", "1", "0", "0", "1"])

    def test_platform_control_format_ids_are_known(self) -> None:
        self.assertEqual(PLATFORM_CONTROL_FORMAT_IDS["controls"], 0x2500)
        self.assertEqual(PLATFORM_CONTROL_FORMAT_IDS["position"], 0x5500)
        self.assertEqual(PLATFORM_CONTROL_FORMAT_IDS["info"], 0x9D00)

    def test_stream_writer_requires_explicit_control_id(self) -> None:
        root = ET.fromstring(
            """
            <Form version="0.1">
              <Pages>
                <Page name="Main">
                  <Button name="Run"/>
                </Page>
              </Pages>
            </Form>
            """
        )

        with self.assertRaisesRegex(ValueError, "explicit id"):
            form_stream_from_object_xml(root)

    def test_button_action_roundtrips_as_named_xml(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "Form.bin"
            action_uuid = "e1692cc2-605b-4535-84dd-28440238746c"
            bracket = (
                "{"
                '{"MainCaption",1,1,{"ru","Main"}},'
                "{6ff79819-710e-4145-97cd-1618da79e3e2,7,"
                '{1,{1,1,{"ru","Run"}},{3,"RunCommand",' + action_uuid + "}},"
                "{8,1,2,101,22,0,0,0,0,0,0,0,0,0,0,0,0},"
                '{14,"RunButton",4294967295,0,0,0},'
                "{0}}"
                "}"
            ).encode("utf-8")
            source.write_bytes(build_form_bin_container(bracket, b""))

            out = root / "Form.xml"
            from onec_ordinary_forms.cli import build_bin, dump_bin

            dump_bin(type("Args", (), {"bin": str(source), "out": str(out), "metadata_json": None})())
            xml = out.read_text(encoding="utf-8")
            self.assertIn('<Action name="RunCommand" uuid="e1692cc2-605b-4535-84dd-28440238746c"/>', xml)
            validate_xml_file(out)

            rebuilt = root / "rebuilt.bin"
            build_bin(type("Args", (), {"xml": str(out), "out_bin": str(rebuilt), "asset_root": None})())
            rebuilt_files = {file.name: file.payload for file in parse_form_bin_container(rebuilt.read_bytes()).files}
            rebuilt_form = rebuilt_files["form"].decode("utf-8-sig")
            self.assertTrue(rebuilt_files["form"].startswith(b"\xef\xbb\xbf"))
            self.assertTrue(rebuilt_form.startswith("{27,"))
            self.assertIn('"RunCommand"', rebuilt_form)
            self.assertIn("e1692cc2-605b-4535-84dd-28440238746c", rebuilt_form)

    def test_extract_control_index_from_bracket_stream(self) -> None:
        bracket = """
        {
          {"InputValue","Pattern",{"S"}},
          {"MainCaption",1,1,{"ru","Main"}},
          {"InputValue","InputField",0,{0,10,10,200,30,0,{0,{2,0,0,10},{2,-1,6,0}}}}
        }
        """

        control_index = extract_control_index_from_bracket(bracket)

        self.assertEqual(control_index["props"][0]["name"], "InputValue")
        self.assertEqual(control_index["data"]["-pages-"], ["Main"])
        self.assertEqual(control_index["tree"][0]["name"], "InputValue")
        self.assertEqual(control_index["tree"][0]["type"], "InputField")
        self.assertIn("Main/InputValue", control_index["data"])

    def test_extract_control_index_keeps_only_root_page_until_page_groups_are_decoded(self) -> None:
        bracket = """
        {
          {1,1,{"ru","Document title"}},
          {1,1,{"ru","Number:"}},
          {"InputValue","InputField",0,{0,10,10,200,30,0,{0,{2,0,0,10},{2,-1,6,0}}}}
        }
        """

        control_index = extract_control_index_from_bracket(bracket)

        self.assertEqual(control_index["data"]["-pages-"], ["Document title"])

    def test_extract_control_index_ignores_trailing_module_text(self) -> None:
        bracket = """
        {
          {1,1,{"ru","Main"}}
        }
        // trailing module text can be stored after the bracket payload
        Procedure Run()
        EndProcedure
        """

        control_index = extract_control_index_from_bracket(bracket)

        self.assertEqual(control_index["data"]["-pages-"], ["Main"])

    def test_extract_control_index_prefers_metadata_name_and_detects_images(self) -> None:
        bracket = """
        {
          {1,1,{"ru","Main"}},
          {
            {"#base64:R0lGODlhAQABAIAAAP///wAAACH5BAAAAAAALAAAAAABAAEAAAICRAEAOw=="},
            {0,1,2,3,4,0,{0,{2,0,0,1},{2,-1,6,0}}},
            {14,"КартинкаДлительнаяОперация",4294967295,0,0,0}
          }
        }
        """

        control_index = extract_control_index_from_bracket(bracket)

        self.assertEqual(control_index["tree"][0]["name"], "КартинкаДлительнаяОперация")
        self.assertEqual(control_index["tree"][0]["type"], "Image")
        self.assertIn("Main/КартинкаДлительнаяОперация", control_index["data"])

    def test_dump_bin_creates_object_xml(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "Form.bin"
            bracket = (
                "{"
                '{"InputValue","Pattern",{"S"}},'
                '{"MainCaption",1,1,{"ru","Main"}},'
                '{"InputValue","InputField",0,{0,10,10,200,30,0,{0,{2,0,0,10},{2,-1,6,0}}}}'
                "}"
            ).encode("utf-8")
            module = b"Procedure Run()\nEndProcedure\n"
            source.write_bytes(build_form_bin_container(bracket, module))

            out = root / "Form.xml"
            from onec_ordinary_forms.cli import dump_bin

            dump_bin(type("Args", (), {"bin": str(source), "out": str(out), "metadata_json": None})())

            xml = out.read_text(encoding="utf-8")
            self.assertTrue(xml.startswith("<?xml version='1.0' encoding='utf-8'?>\n"))
            self.assertIn("<Form", xml)
            self.assertIn("\n      <InputField ", xml)
            self.assertNotIn("<OrdinaryForm", xml)
            self.assertNotIn("<Source", xml)
            self.assertNotIn("<FormStructure", xml)
            self.assertNotIn("<ChildItems", xml)
            self.assertNotIn("<Commands", xml)
            self.assertIn("noNamespaceSchemaLocation", xml)
            self.assertIn("<Attributes>", xml)
            self.assertIn('name="InputValue"', xml)
            self.assertNotIn("rawKey=", xml)
            self.assertNotIn("platformType=", xml)
            self.assertNotIn("managedEquivalent=", xml)
            self.assertNotIn("childCount=", xml)
            self.assertIn('modeName="edgeToEdge"', xml)
            self.assertIn('relation="targetEdgeOffset"', xml)
            self.assertIn('offset="10"', xml)
            self.assertNotIn('offsetType=', xml)
            self.assertNotIn("<ListStream", xml)
            self.assertNotIn("<FormBin", xml)
            self.assertNotIn("<LogicalStream", xml)
            self.assertNotIn("binFile=", xml)
            self.assertEqual((root / "Form" / "Module.bsl").read_bytes(), b"\xef\xbb\xbf" + module)
            self.assertFalse((root / "Form" / "Form.bin.container.json").exists())
            validate_xml_file(out)

            rebuilt = root / "rebuilt.bin"
            from onec_ordinary_forms.cli import build_bin

            build_bin(type("Args", (), {"xml": str(out), "out_bin": str(rebuilt), "asset_root": None})())
            rebuilt_container = parse_form_bin_container(rebuilt.read_bytes())
            rebuilt_files = {file.name: file.payload for file in rebuilt_container.files}
            self.assertEqual(rebuilt_files["module"], b"\xef\xbb\xbf" + module)
            rebuilt_text = rebuilt_files["form"].decode("utf-8-sig")
            self.assertTrue(rebuilt_text.startswith("{27,"))
            self.assertIn('"InputValue"', rebuilt_text)
            self.assertIn("381ed624-9217-4e63-85db-c4c3cb87daae", rebuilt_text)

    def test_dump_bin_emits_data_path_for_bound_input_field(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "Form.bin"
            bracket = (
                "{"
                '{"MainCaption",1,1,{"ru","Main"}},'
                "{381ed624-9217-4e63-85db-c4c3cb87daae,159,"
                '{9,{"Pattern",{"S"}},{{{10,1,{3,4,{0}},{3,4,{0}},{6,3,0,{0},0},0,{3,4,{0}},{3,4,{0}},{3,4,{0}},{3,3,{-7}},{3,3,{-21}},{3,0,{0},0,0,0,48312c09-257f-4b29-b280-284dd89efc1e},{1,1,{"ru","Number"}}}},0,{0},0,1,0,{1,0},0}},'
                "{8,10,10,200,30,0,{0,{2,0,0,10},{2,-1,6,0}}},"
                '{14,"InputValue",4294967295,0,0,0},'
                "{0}}"
                "}"
            ).encode("utf-8")
            source.write_bytes(build_form_bin_container(bracket, b""))

            out = root / "Form.xml"
            from onec_ordinary_forms.cli import build_bin, dump_bin

            dump_bin(type("Args", (), {"bin": str(source), "out": str(out), "metadata_json": None})())
            xml = out.read_text(encoding="utf-8")
            self.assertIn('<InputField name="InputValue" id="159">', xml)
            self.assertIn("<DataPath>InputValue</DataPath>", xml)
            validate_xml_file(out)

            rebuilt = root / "rebuilt.bin"
            build_bin(type("Args", (), {"xml": str(out), "out_bin": str(rebuilt), "asset_root": None})())
            rebuilt_form = {file.name: file.payload for file in parse_form_bin_container(rebuilt.read_bytes()).files}[
                "form"
            ].decode("utf-8-sig")
            self.assertIn('"InputValue"', rebuilt_form)

    def test_dump_bin_emits_saved_visible(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "Form.bin"
            bracket = (
                "{"
                '{"MainCaption",1,1,{"ru","Main"}},'
                "{381ed624-9217-4e63-85db-c4c3cb87daae,159,"
                '{9,{"Pattern",{"S"}},{{{10,0,{3,4,{0}},{3,4,{0}},{6,3,0,{0},0},0,{3,4,{0}},{3,4,{0}},{3,4,{0}},{3,3,{-7}},{3,3,{-21}},{3,0,{0},0,0,0,48312c09-257f-4b29-b280-284dd89efc1e},{1,1,{"ru","Number"}}}},0,{0},0,1,0,{1,0},0}},'
                "{8,10,10,200,30,0,{0,{2,0,0,10},{2,-1,6,0}}},"
                '{14,"InputValue",4294967295,0,0,0},'
                "{0}}"
                "}"
            ).encode("utf-8")
            source.write_bytes(build_form_bin_container(bracket, b""))

            out = root / "Form.xml"
            from onec_ordinary_forms.cli import build_bin, dump_bin

            dump_bin(type("Args", (), {"bin": str(source), "out": str(out), "metadata_json": None})())
            xml = out.read_text(encoding="utf-8")
            self.assertIn("<Visible>false</Visible>", xml)
            validate_xml_file(out)

            rebuilt = root / "rebuilt.bin"
            build_bin(type("Args", (), {"xml": str(out), "out_bin": str(rebuilt), "asset_root": None})())
            rebuilt_form = {file.name: file.payload for file in parse_form_bin_container(rebuilt.read_bytes()).files}[
                "form"
            ].decode("utf-8-sig")
            self.assertIn("{10,0,", rebuilt_form)

    def test_dump_bin_emits_tooltip_without_fake_input_title(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "Form.bin"
            bracket = (
                "{"
                '{"MainCaption",1,1,{"ru","Main"}},'
                "{381ed624-9217-4e63-85db-c4c3cb87daae,159,"
                '{9,{"Pattern",{"S"}},{{{10,1,{3,4,{0}},{3,4,{0}},{6,3,0,{0},0},0,{3,4,{0}},{3,4,{0}},{3,4,{0}},{3,3,{-7}},{3,3,{-21}},{3,0,{0},0,0,0,48312c09-257f-4b29-b280-284dd89efc1e},{1,1,{"ru","Номер документа"}}}},0,{0},0,1,0,{1,0},0}},'
                "{8,10,10,200,30,0,{0,{2,0,0,10},{2,-1,6,0}}},"
                '{14,"Number",4294967295,0,0,0},'
                "{0}}"
                "}"
            ).encode("utf-8")
            source.write_bytes(build_form_bin_container(bracket, b""))

            out = root / "Form.xml"
            from onec_ordinary_forms.cli import dump_bin

            dump_bin(type("Args", (), {"bin": str(source), "out": str(out), "metadata_json": None})())
            xml_root = ET.parse(out).getroot()
            field = xml_root.find(".//InputField[@name='Number']")
            self.assertIsNotNone(field)
            self.assertIsNone(field.find("Title"))
            self.assertEqual(field.findtext("./ToolTip/Item"), "Номер документа")
            validate_xml_file(out)

    def test_dump_bin_emits_control_events_without_fake_input_title(self) -> None:
        from onec_ordinary_forms.cli import add_control_events, item_title

        event_uuid = "e1692cc2-605b-4535-84dd-28440238746c"
        item_data = {
            "raw": [
                "381ed624-9217-4e63-85db-c4c3cb87daae",
                "160",
                [
                    "9",
                    ['"Pattern"', ['"D"']],
                    [],
                    [
                        "1",
                        [
                            "2147483647",
                            event_uuid,
                            [
                                "3",
                                '"DateOnChange"',
                                [
                                    "1",
                                    '"DateOnChange"',
                                    ["1", "1", ['"ru"', '"Дата при изменении"']],
                                    ["1", "1", ['"ru"', '"Дата при изменении"']],
                                    ["1", "1", ['"ru"', '"Дата при изменении"']],
                                    ["3", "0", ["0"], '""', "-1", "1242684", "1", "0"],
                                    ["0", "0", "0"],
                                ],
                            ],
                        ],
                    ],
                ],
            ]
        }
        field = ET.Element("InputField")

        add_control_events(field, "InputField", item_data)

        self.assertEqual(item_title(item_data, "InputField"), "")
        event = field.find("./Events/Event")
        self.assertIsNotNone(event)
        self.assertEqual(event.get("name"), "ПриИзменении")
        self.assertEqual(event.get("id"), "2147483647")
        self.assertEqual(event.text, "DateOnChange")

    def test_build_bin_writes_tooltip_to_base_info_slot_12(self) -> None:
        root = ET.fromstring(
            """<Form>
              <Title><Item lang="ru">Main</Item></Title>
              <Pages>
                <Page name="Main">
                  <InputField name="Number" id="159">
                    <ToolTip><Item lang="ru">Номер документа</Item></ToolTip>
                  </InputField>
                </Page>
              </Pages>
            </Form>"""
        )

        form_text = form_stream_from_object_xml(root).decode("utf-8-sig")
        stream = parse_list_stream_document(form_text).value

        def find_tooltip_base(value: object) -> bool:
            if isinstance(value, list):
                if (
                    len(value) > 12
                    and isinstance(value[0], str)
                    and value[0] in {"10", "19"}
                    and isinstance(value[12], list)
                    and len(value[12]) > 2
                    and value[12][2] == ['"ru"', '"Номер документа"']
                ):
                    return True
                return any(find_tooltip_base(child) for child in value)
            return False

        self.assertTrue(find_tooltip_base(stream))

    def test_build_bin_writes_control_events_to_action_table(self) -> None:
        root = ET.fromstring(
            """<Form>
              <Title><Item lang="ru">Main</Item></Title>
              <Pages>
                <Page name="Main">
                  <InputField name="Date" id="160">
                    <Events><Event name="ПриИзменении">DateOnChange</Event></Events>
                  </InputField>
                </Page>
              </Pages>
            </Form>"""
        )

        form_text = form_stream_from_object_xml(root).decode("utf-8-sig")

        self.assertIn('"DateOnChange"', form_text)
        self.assertIn("e1692cc2-605b-4535-84dd-28440238746c", form_text)

    def test_build_bin_merges_action_and_extra_events(self) -> None:
        root = ET.fromstring(
            """<Form>
              <Title><Item lang="ru">Main</Item></Title>
              <Pages>
                <Page name="Main">
                  <ChoiceField name="Selected" id="44">
                    <Action id="2147483647" name="SelectedOpen" uuid="e1692cc2-605b-4535-84dd-28440238746c" title="Selected open"/>
                    <Events>
                      <Event id="2147483647" name="Открытие" uuid="e1692cc2-605b-4535-84dd-28440238746c" title="Selected open">SelectedOpen</Event>
                      <Event id="2147483647" name="ПриИзменении" uuid="e1692cc2-605b-4535-84dd-28440238746c" title="Selected changed">SelectedChanged</Event>
                    </Events>
                  </ChoiceField>
                </Page>
              </Pages>
            </Form>"""
        )

        form_text = form_stream_from_object_xml(root).decode("utf-8-sig")
        stream = parse_list_stream_document(form_text).value
        choice = self._find_control(stream, "64483e7f-3833-48e2-8c75-2c31aac49f6e")

        self.assertIsNotNone(choice)
        self.assertEqual(choice[2][2][0], "2")
        self.assertIn('"SelectedChanged"', form_text)

    def test_build_bin_writes_panel_events_to_action_table(self) -> None:
        root = ET.fromstring(
            """<Form>
              <Title><Item lang="ru">Main</Item></Title>
              <Pages>
                <Page name="Main">
                  <Panel name="ОсновнаяПанель" id="131">
                    <Events><Event name="ПриСменеСтраницы">ОсновнаяПанельПриСменеСтраницы</Event></Events>
                  </Panel>
                </Page>
              </Pages>
            </Form>"""
        )

        form_text = form_stream_from_object_xml(root).decode("utf-8-sig")

        self.assertIn('"ОсновнаяПанельПриСменеСтраницы"', form_text)
        self.assertIn("e1692cc2-605b-4535-84dd-28440238746c", form_text)

    def test_build_bin_writes_calendar_events_to_action_table(self) -> None:
        root = ET.fromstring(
            """<Form>
              <Title><Item lang="ru">Main</Item></Title>
              <Pages>
                <Page name="Main">
                  <CalendarField name="ПолеКалендаря" id="38">
                    <Events>
                      <Event name="ПроверкаПеретаскивания">ПолеКалендаряПроверкаПеретаскивания</Event>
                      <Event name="Перетаскивание">ПолеКалендаряПеретаскивание</Event>
                      <Event name="ПриИзменении">ПолеКалендаряПриИзменении</Event>
                    </Events>
                  </CalendarField>
                </Page>
              </Pages>
            </Form>"""
        )

        form_text = form_stream_from_object_xml(root).decode("utf-8-sig")

        self.assertIn('"ПолеКалендаряПроверкаПеретаскивания"', form_text)
        self.assertIn('"ПолеКалендаряПеретаскивание"', form_text)
        self.assertIn('"ПолеКалендаряПриИзменении"', form_text)

    def test_build_bin_writes_extended_control_events_to_action_tables(self) -> None:
        root = ET.fromstring(
            """<Form>
              <Title><Item lang="ru">Main</Item></Title>
              <Pages>
                <Page name="Main">
                  <PictureDecoration name="Картинка" id="41">
                    <Events><Event name="Нажатие">КартинкаНажатие</Event></Events>
                  </PictureDecoration>
                  <ListBox name="Список" id="42">
                    <Events><Event name="Выбор">СписокВыбор</Event></Events>
                  </ListBox>
                  <HTMLDocumentField name="HTML" id="43">
                    <Events><Event name="ДокументСформирован">HTMLДокументСформирован</Event></Events>
                  </HTMLDocumentField>
                  <GraphicalSchemaField name="Карта" id="44">
                    <Events><Event name="ПриАктивизации">КартаПриАктивизации</Event></Events>
                  </GraphicalSchemaField>
                  <Chart name="Диаграмма" id="45">
                    <Events><Event name="ОбработкаРасшифровки">ДиаграммаОбработкаРасшифровки</Event></Events>
                  </Chart>
                </Page>
              </Pages>
            </Form>"""
        )

        form_text = form_stream_from_object_xml(root).decode("utf-8-sig")

        self.assertIn('"КартинкаНажатие"', form_text)
        self.assertIn('"СписокВыбор"', form_text)
        self.assertIn('"HTMLДокументСформирован"', form_text)
        self.assertIn('"КартаПриАктивизации"', form_text)
        self.assertIn('"ДиаграммаОбработкаРасшифровки"', form_text)

    def test_build_bin_preserves_table_column_name_separate_from_title(self) -> None:
        root = ET.fromstring(
            """<Form>
              <Title><Item lang="ru">Main</Item></Title>
              <Pages>
                <Page name="Main">
                  <Table name="Rows" id="48">
                    <Columns>
                      <Column name="ВидСравнения" order="2">
                        <Title><Item lang="ru">Тип сравнения</Item></Title>
                      </Column>
                    </Columns>
                  </Table>
                </Page>
              </Pages>
            </Form>"""
        )

        form_text = form_stream_from_object_xml(root).decode("utf-8-sig")

        self.assertIn('"ВидСравнения"', form_text)
        self.assertIn('"Тип сравнения"', form_text)

    def test_build_bin_uses_input_field_info_kind_and_read_only_slot(self) -> None:
        root = ET.fromstring(
            """<Form>
              <Title><Item lang="ru">Main</Item></Title>
              <Pages>
                <Page name="Main">
                  <InputField name="Number" id="159">
                    <ReadOnly>true</ReadOnly>
                    <ToolTip><Item lang="ru">Номер документа</Item></ToolTip>
                  </InputField>
                </Page>
              </Pages>
            </Form>"""
        )

        form_text = form_stream_from_object_xml(root).decode("utf-8-sig")
        stream = parse_list_stream_document(form_text).value
        input_field = self._find_control(stream, "381ed624-9217-4e63-85db-c4c3cb87daae")

        self.assertIsNotNone(input_field)
        info = input_field[2]
        descriptor = CORE_CONTROL_INFO_DESCRIPTORS["InputField"]
        self.assertEqual(info[0], descriptor.info_kind)
        input_info = info[2][0]
        self.assertEqual(input_info[descriptor.slot_index("ReadOnly")], "1")
        self.assertEqual(input_info[0][12][2], ['"ru"', '"Номер документа"'])

    def test_core_control_info_descriptors_record_platform_slots(self) -> None:
        self.assertEqual(CORE_CONTROL_INFO_DESCRIPTORS["FormRootPanel"].info_kind, "1")
        self.assertEqual(CORE_CONTROL_INFO_DESCRIPTORS["Panel"].slot_index("PageStates"), 42)
        self.assertEqual(CORE_CONTROL_INFO_DESCRIPTORS["Panel"].slot_index("PagePositions"), 46)
        self.assertEqual(CORE_CONTROL_INFO_DESCRIPTORS["CommandBar"].info_kind, "2")
        self.assertEqual(CORE_CONTROL_INFO_DESCRIPTORS["CommandBar"].slot_index("Autofill"), 3)
        self.assertEqual(CORE_CONTROL_INFO_DESCRIPTORS["InputField"].slot_index("ReadOnly"), 13)
        self.assertEqual(CORE_CONTROL_INFO_DESCRIPTORS["Table"].info_kind, "5")
        self.assertEqual(CORE_CONTROL_INFO_DESCRIPTORS["Table"].slot_index("RowsCount"), 20)
        self.assertEqual(CORE_CONTROL_INFO_DESCRIPTORS["Table"].slot_index("ColumnsCount"), 21)
        self.assertEqual(CORE_CONTROL_INFO_DESCRIPTORS["Table"].slot_index("AutoMarkIncomplete"), 22)

    def test_build_bin_uses_extended_panel_page_slot_map(self) -> None:
        root = ET.fromstring(
            """<Form>
              <Title><Item lang="ru">Main</Item></Title>
              <Pages>
                <Page name="Main">
                  <Panel name="Панель1" id="4">
                    <Position left="8" top="33" right="1236" bottom="1087" width="1228" height="1054"/>
                    <Pages>
                      <Page name="Страница1"><Title><Item lang="ru">Страница1</Item></Title></Page>
                      <Page name="Страница2"><Title><Item lang="ru">Страница2</Item></Title></Page>
                    </Pages>
                  </Panel>
                </Page>
              </Pages>
            </Form>"""
        )

        form_text = form_stream_from_object_xml(root).decode("utf-8-sig")
        stream = parse_list_stream_document(form_text).value
        panels = self._find_controls(stream, "09ccdc77-ea1a-4a6d-ab1c-3435eada2433")
        panel = panels[-1]
        descriptor = CORE_CONTROL_INFO_DESCRIPTORS["Panel"]
        body = panel[2][1]

        self.assertEqual(panel[2][0], descriptor.info_kind)
        self.assertEqual(body[1], "26")
        self.assertEqual(body[2:8], ["0"] * 6)
        state_table = next(
            item
            for item in body
            if isinstance(item, list) and item and item[0] == "1" and len(item) > 2 and item[1] == "2"
        )
        self.assertEqual(state_table[1], "2")
        self.assertEqual(state_table[2][0], "6")
        self.assertEqual(body.count("4294967295"), 2)

    def test_build_bin_uses_typed_panel_serialization_profile(self) -> None:
        root = ET.fromstring(
            """<Form>
              <Title><Item lang="ru">Main</Item></Title>
              <Pages>
                <Page name="Main">
                  <Panel name="Панель1" id="4">
                    <Position left="8" top="33" right="760" bottom="560" width="752" height="527"/>
                    <SerializationProfile pageCapacity="2">
                      <DependencyGroup order="1">
                        <Dependency targetId="12" dimension="top"/>
                        <Dependency targetId="13" dimension="left"/>
                      </DependencyGroup>
                      <DependencyGroup order="2"/>
                      <PageLayout page="0" left="6" top="6" width="752" height="527" horizontalMode="4" verticalMode="8"/>
                      <PageLayout page="1" left="6" top="6" width="750" height="529" horizontalMode="6" verticalMode="6"/>
                    </SerializationProfile>
                    <Pages>
                      <Page name="Страница1" styleMode="2"><Title><Item lang="ru">Страница1</Item></Title></Page>
                      <Page name="Страница2" styleMode="0"><Title><Item lang="ru">Страница2</Item></Title></Page>
                    </Pages>
                  </Panel>
                </Page>
              </Pages>
            </Form>"""
        )

        form_text = form_stream_from_object_xml(root).decode("utf-8-sig")
        stream = parse_list_stream_document(form_text).value
        panel = self._find_controls(stream, "09ccdc77-ea1a-4a6d-ab1c-3435eada2433")[-1]
        body = panel[2][1]

        self.assertEqual(body[2:7], ["2", ["0", "12", "0"], ["0", "13", "2"], "0", "0"])
        self.assertEqual(body[11][2][2][6], "2")
        self.assertEqual(body[11][3][2][6], "0")
        self.assertEqual(body[15], "8")
        self.assertEqual(body[19][7], "8")
        self.assertEqual(body[23][7], "6")

    def test_add_read_only_uses_input_field_info_slot(self) -> None:
        from onec_ordinary_forms.cli import add_read_only

        node = ET.Element("InputField")
        input_info = [["10", "1"], "21", "0", "0", "0", "0", "0", "0", "0", "0", "0", "0", "1", "1"]
        item_data = {"raw": ["381ed624-9217-4e63-85db-c4c3cb87daae", "159", ["9", [], [input_info]]]}
        add_read_only(node, {"type": "InputField"}, item_data)
        self.assertEqual(node.findtext("ReadOnly"), "true")

    def test_build_bin_writes_button_base_info_from_xml(self) -> None:
        root = ET.fromstring(
            """<Form>
              <Title><Item lang="ru">Main</Item></Title>
              <Pages>
                <Page name="Main">
                  <Button name="Run" id="26">
                    <Title><Item lang="ru">Run</Item></Title>
                    <Visible>false</Visible>
                    <TextColor>#112233</TextColor>
                    <BackColor rgb="#445566"/>
                    <BorderColor value="7829367"/>
                    <Font kind="6" family="3" style="0" size="100"/>
                    <ToolTip><Item lang="ru">Run tooltip</Item></ToolTip>
                  </Button>
                </Page>
              </Pages>
            </Form>"""
        )

        form_text = form_stream_from_object_xml(root).decode("utf-8-sig")
        stream = parse_list_stream_document(form_text).value
        button = self._find_control(stream, "6ff79819-710e-4145-97cd-1618da79e3e2")

        self.assertIsNotNone(button)
        base = button[2][1][0]
        self.assertEqual(button[2][0], "1")
        self.assertEqual(base[1], "0")
        self.assertEqual(base[2], ["4", "0", ["3351057"], "0"])
        self.assertEqual(base[3], ["4", "0", ["6706500"], "0"])
        self.assertEqual(base[4], ["6", "3", "0", ["0"], "100"])
        self.assertEqual(base[6], ["3", "3", ["7829367"]])
        self.assertEqual(button[2][1][1], "14")
        self.assertEqual(base[12][2], ['"ru"', '"Run tooltip"'])

    def test_build_bin_writes_button_picture_from_xml(self) -> None:
        with TemporaryDirectory() as temp_dir:
            asset_root = Path(temp_dir)
            picture = asset_root / "Items" / "Run" / "Picture.png"
            picture.parent.mkdir(parents=True)
            picture.write_bytes(base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADElEQVR42mNg+M8AAAAEAAH/6G3fAAAAAElFTkSuQmCC"))
            root = ET.fromstring(
                """<Form>
                  <Title><Item lang="ru">Main</Item></Title>
                  <Pages>
                    <Page name="Main">
                      <Button name="Run" id="26">
                        <Title><Item lang="ru">Run</Item></Title>
                        <Picture file="Items/Run/Picture.png"/>
                      </Button>
                    </Page>
                  </Pages>
                </Form>"""
            )

            form_text = form_stream_from_object_xml(root, asset_root).decode("utf-8-sig")
            stream = parse_list_stream_document(form_text).value
            button = self._find_control(stream, "6ff79819-710e-4145-97cd-1618da79e3e2")

        self.assertIsNotNone(button)
        picture_record = button[2][1][8]
        self.assertEqual(picture_record[:7], ["4", "3", ["0"], '""', "-1", "-1", "0"])
        self.assertTrue(picture_record[7][0][0].startswith("#base64:"))

    def test_attribute_control_data_flag_roundtrips_from_xml(self) -> None:
        root = ET.fromstring(
            """<Form>
              <Title><Item lang="ru">Main</Item></Title>
              <Attributes>
                <Attribute name="Detached" id="10" slot="3" controlData="false">
                  <Type><Pattern encoding="TypeDomainPattern"><PatternItem code="S"/></Pattern></Type>
                </Attribute>
              </Attributes>
              <Pages><Page name="Main"/></Pages>
            </Form>"""
        )

        form_text = form_stream_from_object_xml(root).decode("utf-8-sig")
        stream = parse_list_stream_document(form_text).value
        attribute = stream[2][2][1]

        self.assertEqual(attribute[0], ["3"])
        self.assertEqual(attribute[1], "0")

    def test_build_bin_maps_platform_style_colors_to_ordinary_codes(self) -> None:
        root = ET.fromstring(
            """<Form>
              <Title><Item lang="ru">Main</Item></Title>
              <Pages>
                <Page name="Main">
                  <Button name="Run" id="26">
                    <TextColor>style:ButtonTextColor</TextColor>
                    <BackColor name="ButtonBackColor">auto</BackColor>
                    <BorderColor>style:BorderColor</BorderColor>
                  </Button>
                </Page>
              </Pages>
            </Form>"""
        )

        form_text = form_stream_from_object_xml(root).decode("utf-8-sig")
        stream = parse_list_stream_document(form_text).value
        button = self._find_control(stream, "6ff79819-710e-4145-97cd-1618da79e3e2")

        self.assertIsNotNone(button)
        base = button[2][1][0]
        self.assertEqual(base[2], ["3", "3", ["-7"]])
        self.assertEqual(base[3], ["3", "4", ["0"]])
        self.assertEqual(base[6], ["3", "3", ["-22"]])

    def test_build_bin_maps_platform_autofont_height_to_ordinary_font(self) -> None:
        root = ET.fromstring(
            """<Form>
              <Title><Item lang="ru">Main</Item></Title>
              <Pages>
                <Page name="Main">
                  <Button name="Run" id="26">
                    <Font kind="AutoFont" height="14"/>
                  </Button>
                </Page>
              </Pages>
            </Form>"""
        )

        form_text = form_stream_from_object_xml(root).decode("utf-8-sig")
        stream = parse_list_stream_document(form_text).value
        button = self._find_control(stream, "6ff79819-710e-4145-97cd-1618da79e3e2")

        self.assertIsNotNone(button)
        self.assertEqual(button[2][1][0][4], ["6", "3", "0", ["0"], "14"])

    def test_new_form_label_color_and_reverse_dependencies(self) -> None:
        root = ET.fromstring("""<Form version="0.1"><Width>400</Width><Height>200</Height>
          <Pages><Page name="Main">
            <LabelDecoration name="Title" id="17">
              <Position anchors="left right top" left="10" top="5" width="380" height="20"/>
              <TextColor>#FF0000</TextColor><BackColor>#0000FF</BackColor>
            </LabelDecoration>
            <Button name="Close" id="42">
              <Position anchors="right bottom" left="300" top="160" width="90" height="30"/>
            </Button>
          </Page></Pages></Form>""")
        panel = parse_list_stream_document(form_stream_from_object_xml(root).decode("utf-8-sig")).value[1][2]
        label, button = panel[2][1:]
        self.assertEqual(label[2][1][0][2:4], [["4", "0", ["16711680"], "0"], ["4", "0", ["255"], "0"]])
        self.assertEqual(button[-3][6][1], ["2", "0", "1", "-40"])
        self.assertEqual(button[-3][8][1], ["2", "0", "3", "-100"])
        self.assertEqual(panel[1][1][2:16], [
            "2", ["0", "17", "0"], ["0", "17", "1"],
            "2", ["0", "42", "0"], ["0", "42", "1"],
            "1", ["0", "17", "2"],
            "3", ["0", "17", "3"], ["0", "42", "2"], ["0", "42", "3"], "0", "0",
        ])

    def test_reject_ambiguous_or_invalid_anchors(self) -> None:
        root = ET.fromstring("""<Form><Width>200</Width><Height>100</Height>
          <Pages><Page name="Main"><Button name="Go" id="7">
            <Position anchors="right bottom" left="100" top="70" width="90" height="20"><Bindings/></Position>
          </Button></Page></Pages></Form>""")
        with self.assertRaisesRegex(ValueError, "conflicts"):
            form_stream_from_object_xml(root)
        position = root.find(".//Position")
        position.clear()
        position.set("anchors", "rigth")
        with self.assertRaisesRegex(ValueError, "Invalid Position anchors"):
            form_stream_from_object_xml(root)

    def test_designer_normalized_label_color(self) -> None:
        from onec_ordinary_forms.cli import add_color

        auto = ["3", "4", ["0"]]
        base = ["16", "1", auto, ["3", "0", ["7884054"]], ["7", "3", "0", "1", "140"],
                "0", auto, auto, auto, auto, auto, ["3"], ["1", "0"], "0", "0", "100", "2", "1"]
        node = ET.Element("LabelDecoration")
        add_color(node, "TextColor", {"raw": ["guid", "2", ["3", [base]]]}, 3)
        self.assertEqual(node.findtext("TextColor"), "#164D78")

    def test_dump_writes_platform_readable_font_and_color_values(self) -> None:
        base = [
            "10",
            "1",
            ["4", "0", ["3351057"], "0"],
            ["3", "4", ["0"]],
            ["6", "3", "0", ["0"], "100"],
            "0",
            ["3", "4", ["0"]],
            ["3", "4", ["0"]],
            ["3", "4", ["0"]],
            ["3", "3", ["-7"]],
            ["3", "3", ["-21"]],
            ["3", "0", ["0"], "0", "0", "0", "48312c09-257f-4b29-b280-284dd89efc1e"],
            ["1", "0"],
        ]
        node = ET.Element("Button")
        item_data = {"raw": ["6ff79819-710e-4145-97cd-1618da79e3e2", "26", ["1", [base]]]}

        add_text_color(node, item_data)
        add_font(node, item_data)

        color = node.find("TextColor")
        self.assertIsNotNone(color)
        self.assertEqual(color.text, "#112233")
        self.assertEqual(color.get("kind"), "Absolute")
        self.assertEqual(color.get("value"), "3351057")
        self.assertEqual(color.get("rgb"), "#112233")
        font = node.find("Font")
        self.assertIsNotNone(font)
        self.assertEqual(font.get("kind"), "6")
        self.assertEqual(font.get("family"), "3")
        self.assertEqual(font.get("style"), "0")
        self.assertEqual(font.get("size"), "100")
        self.assertEqual(font.get("height"), "100")

    def test_dump_writes_platform_style_color_names_for_known_codes(self) -> None:
        base = [
            "10",
            "1",
            ["3", "3", ["-22"]],
            ["3", "4", ["0"]],
            ["6", "3", "0", "1"],
            "0",
            ["3", "4", ["0"]],
            ["3", "4", ["0"]],
            ["3", "4", ["0"]],
            ["3", "3", ["-7"]],
            ["3", "3", ["-21"]],
            ["3", "0", ["0"], "0", "0", "0", "48312c09-257f-4b29-b280-284dd89efc1e"],
            ["1", "0"],
        ]
        node = ET.Element("Button")
        item_data = {"raw": ["6ff79819-710e-4145-97cd-1618da79e3e2", "26", ["1", [base]]]}

        add_text_color(node, item_data)

        color = node.find("TextColor")
        self.assertIsNotNone(color)
        self.assertEqual(color.text, "style:BorderColor")
        self.assertEqual(color.get("kind"), "StyleItem")
        self.assertEqual(color.get("name"), "BorderColor")
        self.assertEqual(color.get("value"), "-22")

    def test_dump_reads_extended_base_info_after_rebuild(self) -> None:
        base = [
            "19",
            "1",
            ["3", "3", ["-1"]],
            ["4", "4", ["0"], "4"],
            ["6", "2", "0", ["-20"], "0"],
            "0",
            ["3", "3", ["-22"]],
            ["4", "4", ["0"], "4"],
            ["4", "4", ["0"], "4"],
            ["4", "3", ["-7"], "3"],
            ["4", "3", ["-21"], "3"],
            ["3", "0", ["0"], "0", "0", "0", "48312c09-257f-4b29-b280-284dd89efc1e"],
            ["1", "0"],
        ]
        node = ET.Element("LabelDecoration")
        item_data = {"raw": ["0fc7e20d-f241-460c-bdf4-5ad88e5474a5", "111", ["3", [[base]]]]}

        add_text_color(node, item_data)
        add_back_color(node, item_data)
        add_border_color(node, item_data)
        add_font(node, item_data)

        self.assertEqual(node.findtext("TextColor"), "style:TextColor")
        self.assertIsNone(node.find("BackColor"))
        self.assertEqual(node.findtext("BorderColor"), "style:BorderColor")
        self.assertIsNotNone(node.find("Font"))

    def test_schema_accepts_platform_style_font_and_color_values(self) -> None:
        with TemporaryDirectory() as temp_dir:
            xml = Path(temp_dir) / "Form.xml"
            xml.write_text(
                """<Form version="1" containerCreatedTicks="0" containerModifiedTicks="0">
                  <Title><Item lang="ru">Main</Item></Title>
                  <Pages>
                    <Page name="Main">
                      <Button name="Run" id="26">
                        <TextColor>#112233</TextColor>
                        <BackColor>style:FormBackColor</BackColor>
                        <Font ref="style:NormalTextFont" height="9" kind="StyleItem" scale="100"/>
                      </Button>
                    </Page>
                  </Pages>
                </Form>""",
                encoding="utf-8",
            )

            validate_xml_file(xml)

    def test_build_bin_writes_default_paged_button_geometry_bindings(self) -> None:
        root = ET.fromstring(
            """<Form>
              <Title><Item lang="ru">Main</Item></Title>
              <Pages>
                <Page name="Main">
                  <Panel name="PagesPanel" id="4">
                    <Position left="8" top="8" right="400" bottom="300" width="392" height="292"/>
                    <Pages>
                      <Page name="Page1">
                        <Button name="AddedButton" id="53">
                          <Title><Item lang="ru">Added</Item></Title>
                          <Position left="13" top="172" right="190" bottom="196" width="177" height="24"/>
                        </Button>
                      </Page>
                    </Pages>
                  </Panel>
                </Page>
              </Pages>
            </Form>"""
        )

        form_text = form_stream_from_object_xml(root).decode("utf-8-sig")
        stream = parse_list_stream_document(form_text).value
        button = self._find_control(stream, "6ff79819-710e-4145-97cd-1618da79e3e2")

        self.assertIsNotNone(button)
        geometry = button[3]
        self.assertEqual(geometry[6], ["0", ["2", "-1", "6", "0"], ["2", "-1", "6", "0"]])
        self.assertEqual(geometry[7], ["0", ["2", "53", "0", "24"], ["2", "-1", "6", "0"]])
        self.assertEqual(geometry[9], ["0", ["2", "53", "2", "177"], ["2", "-1", "6", "0"]])
        self.assertEqual(geometry[13], ["0", "53", "1"])
        self.assertEqual(geometry[16], ["0", "53", "3"])
        self.assertEqual(geometry[-5:], ["0", "0", "1", "0", "0"])

    def test_build_bin_uses_checkbox_info_kind_and_named_title(self) -> None:
        root = ET.fromstring(
            """<Form>
              <Title><Item lang="ru">Main</Item></Title>
              <Pages>
                <Page name="Main">
                  <CheckBox name="UseColor" id="33">
                    <Title><Item lang="ru">Use color</Item></Title>
                    <ToolTip><Item lang="ru">Use color tooltip</Item></ToolTip>
                  </CheckBox>
                </Page>
              </Pages>
            </Form>"""
        )

        form_text = form_stream_from_object_xml(root).decode("utf-8-sig")
        stream = parse_list_stream_document(form_text).value
        checkbox = self._find_control(stream, "35af3d93-d7c7-4a2e-a8eb-bac87a1a3f26")

        self.assertIsNotNone(checkbox)
        info = checkbox[2]
        self.assertEqual(info[0], "1")
        checkbox_info = info[1][0]
        self.assertEqual(checkbox_info[2][2], ['"ru"', '"Use color"'])
        self.assertEqual(checkbox_info[0][12][2], ['"ru"', '"Use color tooltip"'])

    def test_build_bin_uses_choice_field_info_kind_and_buttons(self) -> None:
        root = ET.fromstring(
            """<Form>
              <Title><Item lang="ru">Main</Item></Title>
              <Pages>
                <Page name="Main">
                  <ChoiceField name="Mode" id="44">
                    <DataPath>Mode</DataPath>
                    <ReadOnly>true</ReadOnly>
                    <ChoiceButton>false</ChoiceButton>
                    <ClearButton>false</ClearButton>
                    <OpenButton>true</OpenButton>
                    <ToolTip><Item lang="ru">Mode tooltip</Item></ToolTip>
                  </ChoiceField>
                </Page>
              </Pages>
            </Form>"""
        )

        form_text = form_stream_from_object_xml(root).decode("utf-8-sig")
        stream = parse_list_stream_document(form_text).value
        choice = self._find_control(stream, "64483e7f-3833-48e2-8c75-2c31aac49f6e")

        self.assertIsNotNone(choice)
        info = choice[2]
        self.assertEqual(info[0], "2")
        choice_info = info[1]
        self.assertEqual(choice_info[0][12][2], ['"ru"', '"Mode tooltip"'])
        self.assertEqual(choice_info[12], "1")
        self.assertEqual(choice_info[23], "0")
        self.assertEqual(choice_info[24], "0")
        self.assertEqual(choice_info[25], "1")

    def test_build_bin_uses_choice_field_choice_list_and_action(self) -> None:
        root = ET.fromstring(
            """<Form>
              <Title><Item lang="ru">Main</Item></Title>
              <Pages>
                <Page name="Main">
                  <ChoiceField name="Period" id="44">
                    <DataPath>Period</DataPath>
                    <OpenButton>true</OpenButton>
                    <Action id="2147483647" name="FillPeriod" uuid="e1692cc2-605b-4535-84dd-28440238746c" title="Fill period"/>
                    <ChoiceList currentIndex="-1" selectionIndex="1">
                      <Item index="0" valueType="N" value="1" presentationType="87024738-fc2a-4436-ada1-df79d395c424">
                        <Presentation><Item lang="ru">January</Item></Presentation>
                      </Item>
                      <Item index="1" valueType="N" value="2" presentationType="87024738-fc2a-4436-ada1-df79d395c424">
                        <Presentation><Item lang="ru">February</Item></Presentation>
                      </Item>
                    </ChoiceList>
                  </ChoiceField>
                </Page>
              </Pages>
            </Form>"""
        )

        form_text = form_stream_from_object_xml(root).decode("utf-8-sig")
        stream = parse_list_stream_document(form_text).value
        choice = self._find_control(stream, "64483e7f-3833-48e2-8c75-2c31aac49f6e")

        self.assertIsNotNone(choice)
        info = choice[2]
        choice_info = info[1]
        self.assertEqual(choice_info[25], "1")
        self.assertEqual(choice_info[26][0], "9")
        self.assertEqual(choice_info[26][2][6][1], "2")
        self.assertEqual(choice_info[26][2][6][2][4][2], ["1", '"ru"', '"January"'])
        self.assertEqual(info[2][1][0], "2147483647")

    def test_build_bin_uses_radio_button_info_kind_and_named_title(self) -> None:
        root = ET.fromstring(
            """<Form>
              <Title><Item lang="ru">Main</Item></Title>
              <Pages>
                <Page name="Main">
                  <RadioButton name="UseRules" id="45">
                    <Title><Item lang="ru">Use rules</Item></Title>
                    <ToolTip><Item lang="ru">Use rules tooltip</Item></ToolTip>
                  </RadioButton>
                </Page>
              </Pages>
            </Form>"""
        )

        form_text = form_stream_from_object_xml(root).decode("utf-8-sig")
        stream = parse_list_stream_document(form_text).value
        radio = self._find_control(stream, "782e569a-79a7-4a4f-a936-b48d013936ec")

        self.assertIsNotNone(radio)
        info = radio[2]
        self.assertEqual(info[0], "4")
        radio_info = info[2][0]
        self.assertEqual(radio_info[2][2], ['"ru"', '"Use rules"'])
        self.assertEqual(radio_info[0][12][2], ['"ru"', '"Use rules tooltip"'])

    def test_build_bin_uses_first_radio_button_attribute_for_group(self) -> None:
        root = ET.fromstring(
            """<Form>
              <Title><Item lang="ru">Main</Item></Title>
              <Attributes>
                <Attribute name="Mode1" slot="5">
                  <Type source="TypeDomainPattern">
                    <Pattern encoding="TypeDomainPattern" itemCount="4">
                      <PatternItem code="N" typeName="xs:decimal"/>
                      <PatternItem code="1" typeName="unknown:1"/>
                      <PatternItem code="0" typeName="unknown:0"/>
                      <PatternItem code="1" typeName="unknown:1"/>
                    </Pattern>
                  </Type>
                </Attribute>
              </Attributes>
              <Pages>
                <Page name="Main">
                  <Panel name="Panel" id="44">
                    <Pages>
                      <Page name="Group">
                        <RadioButton name="Mode1" id="45">
                          <DataPath>Mode1</DataPath>
                          <FirstInGroup>true</FirstInGroup>
                          <Title><Item lang="ru">One</Item></Title>
                        </RadioButton>
                        <RadioButton name="Mode2" id="46">
                          <DataPath>Mode2</DataPath>
                          <FirstInGroup>false</FirstInGroup>
                          <Title><Item lang="ru">Two</Item></Title>
                        </RadioButton>
                      </Page>
                    </Pages>
                  </Panel>
                </Page>
              </Pages>
            </Form>"""
        )

        form_text = form_stream_from_object_xml(root).decode("utf-8-sig")
        stream = parse_list_stream_document(form_text).value
        radios = self._find_controls(stream, "782e569a-79a7-4a4f-a936-b48d013936ec")

        self.assertEqual(len(radios), 2)
        self.assertEqual(radios[0][3][-5:], ["5", "0", "1", "0", "0"])
        self.assertEqual(radios[1][3][-5:], ["5", "1", "2", "0", "0"])
        self.assertEqual(radios[0][4][5], "1")
        self.assertEqual(radios[1][4][5], "0")
        self.assertEqual(radios[1][2][1], ['"Pattern"', ['"N"', "1", "0", "1"]])

    def test_build_bin_uses_simple_remaining_control_info_kinds(self) -> None:
        root = ET.fromstring(
            """<Form>
              <Title><Item lang="ru">Main</Item></Title>
              <Pages>
                <Page name="Main">
                  <GroupBox name="Group" id="51">
                    <Title><Item lang="ru">Group title</Item></Title>
                    <ToolTip><Item lang="ru">Group tooltip</Item></ToolTip>
                  </GroupBox>
                  <Splitter name="Split" id="52"/>
                  <Chart name="Chart" id="53"/>
                  <HTMLDocumentField name="Html" id="54"/>
                  <ListBox name="Values" id="55">
                    <ToolTip><Item lang="ru">Values tooltip</Item></ToolTip>
                    <MultiLine>false</MultiLine>
                  </ListBox>
                </Page>
              </Pages>
            </Form>"""
        )

        form_text = form_stream_from_object_xml(root).decode("utf-8-sig")
        stream = parse_list_stream_document(form_text).value
        group = self._find_control(stream, "90db814a-c75f-4b54-bc96-df62e554d67d")
        splitter = self._find_control(stream, "36e52348-5d60-4770-8e89-a16ed50a2006")
        chart = self._find_control(stream, "a8b97779-1a4b-4059-b09c-807f86d2a461")
        html = self._find_control(stream, "d92a805c-98ae-4750-9158-d9ce7cec2f20")
        list_box = self._find_control(stream, "19f8b798-314e-4b4e-8121-905b2a7a03f5")

        self.assertIsNotNone(group)
        self.assertEqual(group[2][0], "0")
        self.assertEqual(group[2][1][2][2], ['"ru"', '"Group title"'])
        self.assertEqual(group[2][1][0][12][2], ['"ru"', '"Group tooltip"'])
        self.assertEqual(group[2][1][1], "8")
        self.assertIsNotNone(splitter)
        self.assertEqual(splitter[2][0], "0")
        self.assertIsNotNone(chart)
        self.assertEqual(chart[2], ["11"])
        self.assertEqual(len(chart[3]), 221)
        self.assertEqual(chart[3][0], "75")
        self.assertEqual(chart[3][20], "6")
        self.assertEqual(chart[4][0], "8")
        self.assertIsNotNone(html)
        self.assertEqual(html[2][0], "5")
        self.assertIsNotNone(list_box)
        self.assertEqual(list_box[2][0], "1")
        self.assertEqual(list_box[2][1][0][12][2], ['"ru"', '"Values tooltip"'])
        self.assertEqual(list_box[2][1][1][0], "23")
        self.assertEqual(list_box[2][1][1][22], "0")

    def test_short_paged_positions_use_platform_parent_anchor_profiles(self) -> None:
        root = ET.fromstring(
            """<Form>
              <Title><Item lang="ru">Main</Item></Title>
              <Width>1244</Width>
              <Height>1120</Height>
              <Pages>
                <Page name="Main">
                  <Panel name="Panel" id="4">
                    <Position left="8" top="33" right="1236" bottom="1087" width="1228" height="1054"/>
                    <Pages>
                      <Page name="Page">
                        <CommandBar name="NestedBar" id="7">
                          <Position left="16" top="56" right="580" bottom="81" width="564" height="25"/>
                        </CommandBar>
                        <Splitter name="Split" id="25">
                          <Position left="16" top="278" right="580" bottom="286" width="564" height="8"/>
                        </Splitter>
                        <SpreadsheetDocumentField name="Sheet" id="26">
                          <Position left="16" top="674" right="360" bottom="850" width="344" height="176"/>
                        </SpreadsheetDocumentField>
                        <TextDocumentField name="Text" id="29">
                          <Position left="640" top="674" right="960" bottom="850" width="320" height="176"/>
                        </TextDocumentField>
                        <PivotChart name="Pivot" id="30">
                          <Position left="16" top="870" right="360" bottom="1040" width="344" height="170"/>
                        </PivotChart>
                      </Page>
                    </Pages>
                  </Panel>
                </Page>
              </Pages>
            </Form>"""
        )

        stream = parse_list_stream_document(form_stream_from_object_xml(root).decode("utf-8-sig")).value
        command_bar = next(control for control in self._find_controls(stream, "e69bf21d-97b2-4f37-86db-675aea9ec2cb") if control[1] == "7")
        splitter = self._find_control(stream, "36e52348-5d60-4770-8e89-a16ed50a2006")
        spreadsheet = self._find_control(stream, "236a17b3-7f44-46d9-a907-75f9cdc61ab5")
        text = self._find_control(stream, "14c4a229-bfc3-42fe-9ce1-2da049fd0109")
        pivot = self._find_control(stream, "a26da99e-184a-4823-b0d6-62816d38dc4e")

        self.assertEqual(command_bar[3][13], ["0", "7", "1"])
        self.assertEqual(command_bar[3][15:19], ["0", "0", "0", "0"])
        self.assertEqual(splitter[3][13:16], ["1", ["0", "25", "0"], "0"])
        self.assertEqual(spreadsheet[3][12:16], ["0", "0", "0", "0"])
        self.assertEqual(text[3][12:16], ["0", "0", "0", "0"])
        self.assertEqual(pivot[3][12:16], ["0", "0", "0", "0"])

    def test_build_bin_uses_heavy_control_info_kinds(self) -> None:
        root = ET.fromstring(
            """<Form>
              <Title><Item lang="ru">Main</Item></Title>
              <Attributes>
                <Attribute name="DateRange">
                  <Type source="TypeDomainPattern">
                    <Pattern encoding="TypeDomainPattern" itemCount="2">
                      <PatternItem code="D" typeName="xs:dateTime"/>
                      <PatternItem code="D" typeName="xs:dateTime"/>
                    </Pattern>
                  </Type>
                </Attribute>
              </Attributes>
              <Pages>
                <Page name="Main">
                  <CommandBar name="Commands" id="61">
                    <Autofill>false</Autofill>
                  </CommandBar>
                  <Table name="Rows" id="62">
                    <DataPath>Rows</DataPath>
                    <ReadOnly>true</ReadOnly>
                    <ColumnsCount>3</ColumnsCount>
                    <RowsCount>2</RowsCount>
                    <AutoMarkIncomplete>false</AutoMarkIncomplete>
                  </Table>
                  <SpreadsheetDocumentField name="Sheet" id="63">
                    <Position left="0" top="0" right="200" bottom="100" width="200" height="100"/>
                  </SpreadsheetDocumentField>
                  <TrackBar name="Track" id="64"/>
                  <ProgressBar name="Progress" id="65"/>
                  <CalendarField name="Calendar" id="66"/>
                  <TextDocumentField name="Text" id="67"/>
                  <InputField name="DateRange" id="73">
                    <DataPath>DateRange</DataPath>
                  </InputField>
                  <GeographicalSchemaField name="Geo" id="68"/>
                  <GraphicalSchemaField name="Graph" id="69"/>
                  <PivotChart name="Pivot" id="70">
                    <Title><Item lang="ru">Pivot title</Item></Title>
                    <PivotChartKind>5</PivotChartKind>
                  </PivotChart>
                  <GanttChart name="Gantt" id="71">
                    <Title><Item lang="ru">Gantt title</Item></Title>
                  </GanttChart>
                  <Dendrogram name="Dendrogram" id="72">
                    <Title><Item lang="ru">Dendrogram title</Item></Title>
                  </Dendrogram>
                </Page>
              </Pages>
            </Form>"""
        )

        form_text = form_stream_from_object_xml(root).decode("utf-8-sig")
        stream = parse_list_stream_document(form_text).value
        command_bar = self._find_control(stream, "e69bf21d-97b2-4f37-86db-675aea9ec2cb")
        table = self._find_control(stream, "ea83fe3a-ac3c-4cce-8045-3dddf35b28b1")
        spreadsheet = self._find_control(stream, "236a17b3-7f44-46d9-a907-75f9cdc61ab5")
        track = self._find_control(stream, "6c06cd5d-8481-4b6f-a90a-7a97a8bb8bef")
        progress = self._find_control(stream, "b1db1f86-abbb-4cf0-8852-fe6ae21650c2")
        calendar = self._find_control(stream, "e3c063d8-ef92-41be-9c89-b70290b5368b")
        text = self._find_control(stream, "14c4a229-bfc3-42fe-9ce1-2da049fd0109")
        date_range = next(
            (control for control in self._find_controls(stream, "381ed624-9217-4e63-85db-c4c3cb87daae") if control[1] == "73"),
            None,
        )
        geo = self._find_control(stream, "ad37194e-555e-4305-b718-5dca84baf145")
        graph = self._find_control(stream, "42248403-7748-49da-b782-e4438fd7bff3")
        pivot = self._find_control(stream, "a26da99e-184a-4823-b0d6-62816d38dc4e")
        gantt = self._find_control(stream, "e5fdc112-5c84-4a16-9728-72b85692b6e2")
        dendrogram = self._find_control(stream, "984981b1-622d-4ebc-94f7-885f0cdfb59a")

        self.assertIsNotNone(command_bar)
        self.assertEqual(command_bar[2][0], "2")
        self.assertEqual(command_bar[2][1][3], "0")
        self.assertEqual(command_bar[2][1][6], "1")
        self.assertIsNotNone(table)
        self.assertEqual(table[2][0], "5")
        self.assertEqual(table[2][2][1][14], "1")
        self.assertEqual(table[2][2][1][20], "2")
        self.assertEqual(table[2][2][1][21], "3")
        self.assertEqual(table[2][2][1][22], "0")
        self.assertIsNotNone(spreadsheet)
        self.assertEqual(spreadsheet[2][0], "18")
        self.assertEqual(spreadsheet[2][3], "200")
        self.assertEqual(spreadsheet[2][4], "100")
        self.assertIsNotNone(track)
        self.assertEqual(track[2][0], "1")
        self.assertEqual(track[2][1][1], "5")
        self.assertIsNotNone(progress)
        self.assertEqual(progress[2][0], "0")
        self.assertEqual(progress[2][1][0][0], "19")
        self.assertEqual(progress[2][1][1], "3")
        self.assertIsNotNone(calendar)
        self.assertEqual(calendar[2][0], "1")
        self.assertEqual(calendar[2][1][1], "9")
        self.assertIsNotNone(text)
        self.assertEqual(text[2][1], "6")
        self.assertIsNotNone(date_range)
        self.assertEqual(date_range[2][2][0][4], "0")
        self.assertEqual(date_range[2][2][0][7], "1")
        self.assertIsNotNone(geo)
        self.assertEqual(geo[2][0], "19")
        self.assertEqual(geo[2][15], "100")
        self.assertEqual(geo[3][0], "2")
        self.assertIsNotNone(graph)
        self.assertEqual(graph[2][1], "5")
        self.assertIsNotNone(pivot)
        self.assertEqual(pivot[2][0], "3")
        self.assertEqual(len(pivot[2]), 13)
        self.assertEqual(len(pivot[2][1]), 3)
        self.assertEqual(pivot[2][1][2][0], "75")
        self.assertEqual(pivot[2][1][2][20], "5")
        self.assertEqual(pivot[2][1][2][8][2], ['"ru"', '"Pivot title"'])
        self.assertIsNotNone(gantt)
        self.assertEqual(gantt[2][0], "19")
        self.assertEqual(len(gantt[2]), 33)
        self.assertEqual(len(gantt[2][1]), 3)
        self.assertEqual(gantt[2][1][2][0], "75")
        self.assertEqual(len(gantt[2][1][2]), 221)
        self.assertEqual(gantt[2][1][2][8][2], ['"ru"', '"Gantt title"'])
        self.assertIsNotNone(dendrogram)
        self.assertEqual(dendrogram[2][0], "0")
        self.assertEqual(len(dendrogram[2]), 11)
        self.assertEqual(len(dendrogram[2][1]), 3)
        self.assertEqual(dendrogram[2][1][2][0], "75")
        self.assertEqual(len(dendrogram[2][1][2]), 221)
        self.assertEqual(dendrogram[2][1][2][8][2], ['"ru"', '"Dendrogram title"'])

    def test_table_value_columns_use_platform_oracle_view_profile(self) -> None:
        root = ET.fromstring(
            """<Form>
              <Title><Item lang="ru">Main</Item></Title>
              <Pages>
                <Page name="Main">
                  <Table name="Rows" id="1">
                    <Columns>
                      <Column name="Колонка1" order="0">
                        <Title><Item lang="ru">Колонка1</Item></Title>
                        <Type source="TypeDomainPattern">
                          <Pattern encoding="TypeDomainPattern" itemCount="1">
                            <PatternItem code="S" typeName="xs:string"/>
                          </Pattern>
                        </Type>
                      </Column>
                      <Column name="Колонка2" order="1">
                        <Title><Item lang="ru">Колонка2</Item></Title>
                        <Type source="TypeDomainPattern">
                          <Pattern encoding="TypeDomainPattern" itemCount="1">
                            <PatternItem code="S" typeName="xs:string"/>
                          </Pattern>
                        </Type>
                      </Column>
                    </Columns>
                  </Table>
                </Page>
              </Pages>
            </Form>"""
        )

        form_text = form_stream_from_object_xml(root).decode("utf-8-sig")
        control_index = extract_control_index_from_bracket(form_text)
        item = next(item for item in control_index["tree"] if item.get("type") == "Table")
        key = item.get("rawKey") or f"{item.get('page', '')}/{item.get('name', '')}"
        view = control_index["data"][key]["raw"][2][2][1]

        self.assertEqual(view[0], "23")
        self.assertEqual(view[1], "117644301")
        self.assertEqual(view[20], "0")
        self.assertEqual(view[23][0], "2")
        self.assertEqual(view[23][1][0], "737535a4-21e6-4971-8513-3e3173a9fedd")
        first_column_body = view[23][1][1][1][1]
        self.assertEqual(len(first_column_body), 52)
        self.assertEqual(first_column_body[0], "23")
        self.assertEqual(first_column_body[35], ['"Pattern"', ['"S"']])
        self.assertEqual(first_column_body[38], "381ed624-9217-4e63-85db-c4c3cb87daae")

    def test_table_column_preserves_arbitrary_type_and_editor_control(self) -> None:
        root = ET.fromstring(
            """<Form>
              <Title><Item lang="ru">Main</Item></Title>
              <Pages>
                <Page name="Main">
                  <Table name="Rows" id="1">
                    <Columns>
                      <Column name="ПроизвольнаяКолонка" order="0">
                        <Title><Item lang="ru">Произвольная колонка</Item></Title>
                        <EditorControl>ChoiceField</EditorControl>
                        <Type source="emptyPattern">
                          <Pattern encoding="TypeDomainPattern" itemCount="0"/>
                        </Type>
                      </Column>
                    </Columns>
                  </Table>
                </Page>
              </Pages>
            </Form>"""
        )

        form_text = form_stream_from_object_xml(root).decode("utf-8-sig")
        control_index = extract_control_index_from_bracket(form_text)
        item = next(item for item in control_index["tree"] if item.get("type") == "Table")
        key = item.get("rawKey") or f"{item.get('page', '')}/{item.get('name', '')}"
        view = control_index["data"][key]["raw"][2][2][1]
        first_column_body = view[23][1][1][1][1]

        self.assertEqual(first_column_body[35], ['"Pattern"'])
        self.assertEqual(first_column_body[38], "64483e7f-3833-48e2-8c75-2c31aac49f6e")

    def test_platform_current_root_profile_for_table_value_edit(self) -> None:
        root = ET.fromstring(
            """<Form>
              <Title><Item lang="ru">Авансы по договорам комиссии</Item></Title>
              <Width>885</Width>
              <Height>244</Height>
              <SerializationCounter>12</SerializationCounter>
              <Attributes>
                <Attribute name="РегистрНакопленияСписок" id="9" slot="0">
                  <Type source="TypeDomainPattern">
                    <Pattern encoding="TypeDomainPattern" itemCount="1">
                      <PatternItem code="#" uuid="acf6192e-81ca-46ef-93a6-5a6968b78663"/>
                    </Pattern>
                  </Type>
                </Attribute>
                <Attribute name="ПолеВвода1" id="11" slot="1">
                  <Type source="TypeDomainPattern">
                    <Pattern encoding="TypeDomainPattern" itemCount="1">
                      <PatternItem code="S" typeName="xs:string"/>
                    </Pattern>
                  </Type>
                </Attribute>
              </Attributes>
              <Pages>
                <Page name="Main">
                  <Table name="РегистрНакопленияСписок" id="1">
                    <DataPath>РегистрНакопленияСписок</DataPath>
                    <Columns>
                      <Column name="Колонка1" order="0">
                        <Title><Item lang="ru">Колонка1</Item></Title>
                        <Type source="TypeDomainPattern">
                          <Pattern encoding="TypeDomainPattern" itemCount="1">
                            <PatternItem code="S" typeName="xs:string"/>
                          </Pattern>
                        </Type>
                      </Column>
                      <Column name="Колонка2" order="1">
                        <Title><Item lang="ru">Колонка2</Item></Title>
                        <Type source="TypeDomainPattern">
                          <Pattern encoding="TypeDomainPattern" itemCount="1">
                            <PatternItem code="S" typeName="xs:string"/>
                          </Pattern>
                        </Type>
                      </Column>
                    </Columns>
                    <Position left="8" top="33" right="772" bottom="300">
                      <Bindings>
                        <DimensionBinding dimension="height" value="0"/>
                        <DimensionBinding dimension="minHeight" value="0"/>
                        <DimensionBinding dimension="stretch" value="0"/>
                        <DimensionBinding dimension="width" value="0"/>
                      </Bindings>
                    </Position>
                  </Table>
                  <CommandBar name="ДействияФормы" id="2">
                    <Position left="0" top="0" right="780" bottom="25">
                      <Bindings>
                        <DimensionBinding dimension="height" mode="0" targetId="2" side="bottom"/>
                        <DimensionBinding dimension="minHeight" value="0"/>
                        <DimensionBinding dimension="stretch" value="0"/>
                        <DimensionBinding dimension="width" value="0"/>
                      </Bindings>
                    </Position>
                  </CommandBar>
                  <LabelDecoration name="НадписьПолеВвода1" id="3">
                    <Title><Item lang="ru">Поле ввода1:</Item></Title>
                    <TextPosition>0</TextPosition>
                    <Position left="155" top="5" right="223" bottom="25">
                      <Bindings>
                        <DimensionBinding dimension="height" mode="0" targetId="3" side="bottom"/>
                        <DimensionBinding dimension="minHeight" value="0"/>
                        <DimensionBinding dimension="stretch" value="1"/>
                        <DimensionBinding dimension="width" mode="0" targetId="3" side="right"/>
                      </Bindings>
                    </Position>
                  </LabelDecoration>
                  <InputField name="ПолеВвода1" id="4">
                    <DataPath>ПолеВвода1</DataPath>
                    <Position left="228" top="5" right="534" bottom="25">
                      <Bindings>
                        <DimensionBinding dimension="height" mode="0" targetId="4" side="bottom"/>
                        <DimensionBinding dimension="minHeight" value="0"/>
                        <DimensionBinding dimension="stretch" value="0"/>
                        <DimensionBinding dimension="width" value="0"/>
                      </Bindings>
                    </Position>
                  </InputField>
                </Page>
              </Pages>
            </Form>"""
        )

        stream = parse_list_stream_document(form_stream_from_object_xml(root).decode("utf-8-sig")).value
        root_record = stream[1]
        root_panel_info = root_record[2][1][1]
        controls = root_record[2][2]

        self.assertEqual(root_record[1][1:], ["4", "4294967295"])
        self.assertEqual(root_record[10], "12")
        self.assertEqual(root_panel_info[2:8], ["0"] * 6)
        self.assertEqual(root_panel_info[18], ["2", "788", "1", "1", "3", "0", "0", "81", "0"])
        self.assertEqual(root_panel_info[19], ["2", "300", "0", "1", "4", "0", "0", "0", "0"])
        self.assertEqual(controls[1][3][-3:], ["4", "0", "0"])
        self.assertEqual(controls[2][3][-4:], ["1", "1", "1", "0"])
        self.assertEqual(controls[3][3][-4:], ["2", "2", "0", "0"])
        self.assertEqual(controls[4][3][-4:], ["3", "3", "0", "0"])
        self.assertEqual(stream[2][3], ["2", ["1", ["1", ["0"]]], ["4", ["1", ["1"]]]])
        self.assertEqual(stream[3], ["00000000-0000-0000-0000-000000000000", "0"])

    def test_build_bin_uses_platform_extended_root_record_for_sized_forms(self) -> None:
        root = ET.fromstring(
            """<Form version="0.1">
              <Title><Item lang="ru">Main</Item></Title>
              <Width>1244</Width>
              <Height>1120</Height>
              <Pages><Page name="Main"/></Pages>
            </Form>"""
        )

        form_text = form_stream_from_object_xml(root).decode("utf-8-sig")
        stream = parse_list_stream_document(form_text).value
        root_record = stream[1]

        self.assertEqual(root_record[0], "18")
        self.assertEqual(len(root_record) - 1, 13)
        self.assertEqual(root_record[10:], ["3", "1244", "1120", "96"])

    def test_form_serialization_profile_preserves_root_record_and_page_state(self) -> None:
        root = ET.fromstring(
            """<Form version="0.1">
              <Title><Item lang="ru">Main</Item></Title>
              <Width>995</Width>
              <Height>503</Height>
              <SerializationCounter>2</SerializationCounter>
              <SerializationProfile>
                <RootRecord recordKind="18" titleMarker="163" titleScope="4294967295" slot5="1" slot6="0" slot7="1" slot8="4" slot9="4" slot10="2"/>
                <RootPanel pageCapacity="2" currentPageIndex="0">
                  <BaseStyle>
                    <TextColor value="143" recordKind="4" recordSubKind="2" tailKind="2">143</TextColor>
                    <BackColor value="-11" recordKind="4" recordSubKind="3" tailKind="3">-11</BackColor>
                    <BorderColor value="0" recordKind="4" recordSubKind="4" tailKind="4">auto</BorderColor>
                  </BaseStyle>
                  <DependencyGroup order="1">
                    <Dependency targetId="47" dimension="bottom"/>
                    <Dependency targetId="119" dimension="bottom"/>
                  </DependencyGroup>
                  <DependencyGroup order="2"/>
                  <DependencyGroup order="3">
                    <Dependency targetId="119" dimension="right"/>
                  </DependencyGroup>
                  <DependencyGroup order="4"/>
                  <DependencyGroup order="5"/>
                  <PageState name="СтраницаСтраницаНетОрганизаций" styleMode="2">
                    <Title><Item lang="ru">Пустой список организаций</Item></Title>
                  </PageState>
                  <PageLayout page="0" left="8" top="8" width="987" height="495" horizontalMode="8" verticalMode="8"/>
                </RootPanel>
              </SerializationProfile>
              <Pages><Page name="Main"/></Pages>
            </Form>"""
        )

        form_text = form_stream_from_object_xml(root).decode("utf-8-sig")
        stream = parse_list_stream_document(form_text).value
        root_record = stream[1]
        root_panel_info = root_record[2][1][1]
        page_state = root_panel_info[14][2]

        self.assertEqual(root_record[1][1:], ["163", "4294967295"])
        self.assertEqual(root_record[10:], ["2", "995", "503", "96"])
        self.assertEqual(root_panel_info[0][2], ["4", "2", ["143"], "2"])
        self.assertEqual(root_panel_info[0][3], ["4", "3", ["-11"], "3"])
        self.assertEqual(root_panel_info[0][6], ["4", "4", ["0"], "4"])
        self.assertEqual(root_panel_info[3:11], [
            "2",
            ["0", "47", "1"],
            ["0", "119", "1"],
            "0",
            "1",
            ["0", "119", "3"],
            "0",
            "0",
        ])
        self.assertEqual(root_panel_info[13], "0")
        self.assertEqual(root_panel_info[19:23], [
            ["2", "8", "1", "1", "1", "0", "0", "0", "0"],
            ["2", "8", "0", "1", "2", "0", "0", "0", "0"],
            ["2", "987", "1", "1", "3", "0", "0", "8", "0"],
            ["2", "495", "0", "1", "4", "0", "0", "8", "0"],
        ])
        self.assertEqual(page_state[1][2][1], '"Пустой список организаций"')
        self.assertEqual(page_state[2][6], "2")
        self.assertEqual(page_state[6], '"СтраницаСтраницаНетОрганизаций"')

    def test_default_command_bar_geometry_uses_platform_name_profile(self) -> None:
        root = ET.fromstring(
            """<Form>
              <Title><Item lang="ru">Main</Item></Title>
              <Pages>
                <Page name="Main">
                  <CommandBar name="КоманднаяПанель1" id="2">
                    <Position left="0" top="0" right="100" bottom="25">
                      <Bindings>
                        <DimensionBinding dimension="height" mode="0" targetId="2" side="bottom"/>
                        <DimensionBinding dimension="minHeight" value="0"/>
                        <DimensionBinding dimension="stretch" value="0"/>
                        <DimensionBinding dimension="width" value="0"/>
                      </Bindings>
                    </Position>
                  </CommandBar>
                  <CommandBar name="ДействияФормы" id="3">
                    <Position left="0" top="75" right="100" bottom="100">
                      <Bindings>
                        <DimensionBinding dimension="height" mode="0" targetId="3" side="bottom"/>
                        <DimensionBinding dimension="minHeight" value="1"/>
                        <DimensionBinding dimension="stretch" value="0"/>
                        <DimensionBinding dimension="width" value="0"/>
                      </Bindings>
                    </Position>
                  </CommandBar>
                </Page>
              </Pages>
            </Form>"""
        )

        stream = parse_list_stream_document(form_stream_from_object_xml(root).decode("utf-8-sig")).value
        controls = {control[1]: control for control in self._find_controls(stream, "e69bf21d-97b2-4f37-86db-675aea9ec2cb")}

        self.assertEqual(controls["2"][3][-4:], ["0", "1", "1", "0"])
        self.assertEqual(controls["3"][3][-4:], ["1", "1", "1", "0"])

    def test_compact_command_bar_geometry_roundtrips_two_dimension_profile(self) -> None:
        root = ET.fromstring(
            """<Form>
              <Title><Item lang="ru">Main</Item></Title>
              <Pages>
                <Page name="Main">
                  <CommandBar name="КонтекстноеМенюМокселя" id="126">
                    <Position left="2" top="18" right="102" bottom="36">
                      <Bindings>
                        <Binding coordinate="top" value="20"/>
                        <Binding coordinate="bottom" value="6"/>
                        <Binding coordinate="left" value="21"/>
                        <Binding coordinate="right" value="0"/>
                        <Binding coordinate="verticalCenter" value="0"/>
                        <Binding coordinate="horizontalCenter" value="0"/>
                        <DimensionBinding dimension="height" value="0"/>
                        <DimensionBinding dimension="minHeight" value="4"/>
                      </Bindings>
                    </Position>
                  </CommandBar>
                </Page>
              </Pages>
            </Form>"""
        )

        stream = parse_list_stream_document(form_stream_from_object_xml(root).decode("utf-8-sig")).value
        controls = {control[1]: control for control in self._find_controls(stream, "e69bf21d-97b2-4f37-86db-675aea9ec2cb")}

        self.assertEqual(
            controls["126"][3],
            ["3", "2", "18", "102", "36", "3", "20", "6", "21", "0", "0", "0", "0", "0", "4"],
        )

    def test_dump_preserves_two_segment_command_bar_dimension_profile(self) -> None:
        geometry = [
            "8",
            "0",
            "267",
            "400",
            "292",
            "1",
            ["0", ["2", "3", "1", "-25"], ["2", "-1", "6", "0"]],
            ["0", ["2", "0", "1", "0"], ["2", "-1", "6", "0"]],
            ["0", ["2", "0", "2", "0"], ["2", "-1", "6", "0"]],
            ["0", ["2", "0", "3", "0"], ["2", "-1", "6", "0"]],
            ["0", ["2", "-1", "6", "0"], ["2", "-1", "6", "0"]],
            ["0", ["2", "-1", "6", "0"], ["2", "-1", "6", "0"]],
            "1",
            ["0", "3", "1"],
            "1",
            ["0", "3", "0"],
            "0",
            "0",
            "0",
            "0",
            "0",
            "1",
            "2",
            "1",
            "1",
        ]
        parent = ET.Element("CommandBar")

        add_geometry(parent, {"id": "3", "raw": [geometry]}, {"3": {"name": "ОсновныеДействияФормы"}})

        position = parent.find("Position")
        self.assertIsNotNone(position)
        assert position is not None
        self.assertEqual(position.get("dimensionProfile"), "inlineSegmented")
        self.assertEqual(position.get("dimensionSegments"), "1 1")
        self.assertEqual(position.get("layoutTail"), "0 0 0 0 0 1 2 1 1")
        self.assertEqual(geometry_stream_from_xml("CommandBar", position), geometry)

    def test_picture_decoration_serialization_profile_roundtrips_named_slots(self) -> None:
        with TemporaryDirectory() as temp_dir:
            asset_root = Path(temp_dir)
            (asset_root / "Items" / "Image1").mkdir(parents=True)
            (asset_root / "Items" / "Image1" / "Picture.gif").write_bytes(b"GIF89a")
            root = ET.fromstring(
                """<Form>
                  <Title><Item lang="ru">Main</Item></Title>
                  <Pages>
                    <Page name="Main">
                      <PictureDecoration name="Image1" id="5">
                        <Picture file="Items/Image1/Picture.gif"/>
                        <SerializationProfile displayMode="4" displayState="1" pictureStyleMode="4">
                          <StyleProfile mode="2" state="1" visible="1" defaultMode="2"/>
                        </SerializationProfile>
                      </PictureDecoration>
                    </Page>
                  </Pages>
                </Form>"""
            )

            stream = parse_list_stream_document(form_stream_from_object_xml(root, asset_root).decode("utf-8-sig")).value
        image = self._find_control(stream, "151ef23e-6bb2-4681-83d0-35bc2217230c")

        self.assertIsNotNone(image)
        assert image is not None
        info = image[2][1]
        self.assertEqual(info[2], "4")
        self.assertEqual(info[3], "1")
        self.assertEqual(info[4][1], "4")
        self.assertEqual(info[0][16:20], ["2", "1", "1", "2"])

    def test_dump_writes_picture_decoration_serialization_profile(self) -> None:
        base = [
            "19",
            "1",
            ["3", "3", ["-1"]],
            ["4", "4", ["0"], "4"],
            ["6", "2", "0", ["-20"], "0"],
            "0",
            ["4", "3", ["-22"], "3"],
            ["4", "4", ["0"], "4"],
            ["4", "4", ["0"], "4"],
            ["4", "3", ["-7"], "3"],
            ["4", "3", ["-21"], "3"],
            ["3", "0", ["0"], "0", "0", "0", "48312c09-257f-4b29-b280-284dd89efc1e"],
            ["1", "0"],
            "0",
            "0",
            "100",
            "2",
            "1",
            "1",
            "2",
        ]
        picture_style = ["10", "4"]
        node = ET.Element("PictureDecoration")
        item_data = {"raw": ["151ef23e-6bb2-4681-83d0-35bc2217230c", "5", ["1", [base, "20", "4", "1", picture_style]]]}

        add_picture_decoration_serialization_profile(node, "Image", item_data)

        profile = node.find("SerializationProfile")
        self.assertIsNotNone(profile)
        assert profile is not None
        self.assertEqual(profile.get("displayMode"), "4")
        self.assertEqual(profile.get("displayState"), "1")
        self.assertEqual(profile.get("pictureStyleMode"), "4")
        style = profile.find("StyleProfile")
        self.assertIsNotNone(style)
        assert style is not None
        self.assertEqual(style.get("mode"), "2")
        self.assertEqual(style.get("state"), "1")
        self.assertEqual(style.get("visible"), "1")
        self.assertEqual(style.get("defaultMode"), "2")

    def test_command_bar_action_graph_preserves_platform_profile_flags(self) -> None:
        root = ET.fromstring(
            """<Form>
              <Title><Item lang="ru">Main</Item></Title>
              <Pages>
                <Page name="Main">
                  <CommandBar name="Commands" id="6">
                    <SerializationProfile>
                      <ActionGraph
                        actionPlacement="3"
                        actionAlignment="4"
                        commandSource="5"
                        actionProfileState="11"
                        actionProfileFlag1="12"
                        actionProfileFlag2="13"
                        presentationScope="7"
                        presentationScopeEnabled="0"
                        presentationScopeUuid="00000000-0000-0000-0000-000000000000"
                        buttonPanelMode="0"
                        buttonPanelState="0"
                        buttonPanelVisible="0"
                        buttonPanelDefaultMode="0"/>
                    </SerializationProfile>
                    <Buttons rootUuid="48312c09-257f-4b29-b280-284dd89efc1e" rootKind="3" rootFlag="1">
                      <Actions/>
                      <Groups/>
                    </Buttons>
                  </CommandBar>
                </Page>
              </Pages>
            </Form>"""
        )

        stream = parse_list_stream_document(form_stream_from_object_xml(root).decode("utf-8-sig")).value
        bar = self._find_control(stream, "e69bf21d-97b2-4f37-86db-675aea9ec2cb")

        self.assertIsNotNone(bar)
        assert bar is not None
        record = bar[2][1]
        self.assertEqual(record[3], "3")
        self.assertEqual(record[4], "4")
        self.assertEqual(record[5], "5")
        self.assertEqual(record[11:14], ["11", "12", "13"])
        base = record[0]
        self.assertEqual(base[11][3:7], ["7", "0", "0", "00000000-0000-0000-0000-000000000000"])
        self.assertEqual(base[16:20], ["0", "0", "0", "0"])

    def _find_control(self, value: object, class_id: str) -> list[object] | None:
        if isinstance(value, list):
            if value and value[0] == class_id:
                return value
            for child in value:
                found = self._find_control(child, class_id)
                if found is not None:
                    return found
        return None

    def _find_controls(self, value: object, class_id: str) -> list[list[object]]:
        result: list[list[object]] = []
        if isinstance(value, list):
            if value and value[0] == class_id:
                result.append(value)
            for child in value:
                result.extend(self._find_controls(child, class_id))
        return result

    def test_format_xml_file_pretty_prints_schema_like_xml(self) -> None:
        with TemporaryDirectory() as temp_dir:
            path = Path(temp_dir) / "schema.xsd"
            path.write_text(
                '<?xml version="1.0" encoding="UTF-8"?><xs:schema xmlns:xs="http://www.w3.org/2001/XMLSchema"><xs:element name="A"/></xs:schema>',
                encoding="utf-8",
            )
            format_xml_file(path)
            text = path.read_text(encoding="utf-8")
            self.assertIn("\n  <xs:element name=\"A\"/>\n", text)

    def test_pretty_xml_keeps_multiline_text_on_one_xml_line(self) -> None:
        root = ET.Element("Form")
        title = ET.SubElement(root, "Title")
        item = ET.SubElement(title, "Item", {"lang": "ru"})
        item.text = "Первая строка\nВторая строка"

        xml = pretty_xml_bytes(root).decode("utf-8")

        self.assertIn("Первая строка&#10;Вторая строка", xml)
        self.assertNotIn("Первая строка\nВторая строка", xml)
        self.assertEqual(ET.fromstring(xml).findtext("./Title/Item"), "Первая строка\nВторая строка")

    def test_dump_bin_uses_managed_like_sidecars_for_module_and_pictures(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "Form.bin"
            picture = base64.b64encode(b"GIF89a").decode("ascii")
            bracket = (
                "{"
                '{"MainCaption",1,1,{"ru","Main"}},'
                '{"151ef23e-6bb2-4681-83d0-35bc2217230c",1,{'
                '1,{{19},11,{1,1,{"ru","Image1"}},"#base64:'
                + picture
                + '"},'
                "{8,1,2,3,4,1,"
                "{0,{2,-1,6,0},{2,-1,6,0}},"
                "{0,{2,1,0,22},{2,-1,6,0}},"
                "{0,{2,-1,6,0},{2,-1,6,0}},"
                "{0,{2,1,2,2},{2,-1,6,0}},"
                "{0,{2,-1,6,0},{2,-1,6,0}},"
                "{0,{2,-1,6,0},{2,-1,6,0}},"
                "0,{0,1,1},0,{0,1,3},0,0},"
                '{14,"Image1",0,0,0},'
                "{0}"
                "}}"
                "}"
            ).encode("utf-8")
            module = b"Procedure Run()\nEndProcedure\n"
            source.write_bytes(build_form_bin_container(bracket, module))

            out = root / "Forms" / "Form" / "Ext" / "Form.xml"
            from onec_ordinary_forms.cli import dump_bin

            dump_bin(type("Args", (), {"bin": str(source), "out": str(out), "metadata_json": None})())

            form_dir = out.with_suffix("")
            xml = out.read_text(encoding="utf-8")
            self.assertEqual((form_dir / "Module.bsl").read_bytes(), b"\xef\xbb\xbf" + module)
            self.assertEqual((form_dir / "Items" / "Image1" / "Picture.gif").read_bytes(), b"GIF89a")
            self.assertNotIn('file="Module.bsl"', xml)
            self.assertIn('file="Items/Image1/Picture.gif"', xml)
            self.assertNotIn("Procedure Run", xml)
            self.assertNotIn(picture, xml)

    def test_build_bin_writes_control_xml_edits_into_list_stream(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "Form.bin"
            picture = base64.b64encode(b"GIF89a").decode("ascii")
            bracket = (
                "{"
                '{"MainCaption",1,1,{"ru","Main"}},'
                '{"151ef23e-6bb2-4681-83d0-35bc2217230c",1,{'
                '1,{{19},11,{1,1,{"ru","Image1"}},"#base64:'
                + picture
                + '"},'
                "{8,1,2,3,4,1,"
                "{0,{2,-1,6,0},{2,-1,6,0}},"
                "{0,{2,1,0,22},{2,-1,6,0}},"
                "{0,{2,-1,6,0},{2,-1,6,0}},"
                "{0,{2,1,2,2},{2,-1,6,0}},"
                "{0,{2,-1,6,0},{2,-1,6,0}},"
                "{0,{2,-1,6,0},{2,-1,6,0}},"
                "0,{0,1,1},0,{0,1,3},0,0},"
                '{14,"Image1",0,0,0},'
                "{0}"
                "}}"
                "}"
            ).encode("utf-8")
            source.write_bytes(build_form_bin_container(bracket, b"module"))

            out = root / "Forms" / "Form" / "Ext" / "Form.xml"
            from onec_ordinary_forms.cli import build_bin, dump_bin

            dump_bin(type("Args", (), {"bin": str(source), "out": str(out), "metadata_json": None})())
            tree = ET.parse(out)
            xml_root = tree.getroot()
            image = xml_root.find(".//PictureDecoration[@name='Image1']")
            self.assertIsNotNone(image)
            image.set("name", "Image2")
            title = image.find("./Title/Item")
            self.assertIsNotNone(title)
            title.text = "Image title"
            geometry = image.find("./Position")
            self.assertIsNotNone(geometry)
            geometry.set("left", "42")
            first_binding_from = geometry.find("./Bindings/Binding[@coordinate='top']/From")
            self.assertIsNotNone(first_binding_from)
            first_binding_from.set("offset", "99")
            picture_path = out.with_suffix("") / "Items" / "Image1" / "Picture.gif"
            picture_path.write_bytes(b"GIF89aChanged")
            tree.write(out, encoding="utf-8", xml_declaration=True)

            rebuilt = root / "rebuilt.bin"
            build_bin(type("Args", (), {"xml": str(out), "out_bin": str(rebuilt), "asset_root": None})())
            rebuilt_container = parse_form_bin_container(rebuilt.read_bytes())
            form_text = {file.name: file.payload for file in rebuilt_container.files}["form"].decode("utf-8")
            self.assertIn('"Image2"', form_text)
            self.assertIn("42", form_text)
            self.assertIn("99", form_text)
            self.assertIn(base64.b64encode(b"GIF89aChanged").decode("ascii"), form_text)

    def test_dump_bin_keeps_complex_bindings_structured(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "Form.bin"
            bracket = (
                "{"
                '{"MainCaption",1,1,{"ru","Main"}},'
                '{"Panel","Panel",0,{0,1,2,3,4,0,0,0,0,'
                '{10,1,{4,0,{0},"",-1,-1,1,0,""},{4,0,{0},"",-1,-1,1,0,""},100},'
                '0,0,0,0}}'
                "}"
            ).encode("utf-8")
            module = b""
            source.write_bytes(build_form_bin_container(bracket, module))

            out = root / "Form.xml"
            from onec_ordinary_forms.cli import dump_bin

            dump_bin(type("Args", (), {"bin": str(source), "out": str(out), "metadata_json": None})())

            xml = out.read_text(encoding="utf-8")
            self.assertIn('modeName="compound"', xml)
            self.assertIn('relation="rawList"', xml)
            self.assertIn("<Value", xml)
            self.assertNotIn('edge="[', xml)
            self.assertNotIn('side="edge[', xml)

    def test_panel_dump_keeps_children_with_out_of_range_page_index(self) -> None:
        from onec_ordinary_forms.cli import add_semantic_item

        geometry = [
            "8",
            "1",
            "2",
            "3",
            "4",
            "1",
            "0",
            "0",
            "0",
            "0",
            "0",
            "0",
            "0",
            "0",
            "0",
            "0",
            "0",
            "0",
            "99",
            "0",
            "0",
            "0",
            "0",
        ]
        child = {
            "id": "7",
            "name": "LostInput",
            "type": "InputField",
            "rawKey": "Panel/LostInput",
            "raw": [
                "381ed624-9217-4e63-85db-c4c3cb87daae",
                "7",
                ["9"],
                geometry,
                ["14", '"LostInput"', "4294967295", "0", "0", "0"],
                ["0"],
            ],
        }
        panel = {"id": "1", "name": "Panel", "type": "Panel", "rawKey": "Panel", "child": [child]}
        data = {
            "Panel": {"id": "1", "raw": []},
            "Panel/-pages-": ["Page1"],
            "Panel/Page1": {},
            "Panel/LostInput": {"id": "7", "raw": child["raw"]},
        }
        root = ET.Element("Root")

        add_semantic_item(root, panel, data, "Panel", {}, Path("/tmp"))

        self.assertIsNotNone(root.find(".//InputField[@name='LostInput']"))

    def test_panel_dump_uses_geometry_page_index_before_page_name(self) -> None:
        from onec_ordinary_forms.cli import add_semantic_item

        geometry = [
            "8",
            "1",
            "2",
            "3",
            "4",
            "1",
            "0",
            "0",
            "0",
            "0",
            "0",
            "0",
            "0",
            "0",
            "0",
            "0",
            "0",
            "0",
            "1",
            "0",
            "0",
            "0",
            "0",
        ]
        child = {
            "id": "7",
            "name": "RepeatedName",
            "type": "InputField",
            "page": "Страница1",
            "rawKey": "Panel/RepeatedName",
            "raw": [
                "381ed624-9217-4e63-85db-c4c3cb87daae",
                "7",
                ["9"],
                geometry,
                ["14", '"RepeatedName"', "4294967295", "0", "0", "0"],
                ["0"],
            ],
        }
        panel = {"id": "1", "name": "Panel", "type": "Panel", "rawKey": "Panel", "child": [child]}
        data = {
            "Panel": {"id": "1", "raw": []},
            "Panel/-pages-": ["Страница1", "Параметры"],
            "Panel/Страница1": {},
            "Panel/Параметры": {},
            "Panel/RepeatedName": {"id": "7", "raw": child["raw"]},
        }
        root = ET.Element("Root")

        add_semantic_item(root, panel, data, "Panel", {}, Path("/tmp"))

        fields = root.findall(".//InputField[@name='RepeatedName']")
        self.assertEqual(len(fields), 1)
        second_page = root.findall(".//Page")[1]
        self.assertIsNotNone(second_page.find("./InputField[@name='RepeatedName']"))

    def test_dump_preserves_counted_dimension_geometry_profile(self) -> None:
        from onec_ordinary_forms.cli import add_semantic_item

        geometry = [
            "8", "6", "78", "975", "441", "1",
            ["0", ["2", "-1", "6", "0"], ["2", "-1", "6", "0"]],
            ["0", ["2", "0", "1", "-42"], ["2", "-1", "6", "0"]],
            ["0", ["2", "-1", "6", "0"], ["2", "-1", "6", "0"]],
            ["0", ["2", "0", "3", "-4"], ["2", "-1", "6", "0"]],
            ["0", ["2", "-1", "6", "0"], ["2", "-1", "6", "0"]],
            ["0", ["2", "-1", "6", "0"], ["2", "-1", "6", "0"]],
            "0", "8",
            ["0", "159", "0"], ["0", "160", "0"], ["0", "161", "0"], ["0", "162", "0"],
            ["0", "139", "0"], ["0", "140", "0"], ["0", "141", "0"], ["0", "142", "0"],
            "0", "4",
            ["0", "160", "2"], ["0", "160", "3"], ["0", "140", "2"], ["0", "140", "3"],
            "0", "0", "0", "0", "5", "1", "0",
        ]
        item = {
            "id": "120",
            "name": "Pages",
            "type": "Panel",
            "rawKey": "Pages",
            "raw": [
                "e5cabe59-d992-4d31-8086-3116931aff81",
                "120",
                ["1"],
                geometry,
                ["14", '"Pages"', "4294967295", "0", "0", "0"],
                ["0"],
            ],
        }
        root = ET.Element("Root")

        add_semantic_item(root, item, {"Pages": item}, "Pages", {}, Path("/tmp"))
        position = root.find("./Panel/Position")
        self.assertIsNotNone(position)
        rebuilt = geometry_stream_from_xml("Panel", position, object_id="120")

        self.assertEqual(rebuilt, geometry)

    def test_table_geometry_uses_table_tail_even_when_data_bound(self) -> None:
        position = ET.fromstring(
            """
            <Position left="6" top="9" right="969" bottom="356" layoutGroup="0" layoutOrder="0">
              <Bindings>
                <Binding coordinate="top" mode="0"><From relation="targetEdgeOffset" target="none" side="none" offset="0"/><To relation="targetEdgeOffset" target="none" side="none" offset="0"/></Binding>
                <Binding coordinate="bottom" mode="0"><From relation="targetEdgeOffset" target="parent" side="bottom" offset="-7"/><To relation="targetEdgeOffset" target="none" side="none" offset="0"/></Binding>
                <Binding coordinate="left" mode="0"><From relation="targetEdgeOffset" target="none" side="none" offset="0"/><To relation="targetEdgeOffset" target="none" side="none" offset="0"/></Binding>
                <Binding coordinate="right" mode="0"><From relation="targetEdgeOffset" target="parent" side="right" offset="0"/><To relation="targetEdgeOffset" target="none" side="none" offset="0"/></Binding>
                <Binding coordinate="verticalCenter" mode="0"><From relation="targetEdgeOffset" target="none" side="none" offset="0"/><To relation="targetEdgeOffset" target="none" side="none" offset="0"/></Binding>
                <Binding coordinate="horizontalCenter" mode="0"><From relation="targetEdgeOffset" target="none" side="none" offset="0"/><To relation="targetEdgeOffset" target="none" side="none" offset="0"/></Binding>
              </Bindings>
            </Position>
            """
        )

        geometry = geometry_stream_from_xml("Table", position, page_index=0, page_order=0, data_slot="47")

        self.assertEqual(geometry[-5:], ["0", "0", "1", "0", "0"])

    def test_form_bin_pipeline_keeps_cli_out_of_section_details(self) -> None:
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "Form.bin"
            bracket = b'{{"MainCaption",1,1,{"ru","Main"}}}'
            module = b"Procedure Run()\nEndProcedure\n"
            source.write_bytes(build_form_bin_container(bracket, module))
            calls = []
            observed = {}

            def writer(form_path, module_path, control_index, metadata_path, out_path):
                calls.append((form_path, module_path, control_index, metadata_path, out_path))
                observed["module"] = module_path.read_bytes()
                observed["control_index_pages"] = control_index["data"]["-pages-"]
                out_path.write_text("ok", encoding="utf-8")

            out = root / "Form.xml"
            dump_form_bin_to_xml(source, out, model_xml_writer=writer)

            self.assertEqual(out.read_text(encoding="utf-8"), "ok")
            self.assertEqual(len(calls), 1)
            self.assertEqual(observed["module"], b"\xef\xbb\xbf" + module)
            self.assertEqual(observed["control_index_pages"], ["Main"])

    def test_auto_assign_missing_ids_and_simplified_controls_roundtrip_bin(self) -> None:
        xml_text = """<?xml version="1.0" encoding="UTF-8"?>
<Form version="0.1">
  <Title><Item lang="ru">Тест</Item></Title>
  <Events>
    <Event name="ПередОткрытием">ПередОткрытием</Event>
  </Events>
  <Attributes>
    <Attribute name="ФорматВывода">
      <Type><Pattern><PatternItem code="S"/></Pattern></Type>
    </Attribute>
    <Attribute name="НастройкаКолонок">
      <Type><Pattern><PatternItem code="ValueTable"/></Pattern></Type>
    </Attribute>
  </Attributes>
  <Pages>
    <Page name="Основная">
      <GroupBox name="Группа1">
        <Title><Item lang="ru">Группа 1</Item></Title>
        <Position left="6" top="6" width="300" height="40"/>
      </GroupBox>
      <InputField name="ПолеФормат">
        <DataPath>ФорматВывода</DataPath>
        <Position left="12" top="24" width="160" height="19"/>
      </InputField>
      <CommandBar name="ПанельКоманд">
        <Position left="6" top="50" width="300" height="24"/>
        <Buttons>
          <Groups>
            <Group>
              <Button name="Заполнить">
                <Action handler="ЗаполнитьНажатие"/>
              </Button>
            </Group>
          </Groups>
        </Buttons>
      </CommandBar>
      <Panel name="ПанельРезультата">
        <Position left="6" top="80" width="300" height="140"/>
        <Pages>
          <Page name="Стандартное">
            <LabelDecoration name="НадписьСтандарт">
              <Position left="6" top="6" width="120" height="19"/>
            </LabelDecoration>
          </Page>
          <Page name="Расширенное">
            <HTMLDocumentField name="ПолеHTML">
              <DataPath>ПолеHTML</DataPath>
              <Position left="6" top="6" width="280" height="110"/>
            </HTMLDocumentField>
          </Page>
        </Pages>
      </Panel>
      <Table name="НастройкаКолонок">
        <DataPath>НастройкаКолонок</DataPath>
        <Position left="6" top="226" width="300" height="100"/>
        <Columns>
          <Column name="ИмяКолонки" order="0"><DataPath>ИмяКолонки</DataPath><Type><Pattern><PatternItem code="S"/></Pattern></Type></Column>
          <Column name="ПорядокКолонки" order="1"><DataPath>ПорядокКолонки</DataPath><Type><Pattern><PatternItem code="N"/></Pattern></Type></Column>
          <Column name="Отображать" order="2"><DataPath>Отображать</DataPath><EditorControl>CheckBox</EditorControl><Type><Pattern><PatternItem code="B"/></Pattern></Type></Column>
        </Columns>
      </Table>
    </Page>
  </Pages>
</Form>
"""
        unnamespaced = ET.fromstring(xml_text)
        auto_assign_missing_ids(unnamespaced)
        attrs = unnamespaced.findall("./Attributes/Attribute")
        self.assertEqual([a.get("slot") for a in attrs], ["1", "2"])
        controls = [el for el in unnamespaced.iter() if el.get("name") in {"Группа1", "ПолеФормат", "ПанельКоманд", "ПанельРезультата", "ПолеHTML", "НастройкаКолонок"}]
        self.assertEqual(len({el.get("id") for el in controls if el.get("id")}), 6)

        with TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            src_xml = tmp_path / "src.xml"
            out_bin = tmp_path / "Form.bin"
            dumped_xml = tmp_path / "out.xml"
            src_xml.write_text(xml_text, encoding="utf-8")
            build_form_bin(src_xml, out_bin)
            dump_form_bin(out_bin, dumped_xml)
            validate_xml_file(dumped_xml)

            dumped = ET.parse(dumped_xml).getroot()
            self.assertEqual([e.text for e in dumped.findall("./Events/Event")], ["ПередОткрытием"])
            pages = dumped.findall(".//Panel[@name='ПанельРезультата']/Pages/Page")
            self.assertEqual([p.get("name") for p in pages[:2]], ["Стандартное", "Расширенное"])
            self.assertIsNotNone(pages[1].find("./HTMLDocumentField[@name='ПолеHTML']"))
            self.assertEqual(len(dumped.findall(".//Table[@name='НастройкаКолонок']/Columns/Column")), 3)
            self.assertIn("Заполнить", [b.get("name") for b in dumped.findall(".//CommandBar[@name='ПанельКоманд']//Button")])

    def test_panel_state_kind_5_and_child_page_index_roundtrip(self) -> None:
        raw = [
            "1",
            "0",
            [
                "6",
                [
                    [
                        "1",
                        "2",
                        ["5", "0", ["0", "0", "0", "0", "0", "0", "1"], "0", "0", "0", "Стандартное", ["1", "1", ["ru", "Стандартное"]]],
                        ["5", "0", ["0", "0", "0", "0", "0", "0", "1"], "0", "0", "0", "Расширенное", ["1", "1", ["ru", "Расширенное"]]],
                    ]
                ],
            ],
        ]
        self.assertEqual([p["name"] for p in panel_pages_from_raw(raw)], ["Стандартное", "Расширенное"])

        position = ET.fromstring('<Position left="6" top="6" width="120" height="40"/>')
        geom = geometry_stream_from_xml("HTMLDocumentField", position, object_id="219", page_index=1, page_order=1)
        self.assertEqual(geom[-2:], ["1", "1"])
        data = {"Panel/Child": {"raw": ["1", "0", geom]}}
        self.assertEqual(child_page_index(data, "Panel", {"rawKey": "Panel/Child"}), 1)

    def test_command_bar_short_descriptor_sets_name_and_supports_kind_6_and_7(self) -> None:
        button_node = ET.Element("Button", {"order": "1"})
        short_desc = ["7", '"ДвиженияДокументаПоРегистрам"', "0", "2", ["1", "1", ['"ru"', '"Движения"']], "1", "33eb", "217", "1e2", "0", "0", "1", "0"]
        add_command_bar_button_descriptor(button_node, short_desc)
        self.assertEqual(button_node.get("name"), "ДвиженияДокументаПоРегистрам")
        self.assertTrue(button_node.get("descriptor"))

        parent = ET.Element("CommandBar")
        items = [
            "5", "33eb", "526", "1", "2",
            ["6", "11111111-1111-1111-1111-111111111111", "1", "22222222-2222-2222-2222-222222222222", ["3", '"Действие1"', ["1", "0"]], "0", "1"],
            ["7", "33333333-3333-3333-3333-333333333333", "1", "22222222-2222-2222-2222-222222222222", ["3", '"Действие2"', ["1", "0"]], "0", "1"],
            "0",
        ]
        add_command_bar_buttons(parent, items)
        actions = parent.findall("./Buttons/Actions/Action")
        self.assertEqual([(a.get("recordKind"), a.get("handler")) for a in actions], [("6", "Действие1"), ("7", "Действие2")])

    def test_bracket_extract_props_structured_and_backslashes(self) -> None:
        self.assertEqual(clean_atom(r'"C:\temp\file.txt"'), r"C:\temp\file.txt")
        self.assertEqual(quote_atom(r"C:\temp\file"), r'"C:\temp\file"')

        structured = '{1,0,{{0},1,{2,{{"1",0},"0","ОбработкаОбъект",{"Pattern",{"S"}},0},{{"3",0},"0","ФорматВывода",{"Pattern",{"S"}},0}},"FakeOuter",{"Pattern",{"S"}}},0}'
        parsed = extract_control_index_from_bracket(structured)
        self.assertEqual([(p["id"], p["name"]) for p in parsed["props"]], [("1", "ОбработкаОбъект"), ("3", "ФорматВывода")])

    def test_find_base_info_record_distinguishes_wrapper(self) -> None:
        geographical_wrapper = ["19", "4294967295", ["10", "0", ["0"]] + ["0"] * 10]
        found = find_base_info_record(geographical_wrapper)
        self.assertIsNotNone(found)
        self.assertEqual(found[0], "10")

    def test_root_panel_3_element_auto_colors_preserve_auto_mode(self) -> None:
        style = ET.Element("BaseStyle")
        add_root_panel_base_color_node(style, "BackColor", ["3", "4", ["0"]])
        back = style.find("BackColor")
        self.assertIsNotNone(back)
        self.assertEqual(back.get("kind"), "Auto")
        self.assertEqual(back.text, "auto")
        self.assertEqual(color_record_from_xml(style, "BackColor"), ["3", "4", ["0"]])

        legacy_dumped = ET.fromstring(
            '<BaseStyle><BorderColor value="0" recordKind="3" recordSubKind="4" kind="Absolute" rgb="#000000">#000000</BorderColor></BaseStyle>'
        )
        self.assertEqual(color_record_from_xml(legacy_dumped, "BorderColor"), ["3", "4", ["0"]])

        base = extended_base_info_record_from_xml(ET.Element("LabelDecoration"))
        self.assertEqual(base[6], ["4", "4", ["0"], "4"])


    def form_stream_of(self, bin_path: Path) -> bytes:
        container = parse_form_bin_container(bin_path.read_bytes())
        return next(file.payload for file in container.files if file.name == "form")

    def test_build_bin_with_base_keeps_untouched_stream_identical(self) -> None:
        xml_text = """<?xml version="1.0" encoding="UTF-8"?>
<Form version="0.1">
  <Title><Item lang="ru">Хирургическая сборка</Item></Title>
  <Events><Event name="ПриОткрытии">ПриОткрытии</Event></Events>
  <Attributes>
    <Attribute name="Реквизит"><Type><Pattern><PatternItem code="S"/></Pattern></Type></Attribute>
  </Attributes>
  <Pages>
    <Page name="Основная">
      <GroupBox name="Группа1"><Title><Item lang="ru">Группа</Item></Title><Position left="6" top="6" width="300" height="40"/></GroupBox>
      <Button name="Кнопка1"><Title><Item lang="ru">Кнопка</Item></Title><Action handler="Кнопка1Нажатие"/><Position left="6" top="56" width="100" height="24"/></Button>
    </Page>
  </Pages>
</Form>
"""
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "Form.xml"
            source.write_text(xml_text, encoding="utf-8")
            first_bin = root / "first.bin"
            build_form_bin(source, first_bin)
            dumped = root / "dumped.xml"
            dump_form_bin(first_bin, dumped)
            patched_bin = root / "patched.bin"
            build_form_bin(dumped, patched_bin, base_bin=first_bin)
            self.assertEqual(self.form_stream_of(first_bin), self.form_stream_of(patched_bin))

    def test_build_bin_with_base_patches_title_and_keeps_controls(self) -> None:
        xml_text = """<?xml version="1.0" encoding="UTF-8"?>
<Form version="0.1">
  <Title><Item lang="ru">Исходный заголовок</Item></Title>
  <Pages>
    <Page name="Основная">
      <Button name="Кнопка1"><Title><Item lang="ru">Кнопка</Item></Title><Action handler="Кнопка1Нажатие"/><Position left="6" top="6" width="100" height="24"/></Button>
    </Page>
  </Pages>
</Form>
"""
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "Form.xml"
            source.write_text(xml_text, encoding="utf-8")
            base_bin = root / "base.bin"
            build_form_bin(source, base_bin)
            dumped = root / "dumped.xml"
            dump_form_bin(base_bin, dumped)

            tree = ET.parse(dumped)
            tree.getroot().find("./Title/Item").text = "Новый заголовок"
            edited = root / "edited.xml"
            tree.write(edited, encoding="utf-8", xml_declaration=True)

            patched_bin = root / "patched.bin"
            build_form_bin(edited, patched_bin, base_bin=base_bin)
            result = root / "result.xml"
            dump_form_bin(patched_bin, result)

            result_root = ET.parse(result).getroot()
            self.assertEqual(result_root.findtext("./Title/Item"), "Новый заголовок")
            self.assertEqual([b.get("name") for b in result_root.findall(".//Button")], ["Кнопка1"])

    def test_build_bin_with_base_adds_and_removes_controls(self) -> None:
        xml_text = """<?xml version="1.0" encoding="UTF-8"?>
<Form version="0.1">
  <Title><Item lang="ru">Правка контролов</Item></Title>
  <Pages>
    <Page name="Основная">
      <Button name="Кнопка1"><Title><Item lang="ru">Кнопка</Item></Title><Action handler="Кнопка1Нажатие"/><Position left="6" top="6" width="100" height="24"/></Button>
    </Page>
  </Pages>
</Form>
"""
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "Form.xml"
            source.write_text(xml_text, encoding="utf-8")
            base_bin = root / "base.bin"
            build_form_bin(source, base_bin)
            dumped = root / "dumped.xml"
            dump_form_bin(base_bin, dumped)

            tree = ET.parse(dumped)
            page = tree.getroot().find("./Pages/Page")
            label = ET.SubElement(page, "LabelDecoration")
            label.set("name", "НоваяНадпись")
            title = ET.SubElement(label, "Title")
            ET.SubElement(title, "Item", {"lang": "ru"}).text = "Новая надпись"
            position = ET.SubElement(label, "Position")
            position.set("left", "8")
            position.set("top", "40")
            position.set("width", "140")
            position.set("height", "19")
            added_xml = root / "added.xml"
            tree.write(added_xml, encoding="utf-8", xml_declaration=True)

            added_bin = root / "added.bin"
            build_form_bin(added_xml, added_bin, base_bin=base_bin)
            added_result = root / "added_result.xml"
            dump_form_bin(added_bin, added_result)
            added_root = ET.parse(added_result).getroot()
            self.assertIsNotNone(added_root.find(".//LabelDecoration[@name='НоваяНадпись']"))
            self.assertIsNotNone(added_root.find(".//Button[@name='Кнопка1']"))

            page = added_root.find("./Pages/Page")
            for element in list(page):
                if element.get("name") == "Кнопка1":
                    page.remove(element)
            removed_xml = root / "removed.xml"
            added_root_tree = ET.ElementTree(added_root)
            added_root_tree.write(removed_xml, encoding="utf-8", xml_declaration=True)
            removed_bin = root / "removed.bin"
            build_form_bin(removed_xml, removed_bin, base_bin=base_bin)
            removed_result = root / "removed_result.xml"
            dump_form_bin(removed_bin, removed_result)
            removed_root = ET.parse(removed_result).getroot()
            self.assertIsNone(removed_root.find(".//Button[@name='Кнопка1']"))
            self.assertIsNotNone(removed_root.find(".//LabelDecoration[@name='НоваяНадпись']"))

    def test_build_bin_with_base_renames_attribute_and_keeps_binding(self) -> None:
        base_xml = """<?xml version="1.0" encoding="UTF-8"?>
<Form version="0.1">
  <Title><Item lang="ru">Реквизиты</Item></Title>
  <Attributes>
    <Attribute name="СтароеИмя"><Type><Pattern><PatternItem code="S"/></Pattern></Type></Attribute>
  </Attributes>
  <Pages>
    <Page name="Основная">
      <InputField name="СтароеИмя"><DataPath>СтароеИмя</DataPath><Position left="8" top="8" width="160" height="19"/></InputField>
    </Page>
  </Pages>
</Form>
"""
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "Form.xml"
            source.write_text(base_xml, encoding="utf-8")
            base_bin = root / "base.bin"
            build_form_bin(source, base_bin)

            tree = ET.parse(source)
            xml_root = tree.getroot()
            xml_root.find("./Attributes/Attribute").set("name", "НовоеИмя")
            field = xml_root.find(".//InputField")
            field.set("name", "НовоеИмя")
            field.find("DataPath").text = "НовоеИмя"
            edited = root / "Edited.xml"
            tree.write(edited, encoding="utf-8", xml_declaration=True)

            patched_bin = root / "patched.bin"
            build_form_bin(edited, patched_bin, base_bin=base_bin)
            result = root / "result.xml"
            dump_form_bin(patched_bin, result)

            result_root = ET.parse(result).getroot()
            names = [item.get("name") for item in result_root.findall("./Attributes/Attribute")]
            self.assertIn("НовоеИмя", names)
            self.assertNotIn("СтароеИмя", names)
            bound = [
                element.get("name")
                for element in result_root.findall(".//InputField")
                if (element.findtext("DataPath") or "") == "НовоеИмя"
            ]
            self.assertTrue(bound)

    def test_build_bin_with_base_adds_attribute_and_binds_field(self) -> None:
        base_xml = """<?xml version="1.0" encoding="UTF-8"?>
<Form version="0.1">
  <Title><Item lang="ru">Реквизиты</Item></Title>
  <Attributes>
    <Attribute name="Реквизит1"><Type><Pattern><PatternItem code="S"/></Pattern></Type></Attribute>
  </Attributes>
  <Pages>
    <Page name="Основная">
      <InputField name="Реквизит1"><DataPath>Реквизит1</DataPath><Position left="8" top="8" width="160" height="19"/></InputField>
    </Page>
  </Pages>
</Form>
"""
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "Form.xml"
            source.write_text(base_xml, encoding="utf-8")
            base_bin = root / "base.bin"
            build_form_bin(source, base_bin)

            tree = ET.parse(source)
            xml_root = tree.getroot()
            attributes = xml_root.find("Attributes")
            attribute = ET.SubElement(attributes, "Attribute")
            attribute.set("name", "Реквизит2")
            ET.SubElement(ET.SubElement(attribute, "Type"), "Pattern").append(
                ET.Element("PatternItem", {"code": "S"})
            )
            page = xml_root.find("./Pages/Page")
            field = ET.SubElement(page, "InputField")
            field.set("name", "Реквизит2")
            ET.SubElement(field, "DataPath").text = "Реквизит2"
            position = ET.SubElement(field, "Position")
            for key, value in {"left": "8", "top": "40", "width": "160", "height": "19"}.items():
                position.set(key, value)
            edited = root / "Edited.xml"
            tree.write(edited, encoding="utf-8", xml_declaration=True)

            patched_bin = root / "patched.bin"
            build_form_bin(edited, patched_bin, base_bin=base_bin)
            result = root / "result.xml"
            dump_form_bin(patched_bin, result)

            result_root = ET.parse(result).getroot()
            names = [item.get("name") for item in result_root.findall("./Attributes/Attribute")]
            self.assertIn("Реквизит1", names)
            self.assertIn("Реквизит2", names)
            bound = [
                element.get("name")
                for element in result_root.findall(".//InputField")
                if (element.findtext("DataPath") or "") == "Реквизит2"
            ]
            self.assertTrue(bound)

    def test_build_bin_with_base_adds_and_removes_table_columns(self) -> None:
        base_xml = """<?xml version="1.0" encoding="UTF-8"?>
<Form version="0.1">
  <Title><Item lang="ru">Таблица</Item></Title>
  <Pages>
    <Page name="Основная">
      <Table name="Таблица1">
        <Position left="8" top="8" width="400" height="200"/>
        <Columns>
          <Column name="Колонка1"><Title><Item lang="ru">Первая</Item></Title><EditorControl>InputField</EditorControl><Type><Pattern><PatternItem code="S"/></Pattern></Type></Column>
          <Column name="Колонка2"><Title><Item lang="ru">Вторая</Item></Title><EditorControl>InputField</EditorControl><Type><Pattern><PatternItem code="S"/></Pattern></Type></Column>
        </Columns>
      </Table>
    </Page>
  </Pages>
</Form>
"""
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "Form.xml"
            source.write_text(base_xml, encoding="utf-8")
            base_bin = root / "base.bin"
            build_form_bin(source, base_bin)

            tree = ET.parse(source)
            table = next(tree.getroot().iter("Table"))
            columns = table.find("Columns")
            column = ET.SubElement(columns, "Column")
            column.set("name", "Колонка3")
            ET.SubElement(ET.SubElement(column, "Title"), "Item", {"lang": "ru"}).text = "Третья"
            ET.SubElement(column, "EditorControl").text = "InputField"
            ET.SubElement(ET.SubElement(column, "Type"), "Pattern").append(
                ET.Element("PatternItem", {"code": "S"})
            )
            edited = root / "Edited.xml"
            tree.write(edited, encoding="utf-8", xml_declaration=True)
            patched = root / "patched.bin"
            build_form_bin(edited, patched, base_bin=base_bin)
            result = root / "result.xml"
            dump_form_bin(patched, result)
            names = [item.get("name") for item in ET.parse(result).getroot().iter("Column")]
            self.assertEqual(names, ["Колонка1", "Колонка2", "Колонка3"])

            remove_tree = ET.parse(source)
            remove_columns = next(remove_tree.getroot().iter("Table")).find("Columns")
            remove_columns.remove(remove_columns.find("Column"))
            removed_xml = root / "Removed.xml"
            remove_tree.write(removed_xml, encoding="utf-8", xml_declaration=True)
            removed_bin = root / "removed.bin"
            build_form_bin(removed_xml, removed_bin, base_bin=base_bin)
            removed_result = root / "removed.xml"
            dump_form_bin(removed_bin, removed_result)
            remaining = [item.get("name") for item in ET.parse(removed_result).getroot().iter("Column")]
            self.assertEqual(remaining, ["Колонка2"])

    def test_explicit_parent_bindings_survive_roundtrip(self) -> None:
        xml_text = """<?xml version="1.0" encoding="UTF-8"?>
<Form version="0.1">
  <Title><Item lang="ru">Привязки</Item></Title>
  <Pages>
    <Page name="Основная">
      <Panel name="Панель1">
        <Position left="8" top="8" right="800" bottom="600" width="792" height="592">
          <Bindings>
            <Binding coordinate="right" mode="0">
              <From relation="targetEdgeOffset" target="parent" side="right" offset="0"/>
              <To relation="targetEdgeOffset" target="none" side="none" offset="0"/>
            </Binding>
            <Binding coordinate="bottom" mode="0">
              <From relation="targetEdgeOffset" target="parent" side="bottom" offset="0"/>
              <To relation="targetEdgeOffset" target="none" side="none" offset="0"/>
            </Binding>
          </Bindings>
        </Position>
        <Pages>
          <Page name="Страница1"/>
        </Pages>
      </Panel>
    </Page>
  </Pages>
</Form>
"""
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "Form.xml"
            source.write_text(xml_text, encoding="utf-8")
            built = root / "Form.bin"
            build_form_bin(source, built)
            dumped = root / "dumped.xml"
            dump_form_bin(built, dumped)

            dragged_root = ET.parse(dumped).getroot()
            panel = dragged_root.find(".//Panel")
            self.assertIsNotNone(panel)
            bindings = panel.findall("./Position/Bindings/Binding")
            self.assertTrue(bindings)
            right_binding = next(binding for binding in bindings if binding.get("coordinate") == "right")
            self.assertEqual(right_binding.find("From").get("target"), "parent")
            self.assertEqual(right_binding.find("From").get("side"), "right")
            bottom_binding = next(binding for binding in bindings if binding.get("coordinate") == "bottom")
            self.assertEqual(bottom_binding.find("From").get("target"), "parent")

    def test_preservation_regressions_detect_lost_bindings_and_default_button(self) -> None:
        from onec_ordinary_forms.preservation import find_preservation_regressions

        base_xml = """<?xml version="1.0" encoding="UTF-8"?>
<Form version="0.1">
  <Title><Item lang="ru">База</Item></Title>
  <Pages>
    <Page name="Основная">
      <Panel name="Панель1">
        <Position left="8" top="8" right="800" bottom="600" width="792" height="592">
          <Bindings>
            <Binding coordinate="right" mode="0" modeName="edgeToEdge">
              <From relation="targetEdgeOffset" target="parent" side="right" offset="0"/>
              <To relation="targetEdgeOffset" target="none" side="none" offset="0"/>
            </Binding>
          </Bindings>
        </Position>
        <Pages><Page name="Страница1"/></Pages>
      </Panel>
      <Button name="Выполнить">
        <Title><Item lang="ru">Выполнить</Item></Title>
        <DefaultButton>true</DefaultButton>
        <Events><Event name="Нажатие">ВыполнитьНажатие</Event></Events>
        <Position left="8" top="2" width="110" height="24"/>
      </Button>
    </Page>
  </Pages>
</Form>
"""
        rebuilt_xml = """<?xml version="1.0" encoding="UTF-8"?>
<Form version="0.1">
  <Title><Item lang="ru">База</Item></Title>
  <Pages>
    <Page name="Основная">
      <Panel name="Панель1">
        <Position left="8" top="8" right="800" bottom="600" width="792" height="592"/>
        <Pages><Page name="Страница1"/></Pages>
      </Panel>
      <Button name="Выполнить">
        <Title><Item lang="ru">Выполнить</Item></Title>
        <Events><Event name="Нажатие">ВыполнитьНажатие</Event></Events>
        <Position left="8" top="2" width="110" height="24"/>
      </Button>
    </Page>
  </Pages>
</Form>
"""
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            base_source = root / "base.xml"
            rebuilt_source = root / "rebuilt.xml"
            base_source.write_text(base_xml, encoding="utf-8")
            rebuilt_source.write_text(rebuilt_xml, encoding="utf-8")
            base_bin = root / "base.bin"
            rebuilt_bin = root / "rebuilt.bin"
            build_form_bin(base_source, base_bin)
            build_form_bin(rebuilt_source, rebuilt_bin)

            problems = find_preservation_regressions(base_bin, rebuilt_bin)
            self.assertTrue(any("привязки" in problem.lower() for problem in problems), problems)
            self.assertTrue(any("Кнопка по умолчанию" in problem for problem in problems), problems)
            self.assertEqual(find_preservation_regressions(base_bin, base_bin), [])

            original = base_bin.read_bytes()
            previous = root / "previous.bin"
            previous.write_bytes(b"previous")
            for target in (base_bin, previous, root / "missing.bin"):
                with self.subTest(target=target.name):
                    args = SimpleNamespace(xml=rebuilt_source, base=base_bin, out_bin=target,
                                           asset_root=None, allow_layout_loss=False)
                    with self.assertRaises(SystemExit) as failure:
                        build_bin(args)
                    self.assertEqual(failure.exception.code, 1)
                    self.assertEqual(base_bin.read_bytes(), original)
                    self.assertEqual(previous.read_bytes(), b"previous")
                    self.assertFalse((root / "missing.bin").exists())
                    self.assertFalse(list(root.glob(".oof-*")))


    def test_build_bin_with_base_patches_nested_panel_control(self) -> None:
        xml_text = """<?xml version="1.0" encoding="UTF-8"?>
<Form version="0.1">
  <Title><Item lang="ru">Вложенная правка</Item></Title>
  <Pages>
    <Page name="Основная">
      <Panel name="Панель1">
        <Position left="6" top="6" width="400" height="200"/>
        <Pages>
          <Page name="Страница1">
            <LabelDecoration name="Метка1"><Title><Item lang="ru">Первая</Item></Title><Position left="8" top="8" width="120" height="19"/></LabelDecoration>
          </Page>
          <Page name="Страница2">
            <LabelDecoration name="Метка2"><Title><Item lang="ru">Вторая</Item></Title><Position left="8" top="8" width="120" height="19"/></LabelDecoration>
          </Page>
        </Pages>
      </Panel>
    </Page>
  </Pages>
</Form>
"""
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "Form.xml"
            source.write_text(xml_text, encoding="utf-8")
            base_bin = root / "base.bin"
            build_form_bin(source, base_bin)
            dumped = root / "dumped.xml"
            dump_form_bin(base_bin, dumped)

            tree = ET.parse(dumped)
            nested_title = tree.getroot().find(".//LabelDecoration[@name='Метка2']/Title/Item")
            self.assertIsNotNone(nested_title)
            nested_title.text = "Вторая изменена"
            edited = root / "edited.xml"
            tree.write(edited, encoding="utf-8", xml_declaration=True)

            patched_bin = root / "patched.bin"
            build_form_bin(edited, patched_bin, base_bin=base_bin)
            result = root / "result.xml"
            dump_form_bin(patched_bin, result)

            result_root = ET.parse(result).getroot()
            self.assertEqual(
                result_root.findtext(".//LabelDecoration[@name='Метка2']/Title/Item"),
                "Вторая изменена",
            )
            self.assertEqual(
                [page.get("name") for page in result_root.findall(".//Panel/Pages/Page")][:2],
                ["Страница1", "Страница2"],
            )
            self.assertIsNotNone(result_root.find(".//LabelDecoration[@name='Метка1']"))

    def test_form_profile_is_dumped_for_compact_root_record(self) -> None:
        parent = ET.Element("Form")
        form_record = [
            "16",
            [["1", "1", ['"ru"', '"НДС Покупки"']], "2", "4294967295"],
            ["panel"],
            "780",
            "308",
            "1",
            "1",
            "1",
            "4",
            "4",
            "6",
        ]
        form_root = ["27", form_record, ["0"], ["00000000-0000-0000-0000-000000000000", "0"]]

        add_form_properties(parent, form_root)

        record = parent.find("./SerializationProfile/RootRecord")
        self.assertIsNotNone(record)
        self.assertEqual(record.get("recordKind"), "16")
        self.assertEqual(record.get("titleMarker"), "2")
        self.assertEqual(record.get("titleScope"), "4294967295")
        self.assertEqual(record.get("slot10"), "6")
        self.assertEqual(parent.findtext("Width"), "780")
        self.assertEqual(parent.findtext("Height"), "308")

    def test_command_bar_autofill_flag_is_written_to_slot_3_keeping_slot_6_one(self) -> None:
        with_buttons = ET.fromstring(
            '<CommandBar name="ПанельВерхняя"><Autofill>false</Autofill><Buttons><Groups><Group>'
            '<Button name="Кнопка"><Action handler="КнопкаНажатие"/></Button>'
            "</Group></Groups></Buttons></CommandBar>"
        )
        explicit_record = command_bar_control_info(with_buttons)[1]
        self.assertEqual(explicit_record[3], "0")
        self.assertEqual(explicit_record[6], "1")

        without_buttons = ET.fromstring('<CommandBar name="ПанельВерхняя"><Autofill>false</Autofill></CommandBar>')
        self.assertEqual(command_bar_control_info(without_buttons)[1][3], "0")
        self.assertEqual(command_bar_control_info(without_buttons)[1][6], "1")

        with_autofill_true = ET.fromstring(
            '<CommandBar name="КоманднаяПанельБП" actionSource="БП"><Autofill>true</Autofill><Buttons><Groups><Group>'
            '<Button name="ЗаполнитьТЧНажатие" showText="1"><Action handler="ЗаполнитьТЧНажатие"/></Button>'
            "</Group></Groups></Buttons></CommandBar>"
        )
        autofill_record = command_bar_control_info(with_autofill_true)[1]
        self.assertEqual(autofill_record[3], "1")
        self.assertEqual(autofill_record[5], "1")
        self.assertEqual(autofill_record[6], "1")
        self.assertEqual(autofill_record[7][2], "12")
        self.assertEqual(autofill_record[7][-1][1], "b78f2e80-ec68-11d4-9dcf-0050bae2bc79")
        self.assertEqual(autofill_record[7][-1][-1], ["0", "0", ["0"]])

    def test_value_table_alias_expands_to_platform_type_pattern(self) -> None:
        element = ET.fromstring(
            '<Attribute name="СоставКолонок"><Type><Pattern><PatternItem code="ValueTable"/></Pattern></Type></Attribute>'
        )
        expected = [quote_atom("#"), VALUE_TABLE_TYPE_UUID]
        self.assertEqual(type_pattern_from_xml(element), expected)
        record = attribute_record_from_xml(element, record_flag="1")
        self.assertEqual(record[-1], [quote_atom("Pattern"), expected])

    def test_value_table_attribute_keeps_table_columns(self) -> None:
        xml_text = """<?xml version="1.0" encoding="UTF-8"?>
<Form version="0.1">
  <Title><Item lang="ru">Таблица значений</Item></Title>
  <Attributes>
    <Attribute name="СоставКолонок">
      <Type><Pattern><PatternItem code="ValueTable"/></Pattern></Type>
    </Attribute>
  </Attributes>
  <Pages>
    <Page name="Основная">
      <Table name="НастройкаКолонок">
        <DataPath>СоставКолонок</DataPath>
        <Position left="6" top="6" width="300" height="100"/>
        <Columns>
          <Column name="Включена" order="0"><DataPath>Включена</DataPath><EditorControl>CheckBox</EditorControl><Type><Pattern><PatternItem code="B"/></Pattern></Type></Column>
          <Column name="Заголовок" order="1"><DataPath>Заголовок</DataPath><Type><Pattern><PatternItem code="S"/></Pattern></Type></Column>
        </Columns>
      </Table>
    </Page>
  </Pages>
</Form>
"""
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            source = root / "Form.xml"
            source.write_text(xml_text, encoding="utf-8")
            out_bin = root / "Form.bin"
            dumped = root / "out.xml"
            build_form_bin(source, out_bin)
            dump_form_bin(out_bin, dumped)

            xml_root = ET.parse(dumped).getroot()
            attribute_pattern = xml_root.findall("./Attributes/Attribute/Type/Pattern/PatternItem")
            self.assertEqual([(i.get("code"), i.get("uuid")) for i in attribute_pattern], [("#", VALUE_TABLE_TYPE_UUID)])
            table_pattern = xml_root.findall(".//Table/ValueType/Pattern/PatternItem")
            self.assertEqual([(i.get("code"), i.get("uuid")) for i in table_pattern], [("#", VALUE_TABLE_TYPE_UUID)])
            self.assertEqual(len(xml_root.findall(".//Table/Columns/Column")), 2)

    def test_hash_pattern_without_uuid_is_rejected(self) -> None:
        element = ET.fromstring(
            '<Attribute name="Сломанный"><Type><Pattern><PatternItem code="#"/></Pattern></Type></Attribute>'
        )
        with self.assertRaisesRegex(ValueError, "requires uuid"):
            type_pattern_from_xml(element)

    def test_form_bin_container_reads_empty_document_offset(self) -> None:
        header = pack("<4i", 0x7FFFFFFF, 0x200, 1, 0)
        descriptor = pack("<QQi", 0, 0, 0) + "module".encode("utf-16le") + b"\x00\x00"
        descriptor_offset = CONTAINER_HEADER_SIZE + 31 + 12
        toc = pack("<3i", descriptor_offset, 0x7FFFFFFF, 0x7FFFFFFF)

        def block(payload: bytes) -> bytes:
            return b"\r\n" + f"{len(payload):08x} {len(payload):08x} {0x7FFFFFFF:08x} \r\n".encode("ascii") + payload

        container = parse_form_bin_container(header + block(toc) + block(descriptor))
        self.assertEqual([(f.name, f.payload) for f in container.files], [("module", b"")])

    def test_four_slot_geometry_roundtrips_without_truncating_tail(self) -> None:
        raw_geom = [
            "8", "8", "8", "237", "292", "1",
            ["0", ["2", "-1", "6", "0"], ["2", "-1", "6", "0"]],
            ["0", ["2", "0", "1", "-8"], ["2", "-1", "6", "0"]],
            ["0", ["2", "-1", "6", "0"], ["2", "-1", "6", "0"]],
            ["0", ["2", "0", "3", "-93"], ["2", "-1", "6", "0"]],
            ["0", ["2", "-1", "6", "0"], ["2", "-1", "6", "0"]],
            ["0", ["2", "-1", "6", "0"], ["2", "-1", "6", "0"]],
            "0", "0", "0", "3", ["0", "3", "2"], ["0", "5", "2"], ["0", "8", "2"],
            "0", "0", "0", "2", "1", "0", "0",
        ]
        parent = ET.Element("Table")
        item_data = {"id": "6", "raw": ["ea83fe3a-ac3c-4cce-8045-3dddf35b28b1", "6", [], raw_geom]}
        element_index = {
            "3": {"name": "Выбрать", "type": "Button"},
            "5": {"name": "Очистить", "type": "Button"},
            "8": {"name": "Отмена", "type": "Button"},
        }
        add_geometry(parent, item_data, element_index)
        position = parent.find("Position")
        self.assertIsNotNone(position)
        self.assertEqual(position.get("dimensionProfile"), "fourSlot")
        self.assertEqual(position.get("dimensionSegments"), "0 0 0 3")
        rebuilt = geometry_stream_from_xml(
            "Table", position, page_index=None, page_order=None, object_id="6", control_name="Таб"
        )
        self.assertEqual(rebuilt[12:], raw_geom[12:])

        from copy import deepcopy
        from onec_ordinary_forms.cli import patch_position
        from onec_ordinary_forms.preservation import _bindings_signature

        parent.set("name", "Table1")
        for selector, attr, value, slot, field in (
            ("Binding[@coordinate='right']/From", "offset", "-99", 9, 3),
            ("Binding[@coordinate='left']/To", "offset", "14", 8, 3),
            ("DimensionBinding", "targetId", "7", 16, 1),
        ):
            with self.subTest(selector=selector):
                edited = deepcopy(parent)
                edited.find("Position/Bindings/" + selector).set(attr, value)
                self.assertNotEqual(_bindings_signature(parent), _bindings_signature(edited))
                record = deepcopy(item_data["raw"])
                expected = deepcopy(raw_geom)
                if slot == 16:
                    expected[slot][field] = value
                else:
                    expected[slot][1 if slot == 9 else 2][field] = value
                self.assertTrue(patch_position(record, edited, parent))
                self.assertEqual(record[3], expected)

    def test_extended_and_unknown_anchor_roundtrip(self):
        from onec_ordinary_forms.cli import add_anchor
        from onec_ordinary_forms.ordinary_stream import anchor_to_raw

        for anchor in (["33", "17", "88", "5"], ["2", "0", "1", "3", ['"123"', '""', '"a""b"']]):
            node = ET.Element("Binding")
            add_anchor(node, "From", anchor, "1", {})
            self.assertEqual(anchor_to_raw(node.find("From")), anchor)


    def test_value_list_direct_column_and_standard_button_action_roundtrip(self) -> None:
        xml_text = """<?xml version="1.0" encoding="UTF-8"?>
<Form version="0.1">
  <Title><Item lang="ru">Выбор списка</Item></Title>
  <Pages>
    <Page name="Основная">
      <Table name="ТабличноеПолеВыбора" id="6">
        <Position left="8" top="8" width="200" height="200"/>
        <Columns>
          <Column name="Значение" order="0" columnGuid="fbacf851-e6ff-4107-9e08-4302dda1d14d">
            <Title><Item lang="ru">Значение</Item></Title>
            <Width>100</Width>
            <Type><Pattern/></Type>
          </Column>
        </Columns>
      </Table>
      <Button name="Отмена" id="8">
        <Title><Item lang="ru">Отмена</Item></Title>
        <Position left="220" top="8" width="80" height="24"/>
        <Action id="0" uuid="fbe38877-b914-4fd5-8540-07dde06ba2e1" kind="6" name="StandardAction" payload='["6", "4294967295", "00000000-0000-0000-0000-000000000000", "142", ["1", "99", "b78f2e80-ec68-11d4-9dcf-0050bae2bc79", "4", "0"], "0", "1"]'/>
      </Button>
    </Page>
  </Pages>
</Form>
"""
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            src = root / "Form.xml"
            src.write_text(xml_text, encoding="utf-8")
            out_bin = root / "Form.bin"
            dumped = root / "out.xml"
            build_form_bin(src, out_bin)
            dump_form_bin(out_bin, dumped)
            dumped_root = ET.parse(dumped).getroot()
            col = dumped_root.find(".//Table/Columns/Column[@name='Значение']")
            self.assertIsNotNone(col)
            self.assertEqual(col.get("columnGuid"), "fbacf851-e6ff-4107-9e08-4302dda1d14d")
            act = dumped_root.find(".//Button[@name='Отмена']/Action")
            self.assertIsNotNone(act)
            self.assertEqual(act.get("kind"), "6")

    def test_build_bin_with_base_deletes_nested_and_adds_on_panel_page2(self) -> None:
        xml_text = """<?xml version="1.0" encoding="UTF-8"?>
<Form version="0.1">
  <Title><Item lang="ru">Панель</Item></Title>
  <Pages>
    <Page name="Основная">
      <Panel name="Панель1">
        <Position left="6" top="6" width="400" height="200"/>
        <Pages>
          <Page name="Стр1">
            <LabelDecoration name="Метка1"><Title><Item lang="ru">Первая</Item></Title><Position left="8" top="8" width="120" height="19"/></LabelDecoration>
          </Page>
          <Page name="Стр2">
            <Title><Item lang="ru">Вторая</Item></Title>
            <LabelDecoration name="Метка2"><Title><Item lang="ru">Удаляемая</Item></Title><Position left="8" top="8" width="120" height="19"/></LabelDecoration>
          </Page>
        </Pages>
      </Panel>
    </Page>
  </Pages>
</Form>
"""
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            src = root / "Form.xml"
            src.write_text(xml_text, encoding="utf-8")
            base_bin = root / "base.bin"
            build_form_bin(src, base_bin)
            dumped = root / "dumped.xml"
            dump_form_bin(base_bin, dumped)

            tree = ET.parse(dumped)
            pages = tree.getroot().findall(".//Panel[@name='Панель1']/Pages/Page")
            title_item = pages[1].find("Title/Item")
            self.assertIsNotNone(title_item)
            title_item.text = "Вторая обновлена"
            pages[1].remove(pages[1].find("LabelDecoration[@name='Метка2']"))
            added = ET.SubElement(pages[1], "LabelDecoration", {"name": "МеткаДобавленная"})
            ET.SubElement(ET.SubElement(added, "Title"), "Item", {"lang": "ru"}).text = "Новая"
            ET.SubElement(added, "Position", {"left": "12", "top": "12", "width": "120", "height": "19"})

            edited = root / "edited.xml"
            tree.write(edited, encoding="utf-8", xml_declaration=True)
            patched_bin = root / "patched.bin"
            build_form_bin(edited, patched_bin, base_bin=base_bin)
            result = root / "result.xml"
            dump_form_bin(patched_bin, result)

            res_pages = ET.parse(result).getroot().findall(".//Panel[@name='Панель1']/Pages/Page")
            self.assertEqual(res_pages[1].findtext("Title/Item"), "Вторая обновлена")
            self.assertIsNone(ET.parse(result).getroot().find(".//LabelDecoration[@name='Метка2']"))
            self.assertIsNotNone(res_pages[1].find("LabelDecoration[@name='МеткаДобавленная']"))

    def test_ordinary_model_ignores_14_column_table_list_when_reading_metadata_name(self) -> None:
        table_node = [
            "ea83fe3a-ac3c-4cce-8045-3dddf35b28b1",
            "5",
            ["5", ['"Pattern"'], [[], ["15", "117644289", *(["0"] * 21), ["14", ["48a6ebc3-fcc8-4f8f-b399-459fb32aa46b"]]]]],
            ["8", "0", "0", "100", "100"],
            ["14", '"Список"', "4294967295", "0", "0", "0"],
            ["0"],
        ]
        form_doc = ["27", ["16", [["1", "1", ['"ru"', '"Т"']], "2", "4294967295"], ["09ccdc77-ea1a-4a6d-ab1c-3435eada2433", ["1"], ["1", table_node]]]]
        model = parse_ordinary_form_model(form_doc)
        self.assertEqual(len(model.controls), 1)
        self.assertEqual(model.controls[0].name, "Список")

    def test_panel_pages_from_raw_accepts_record_kind_4(self) -> None:
        raw = [
            "09ccdc77-ea1a-4a6d-ab1c-3435eada2433",
            "1",
            ["1", ["info", "25", ["1", "1", ["4", ["1", "1", ['"ru"', '"Вкладка"']], ["7", "0"], "-1", "1", "1", '"Вкладка1"', "1"]]]],
        ]
        pages = panel_pages_from_raw(raw)
        self.assertEqual(len(pages), 1)
        self.assertEqual(pages[0]["name"], "Вкладка1")
        self.assertEqual(pages[0]["title"], "Вкладка")

    def test_table_view_flags_and_commandbar_standard_commands_roundtrip(self) -> None:
        xml_text = """<?xml version="1.0" encoding="UTF-8"?>
<Form version="0.1">
  <Title><Item lang="ru">Таблица и командная панель</Item></Title>
  <Attributes>
    <Attribute name="ТЗ" saveValue="true">
      <Type><Pattern><PatternItem code="ValueTable"/></Pattern></Type>
    </Attribute>
  </Attributes>
  <Pages>
    <Page name="Основная">
      <CommandBar name="КоманднаяПанель1" actionSource="Таблица1">
        <Position left="6" top="6" width="400" height="24"/>
        <Autofill>true</Autofill>
        <Buttons>
          <Groups>
            <Group>
              <Button name="ДобавитьСтр" standardCommand="Добавить"/>
              <Button name="УстановитьОтборСтр" standardCommand="Отбор"/>
              <Button name="ОтключитьОтборСтр" standardCommand="ОтключитьОтбор"/>
            </Group>
          </Groups>
        </Buttons>
      </CommandBar>
      <Table name="Таблица1">
        <DataPath>ТЗ</DataPath>
        <Position left="6" top="34" width="400" height="200"/>
        <HorizontalLines>false</HorizontalLines>
        <VerticalLines>true</VerticalLines>
        <Footer>true</Footer>
        <AlternateRowColors>true</AlternateRowColors>
        <HorizontalScrollBar>always</HorizontalScrollBar>
        <VerticalScrollBar>auto</VerticalScrollBar>
        <InputRowsMode>atBottom</InputRowsMode>
        <SelectionMode>multiple</SelectionMode>
        <AllowChangeRows>false</AllowChangeRows>
        <Columns>
          <Column name="Колонка1" order="0">
            <DataPath>Колонка1</DataPath>
            <Type><Pattern><PatternItem code="S"/></Pattern></Type>
          </Column>
        </Columns>
      </Table>
    </Page>
  </Pages>
</Form>
"""
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            src = root / "Form.xml"
            src.write_text(xml_text, encoding="utf-8")
            validate_form_xml(src)
            out_bin = root / "Form.bin"
            dumped = root / "out.xml"
            build_form_bin(src, out_bin)
            dump_form_bin(out_bin, dumped)

            dumped_root = ET.parse(dumped).getroot()
            bar = dumped_root.find(".//CommandBar[@name='КоманднаяПанель1']")
            self.assertIsNotNone(bar)
            self.assertEqual(bar.findtext("Autofill"), "true")
            add_btn = bar.find(".//Button[@name='ДобавитьСтр']")
            filter_btn = bar.find(".//Button[@name='УстановитьОтборСтр']")
            reset_btn = bar.find(".//Button[@name='ОтключитьОтборСтр']")
            self.assertIsNotNone(add_btn)
            self.assertEqual(add_btn.get("standardCommand"), "Добавить")
            self.assertEqual(filter_btn.get("standardCommand"), "УстановитьОтбор")
            self.assertEqual(reset_btn.get("standardCommand"), "ОтключитьОтбор")

            table = dumped_root.find(".//Table[@name='Таблица1']")
            self.assertIsNotNone(table)
            self.assertEqual(table.findtext("HorizontalLines"), "false")
            self.assertEqual(table.findtext("VerticalLines") or "true", "true")
            self.assertEqual(table.findtext("Footer"), "true")
            self.assertEqual(table.findtext("AlternateRowColors"), "true")
            self.assertEqual(table.findtext("HorizontalScrollBar"), "always")
            self.assertEqual(table.findtext("VerticalScrollBar") or "auto", "auto")
            self.assertEqual(table.findtext("InputRowsMode"), "atBottom")
            self.assertEqual(table.findtext("SelectionMode"), "multiple")
            self.assertEqual(table.findtext("AllowChangeRows"), "false")

    def test_point1_controls_properties_shortcuts_and_events_roundtrip(self) -> None:
        xml_text = """<?xml version="1.0" encoding="UTF-8"?>
<Form version="0.1">
  <Title><Item lang="ru">Расширенные свойства</Item></Title>
  <Attributes>
    <Attribute name="Поле1"><Type><Pattern><PatternItem code="S"/></Pattern></Type></Attribute>
    <Attribute name="Список1"><Type><Pattern><PatternItem code="ValueList"/></Pattern></Type></Attribute>
    <Attribute name="Дата1"><Type><Pattern><PatternItem code="D"/></Pattern></Type></Attribute>
    <Attribute name="Ползунок1"><Type><Pattern><PatternItem code="N" length="5" scale="0"/></Pattern></Type></Attribute>
    <Attribute name="Гант1"><Type><Pattern><PatternItem code="S"/></Pattern></Type></Attribute>
    <Attribute name="АктивИкс1"><Type><Pattern><PatternItem code="S"/></Pattern></Type></Attribute>
  </Attributes>
  <Pages>
    <Page name="Основная">
      <InputField name="ПолеВвода1">
        <DataPath>Поле1</DataPath>
        <Position left="6" top="6" width="200" height="19"/>
        <ReadOnly>true</ReadOnly>
        <Shortcut>Ctrl+F7</Shortcut>
        <AutoMarkIncomplete>true</AutoMarkIncomplete>
        <AutoSelectIncomplete>true</AutoSelectIncomplete>
        <IncompleteChoiceMode>1</IncompleteChoiceMode>
      </InputField>
      <Button name="Кнопка1">
        <Title><Item lang="ru">Кнопка</Item></Title>
        <Position left="216" top="6" width="100" height="24"/>
        <Shortcut>Alt+A</Shortcut>
        <PicturePosition>right</PicturePosition>
        <MultiLine>true</MultiLine>
        <Action handler="Кнопка1Нажатие"/>
      </Button>
      <GroupBox name="Рамка1">
        <Title><Item lang="ru">Скрытый заголовок</Item></Title>
        <Position left="6" top="36" width="200" height="60"/>
        <ShowTitle>false</ShowTitle>
        <Border>false</Border>
      </GroupBox>
      <Panel name="Панель1">
        <Position left="6" top="102" width="200" height="80"/>
        <PagesRepresentation>Bottom</PagesRepresentation>
        <Pages>
          <Page name="Стр1"><Title><Item lang="ru">Стр1</Item></Title></Page>
        </Pages>
      </Panel>
      <ListBox name="СписокВыбора1">
        <DataPath>Список1</DataPath>
        <Position left="216" top="36" width="120" height="80"/>
        <Events><Event name="Выбор">СписокВыбора1Выбор</Event></Events>
      </ListBox>
      <CalendarField name="Календарь1">
        <DataPath>Дата1</DataPath>
        <Position left="344" top="6" width="140" height="120"/>
        <Events><Event name="ПриИзменении">Календарь1ПриИзменении</Event></Events>
      </CalendarField>
      <TrackBar name="Регулятор1">
        <DataPath>Ползунок1</DataPath>
        <Position left="344" top="134" width="140" height="24"/>
        <Events><Event name="ПриИзменении">Регулятор1ПриИзменении</Event></Events>
      </TrackBar>
      <GanttChart name="ДиаграммаГанта1">
        <DataPath>Гант1</DataPath>
        <Position left="6" top="190" width="220" height="120"/>
        <Events><Event name="Выбор">ДиаграммаГанта1Выбор</Event></Events>
      </GanttChart>
      <ActiveXControl name="ПолеHTML_AX">
        <DataPath>АктивИкс1</DataPath>
        <Position left="234" top="190" width="220" height="120"/>
        <Clsid>8856f961-340a-11d0-a96b-00c04fd705a2</Clsid>
        <Events><Event name="DocumentComplete">ПолеAXDocumentComplete</Event></Events>
      </ActiveXControl>
    </Page>
  </Pages>
</Form>
"""
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            src = root / "Form.xml"
            src.write_text(xml_text, encoding="utf-8")
            validate_form_xml(src)
            out_bin = root / "Form.bin"
            dumped = root / "out.xml"
            build_form_bin(src, out_bin)
            dump_form_bin(out_bin, dumped)

            dumped_root = ET.parse(dumped).getroot()
            inp = dumped_root.find(".//InputField[@name='ПолеВвода1']")
            self.assertEqual(inp.findtext("ReadOnly"), "true")
            self.assertEqual(inp.findtext("Shortcut"), "Ctrl+F7")
            self.assertEqual(inp.findtext("AutoMarkIncomplete"), "true")
            self.assertEqual(inp.findtext("AutoSelectIncomplete"), "true")
            self.assertEqual(inp.findtext("IncompleteChoiceMode"), "1")

            btn = dumped_root.find(".//Button[@name='Кнопка1']")
            self.assertEqual(btn.findtext("Shortcut"), "Alt+A")
            self.assertEqual(btn.findtext("PicturePosition"), "right")
            self.assertEqual(btn.findtext("MultiLine"), "true")

            gb = dumped_root.find(".//GroupBox[@name='Рамка1']")
            self.assertEqual(gb.findtext("ShowTitle"), "false")
            self.assertEqual(gb.findtext("Border"), "0")

            pnl = dumped_root.find(".//Panel[@name='Панель1']")
            self.assertEqual(pnl.findtext("PagesRepresentation"), "bottom")

            self.assertEqual(dumped_root.findtext(".//ListBox/Events/Event"), "СписокВыбора1Выбор")
            self.assertEqual(dumped_root.findtext(".//CalendarField/Events/Event"), "Календарь1ПриИзменении")
            self.assertEqual(dumped_root.findtext(".//TrackBar/Events/Event"), "Регулятор1ПриИзменении")
            self.assertEqual(dumped_root.findtext(".//GanttChart/Events/Event"), "ДиаграммаГанта1Выбор")
            self.assertEqual(dumped_root.findtext(".//ActiveXControl/Events/Event"), "ПолеAXDocumentComplete")

    def test_base_surgical_upgrades_pages_columns_leaf_and_save_value(self) -> None:
        xml_text = """<?xml version="1.0" encoding="UTF-8"?>
<Form version="0.1">
  <Title><Item lang="ru">Базовая форма</Item></Title>
  <Attributes>
    <Attribute name="Рекв1"><Type><Pattern><PatternItem code="S" length="20"/></Pattern></Type></Attribute>
    <Attribute name="ТЗ"><Type><Pattern><PatternItem code="ValueTable"/></Pattern></Type></Attribute>
  </Attributes>
  <Pages>
    <Page name="Основная">
      <InputField name="Поле1">
        <DataPath>Рекв1</DataPath>
        <Position left="6" top="6" width="180" height="19"/>
      </InputField>
      <Panel name="Панель1">
        <Position left="6" top="32" width="380" height="120"/>
        <Pages>
          <Page name="Стр1">
            <LabelDecoration name="Метка1"><Title><Item lang="ru">Один</Item></Title><Position left="8" top="8" width="100" height="19"/></LabelDecoration>
          </Page>
          <Page name="Стр2">
            <LabelDecoration name="Метка2"><Title><Item lang="ru">Два</Item></Title><Position left="8" top="8" width="100" height="19"/></LabelDecoration>
          </Page>
        </Pages>
      </Panel>
      <Table name="ТЗПоле">
        <DataPath>ТЗ</DataPath>
        <Position left="6" top="160" width="380" height="120"/>
        <Columns>
          <Column name="Кол1" order="0">
            <DataPath>Кол1</DataPath>
            <Type><Pattern><PatternItem code="S"/></Pattern></Type>
          </Column>
        </Columns>
      </Table>
    </Page>
  </Pages>
</Form>
"""
        with TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            src = root / "Form.xml"
            src.write_text(xml_text, encoding="utf-8")
            base_bin = root / "base.bin"
            build_form_bin(src, base_bin)
            dumped = root / "dumped.xml"
            dump_form_bin(base_bin, dumped)

            tree = ET.parse(dumped)
            xml_root = tree.getroot()
            # 1. Attribute saveValue="true"
            attr = xml_root.find("./Attributes/Attribute[@name='Рекв1']")
            attr.set("saveValue", "true")
            # 2. Root Form <Page> add
            pages_parent = xml_root.find("./Pages")
            p_added_root = ET.SubElement(pages_parent, "Page", {"name": "Дополнительная"})
            ET.SubElement(ET.SubElement(p_added_root, "Title"), "Item", {"lang": "ru"}).text = "Доп"
            # 3. Leaf InputField patch
            inp = xml_root.find(".//InputField[@name='Поле1']")
            ET.SubElement(inp, "ReadOnly").text = "true"
            ET.SubElement(inp, "Shortcut").text = "F4"
            # 4. Panel PagesRepresentation + remove Стр2 + move Метка2 to new Стр3
            pnl = xml_root.find(".//Panel[@name='Панель1']")
            ET.SubElement(pnl, "PagesRepresentation").text = "Left"
            pnl_pages = pnl.find("Pages")
            p2 = pnl_pages.find("Page[@name='Стр2']")
            lbl2 = p2.find("LabelDecoration[@name='Метка2']")
            pnl_pages.remove(p2)
            p3 = ET.SubElement(pnl_pages, "Page", {"name": "Стр3"})
            ET.SubElement(ET.SubElement(p3, "Title"), "Item", {"lang": "ru"}).text = "Три"
            p3.append(lbl2)
            # 5. Table HorizontalLines=false + Column Type/DataPath/EditorControl change
            tbl = xml_root.find(".//Table[@name='ТЗПоле']")
            hl = tbl.find("HorizontalLines")
            if hl is None:
                hl = ET.SubElement(tbl, "HorizontalLines")
            hl.text = "false"
            col = tbl.find(".//Column[@name='Кол1']")
            col.find("DataPath").text = "КолЧисло"
            editor_el = ET.Element("EditorControl")
            editor_el.text = "CheckBox"
            type_idx = list(col).index(col.find("Type"))
            col.insert(type_idx, editor_el)
            pat = col.find("Type/Pattern")
            pat.clear()
            ET.SubElement(pat, "PatternItem", {"code": "B"})

            edited = root / "edited.xml"
            tree.write(edited, encoding="utf-8", xml_declaration=True)
            patched_bin = root / "patched.bin"
            build_form_bin(edited, patched_bin, base_bin=base_bin)
            result = root / "result.xml"
            dump_form_bin(patched_bin, result)

            res = ET.parse(result).getroot()
            self.assertEqual(res.find("./Attributes/Attribute[@name='Рекв1']").get("saveValue"), "true")
            root_page_states = [st.get("name") for st in res.findall("./SerializationProfile/RootPanel/PageState")]
            self.assertIn("Дополнительная", root_page_states)
            self.assertEqual(res.find(".//InputField[@name='Поле1']/ReadOnly").text, "true")
            self.assertEqual(res.find(".//InputField[@name='Поле1']/Shortcut").text, "F4")
            self.assertEqual(res.find(".//Panel[@name='Панель1']/PagesRepresentation").text, "left")
            self.assertIsNone(res.find(".//Panel[@name='Панель1']/Pages/Page[@name='Стр2']"))
            self.assertIsNotNone(res.find(".//Panel[@name='Панель1']/Pages/Page[@name='Стр3']/LabelDecoration[@name='Метка2']"))
            self.assertEqual(res.find(".//Table[@name='ТЗПоле']/HorizontalLines").text, "false")
            res_col = res.find(".//Table[@name='ТЗПоле']//Column[@name='Кол1']")
            self.assertEqual(res_col.findtext("DataPath"), "КолЧисло")
            from onec_ordinary_forms.ordinary_stream import TABLE_COLUMN_CHECKBOX_VALUE_RAW
            self.assertEqual(res_col.findtext("ValueDescriptor"), TABLE_COLUMN_CHECKBOX_VALUE_RAW)
            self.assertEqual(res_col.findtext("EditorControl"), "CheckBox")
            self.assertEqual(res_col.find("Type/Pattern/PatternItem").get("code"), "B")


if __name__ == "__main__":
    unittest.main()
