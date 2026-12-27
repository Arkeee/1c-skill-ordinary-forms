"""Regression cases for editing tables without replacing unrelated records."""

from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
import xml.etree.ElementTree as ET

from onec_ordinary_forms import build_form_bin, dump_form_bin
from onec_ordinary_forms.cli import build_bin, patch_control_record, patch_position


class TableEditingTest(unittest.TestCase):
    def test_column_settings_match_new_form_and_reset(self):
        template = """<Form version="0.1"><Pages><Page name="Main">
          <Table name="Lines">
            <Position left="8" top="10" width="300" height="100"/>
            <Columns>
              <Column name="Amount" order="0">
                <DataPath>Amount</DataPath>
                <Type><Pattern><PatternItem code="N"/></Pattern></Type>
              </Column>
              <Column name="Other" order="1"><Width>42</Width></Column>
            </Columns>
          </Table>
        </Page></Pages></Form>"""
        settings = """
          <Width>85</Width><Style>12590593</Style>
          <TextColor value="143" recordKind="4" recordSubKind="2" tailKind="2">143</TextColor>
          <Visible>false</Visible><ReadOnly>true</ReadOnly><ColumnKind>1</ColumnKind>
          <CheckMode>2</CheckMode><OutputMode>1</OutputMode><DataPathMode>0</DataPathMode>
          <PresentationIndex>2</PresentationIndex><UsePicture>true</UsePicture>
          <Format><Item lang="ru">N=2</Item></Format><Font kind="AutoFont" height="14"/>
        """
        custom = template.replace("<Type>", settings + "<Type>").replace('order="0"', 'order="2"')
        with TemporaryDirectory() as work:
            folder = Path(work)

            def build(name, xml, base=None):
                source = folder / (name + ".xml")
                result = folder / (name + ".bin")
                source.write_text(xml, encoding="utf-8")
                build_form_bin(source, result, base_bin=base)
                dump_form_bin(result, source)
                return result, ET.parse(source)

            base, original = build("base", template)
            _, expected = build("custom", custom)
            edited, actual = build("edit", custom, base)
            for tag in ("Style", "TextColor", "Format", "Font", "ColumnKind", "ReadOnly"):
                self.assertIsNotNone(actual.find(".//Column/" + tag), tag)
            self.assertEqual(actual.find(".//Column").get("order"), "2")
            self.assertEqual(actual.findtext(".//Column/DataPathMode"), "0")
            self.assertEqual(ET.tostring(actual.find(".//Columns")), ET.tostring(expected.find(".//Columns")))
            _, reset = build("reset", template, edited)
            self.assertEqual(ET.tostring(reset.find(".//Columns")), ET.tostring(original.find(".//Columns")))

    def test_editor_flag_edit_preserves_actions_and_extra_frames(self):
        from copy import deepcopy
        from onec_ordinary_forms.ordinary_stream import (
            compress_table_column_value_payload, decode_column_input,
        )

        xml = """<Form version="0.1"><Pages><Page name="Main">
          <Table name="Lines"><Position left="4" top="4" width="300" height="100"/>
            <Columns><Column name="Item">
              <Type><Pattern><PatternItem code="S"/></Pattern></Type>
              <ChoiceButton>true</ChoiceButton><ChoiceListButton>true</ChoiceListButton>
              <ClearButton>false</ClearButton>
              <Events><Event id="12" name="Change">OnChange</Event></Events>
            </Column></Columns>
          </Table>
        </Page></Pages></Form>"""
        with TemporaryDirectory() as work:
            folder = Path(work)
            source = folder / "Form.xml"
            source.write_text(xml, encoding="utf-8")

            def rebuild(name, base=None):
                out = folder / name
                build_form_bin(source, out, base_bin=base)
                dump_form_bin(out, source)
                return out, ET.parse(source)

            _, tree = rebuild("new.bin")
            node = tree.find(".//Column/ValueDescriptor")
            stream, _ = decode_column_input(node.text)
            self.assertEqual(stream[4][0], "1")
            trailer = b"extra frame"
            node.text = compress_table_column_value_payload(stream, trailer).removeprefix("#base64:")
            tree.write(source, encoding="utf-8")
            base, tree = rebuild("base.bin")
            col = tree.find(".//Column")
            self.assertEqual(col.findtext("ChoiceButton"), "true")
            self.assertEqual(col.findtext("ChoiceListButton"), "true")
            self.assertEqual(col.findtext("ClearButton"), "false")
            col.find("ChoiceButton").text = "false"
            tree.write(source, encoding="utf-8")
            _, edited_tree = rebuild("edited.bin", base)
            expected = deepcopy(stream)
            expected[2][0][7] = "0"
            self.assertEqual(decode_column_input(edited_tree.findtext(".//Column/ValueDescriptor")), (expected, trailer))
            self.assertEqual(edited_tree.findtext(".//Column/ChoiceButton"), "false")
            # Old exports have no decoded editor properties. Editing another
            # field in such an export must not reset editor buttons or events.
            for tag in ("ChoiceButton", "ChoiceListButton", "ClearButton", "Events"):
                child = col.find(tag)
                if child is not None:
                    col.remove(child)
            col.find("Width").text = "89"
            tree.write(source, encoding="utf-8")
            _, legacy = rebuild("legacy.bin", base)
            self.assertEqual(legacy.findtext(".//Column/Width"), "89")
            self.assertEqual(decode_column_input(legacy.findtext(".//Column/ValueDescriptor")), (stream, trailer))
            self.assertIsNone(decode_column_input("invalid!"))

    def test_unmapped_panel_child_survives_explicit_sibling_deletion(self):
        old = ET.fromstring('<Panel><Pages><Page name="P"><Button name="Remove"/></Page></Pages></Panel>')
        new = ET.fromstring('<Panel><Pages><Page name="P"/></Pages></Panel>')
        hidden = [["14", '"Hidden"']]
        removed = [["14", '"Remove"']]
        state = ["1", "1", ["3"]]
        record = ["0", "0", ["0", [state]], ["2", hidden, removed]]
        result = patch_control_record(record, new, old, None, {}, {}, {})
        self.assertEqual(result[3], ["1", hidden])

    def test_panel_patch_keeps_direct_and_paged_children(self):
        old = ET.fromstring('<Panel><Pages><Page name="P"><Button name="PageButton"/></Page></Pages>'
                            '<Button name="DirectButton"/></Panel>')
        new = ET.fromstring(ET.tostring(old))
        new.find("Pages/Page").remove(new.find("Pages/Page/Button"))
        direct = [["14", '"DirectButton"']]
        paged = [["14", '"PageButton"']]
        state = ["1", "1", ["3"]]
        record = ["0", "0", ["0", [state]], ["2", paged, direct]]
        result = patch_control_record(record, new, old, None, {}, {}, {})
        self.assertEqual(result[3], ["1", direct])

    def test_verified_build_handles_replaced_and_missing_picture(self):
        with TemporaryDirectory() as work:
            folder = Path(work)
            xml = folder / "Form.xml"
            xml.write_text("""<Form version="0.1"><Pages><Page name="Main">
              <PictureDecoration name="Logo"><Position left="6" top="5" width="50" height="25"/>
                <Picture file="logo.gif"/></PictureDecoration>
            </Page></Pages></Form>""", encoding="utf-8")
            assets = folder / "Form"
            assets.mkdir()
            (assets / "logo.gif").write_bytes(b"GIF89a-first")
            base = folder / "original.bin"
            args = SimpleNamespace(xml=xml, out_bin=base, base=None, asset_root=None,
                                   allow_layout_loss=False, verify=True)
            build_bin(args)
            dump_form_bin(base, xml)
            picture = assets / ET.parse(xml).find(".//Picture").get("file")
            picture.write_bytes(b"GIF89a-second")
            args.base = base
            args.out_bin = folder / "edited.bin"
            build_bin(args)
            before = args.out_bin.read_bytes()
            self.assertNotEqual(base.read_bytes(), before)
            picture.unlink()
            with self.assertRaises(SystemExit):
                build_bin(args)
            self.assertEqual(args.out_bin.read_bytes(), before)
            self.assertFalse(list(folder.glob(".oof-*")))

    def test_verify_rejects_unwritten_settings_without_producing_file(self):
        with TemporaryDirectory() as work:
            folder = Path(work)
            xml = folder / "Form.xml"
            xml.write_text("""<Form version="0.1"><Pages><Page name="Main">
              <RadioButton name="Mode"><Items/></RadioButton>
            </Page></Pages></Form>""", encoding="utf-8")
            args = SimpleNamespace(xml=xml, out_bin=folder / "test.bin", base=None, asset_root=None,
                                   allow_layout_loss=False, verify=True)
            with self.assertRaises(SystemExit):
                build_bin(args)
            self.assertFalse(args.out_bin.exists())

    def test_resize_table_preserves_geometry_tail(self):
        old = ET.fromstring('<Table><Position left="4" top="5" right="14" bottom="20" width="10" height="15"/></Table>')
        new = ET.fromstring(ET.tostring(old))
        new.find("Position").attrib.update(width="18", height="19")
        record = [["8", "4", "5", "14", "20", "1", ["opaque"]]]
        self.assertTrue(patch_position(record, new, old))
        self.assertEqual(record[0], ["8", "4", "5", "22", "24", "1", ["opaque"]])
