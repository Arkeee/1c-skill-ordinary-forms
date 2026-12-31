"""Scalar codecs for radio buttons and range controls."""

from decimal import Decimal
import re
import xml.etree.ElementTree as ET

from .value_codec import clean_atom, quote_atom


RANGE_SLOTS = {
    "ProgressBar": {"Orientation": 1, "MinimumValue": 2, "MaximumValue": 3,
                    "Step": 4, "BigStep": 5, "ShowPercent": 6, "DisplayStyle": 7},
    "TrackBar": {"MinimumValue": 2, "MaximumValue": 3, "Step": 4, "BigStep": 5,
                 "Orientation": 6, "MarkStep": 8},
}
NUMBER = re.compile(r"[+-]?[0-9]+(?:[.][0-9]+)?(?:[eE][+-]?[0-9]{1,3})?")


def radio_value(element, pattern):
    node = element.find("SelectedValue")
    if node is None:
        return [pattern[0], "0"]
    kind = node.get("type")
    text = node.text or ""
    if kind not in ("N", "B", "S") or clean_atom(pattern[0]) != kind:
        raise ValueError("SelectedValue must match the radio button's B, N or S type")
    if kind == "S":
        if any(ord(ch) < 32 and ch not in "\n\r\t" for ch in text):
            raise ValueError("Invalid control character in radio button value")
        text = quote_atom(text)
    elif (kind == "B" and text not in ("0", "1")) or (kind == "N" and not NUMBER.fullmatch(text)):
        raise ValueError("Invalid radio button value")
    return [quote_atom(kind), text]


def range_slots(tag, info):
    if not isinstance(info, list) or len(info) < 2 or not isinstance(info[1], list):
        return {}
    body = info[1]
    if tag == "ProgressBar" and info[0] == "0" and len(body) == 8:
        return RANGE_SLOTS[tag]
    if tag == "TrackBar" and info[0] == "1" and len(body) > 1 and (body[1], len(body)) in (("4", 9), ("5", 10)):
        return RANGE_SLOTS[tag]
    return {}


def read_special(element, raw):
    if not isinstance(raw, list) or len(raw) < 3 or not isinstance(raw[2], list):
        return
    info = raw[2]
    if element.tag == "RadioButton" and len(info) == 6 and info[0] == "4":
        pair = info[4]
        if isinstance(pair, list) and len(pair) == 2 and isinstance(pair[1], str):
            kind = clean_atom(pair[0])
            if ((kind == "B" and pair[1] in ("0", "1")) or (kind == "N" and NUMBER.fullmatch(pair[1]))
                    or (kind == "S" and pair[1].startswith('"') and pair[1].endswith('"'))):
                ET.SubElement(element, "SelectedValue", type=kind).text = clean_atom(pair[1])
    for field, index in range_slots(element.tag, info).items():
        value = info[1][index]
        if not isinstance(value, str) or not NUMBER.fullmatch(value):
            continue
        if field == "ShowPercent":
            if value not in ("0", "1"):
                continue
            value = "true" if value == "1" else "false"
        elif "e" in value.lower():
            value = format(Decimal(value), "f")
        ET.SubElement(element, field).text = value


def validate_range(element):
    for field in RANGE_SLOTS[element.tag]:
        value = element.findtext(field)
        if value is None:
            continue
        if field == "ShowPercent":
            if value not in ("false", "true", "1", "0"):
                raise ValueError("Invalid ShowPercent")
        elif not NUMBER.fullmatch(value):
            raise ValueError(f"Invalid {field}")
    if Decimal(element.findtext("MinimumValue", "0")) > Decimal(element.findtext("MaximumValue", "100")):
        raise ValueError("MinimumValue exceeds MaximumValue")


def patch_special(record, element, reference):
    info = record[2]
    if element.tag == "RadioButton":
        if len(info) != 6 or info[0] != "4" or not isinstance(info[4], list) or len(info[4]) != 2:
            raise ValueError("Unknown radio button profile")
        if element.find("SelectedValue") is None:
            raise ValueError("Specify a typed SelectedValue")
        info[4] = radio_value(element, info[4])
        return
    slots = range_slots(element.tag, info)
    if not slots:
        raise ValueError("Unknown range control profile")
    validate_range(element)
    for field, index in slots.items():
        value = element.findtext(field)
        if value == reference.findtext(field):
            continue
        if value is None:
            raise ValueError(f"Specify {field} explicitly")
        if field == "ShowPercent":
            value = "1" if value in ("true", "1") else "0"
        info[1][index] = value
