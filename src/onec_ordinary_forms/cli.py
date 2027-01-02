#!/usr/bin/env python3
"""Read and build 1C ordinary forms using an XML model."""

from __future__ import annotations

import argparse
from functools import lru_cache
from dataclasses import dataclass
import copy
import hashlib
import importlib.resources
import re
import sys
import tempfile
import textwrap
import xml.etree.ElementTree as ET
from pathlib import Path
import base64
import json

from .ordinary_platform import CONTROL_EVENT_NAME_BY_TYPE_AND_ID
from .special import RANGE_SLOTS, patch_special, read_special
from onec_ordinary_forms.corpus import build_corpus_report, write_report
from onec_ordinary_forms.formbin import (
    parse_form_bin_container,
    build_form_bin_container,
    pack_form_bin,
    unpack_form_bin,
)
from onec_ordinary_forms.liststream import parse_list_stream_document
from onec_ordinary_forms.ordinary_platform import ORDINARY_CONTROL_CLASS_BY_GUID, ORDINARY_CONTROL_GUID_BY_TYPE
from onec_ordinary_forms.ordinary_properties import ORDINARY_CONTROL_DESCRIPTORS, control_descriptor
from onec_ordinary_forms.ordinary_stream import (
    DEFAULT_TABLE_VIEW_PROFILE,
    PANEL_PAGES_REPR_NAME_BY_CODE,
    STANDARD_COMMANDBAR_NAME_BY_ID,
    STANDARD_COMMAND_EVENT_UUID,
    TABLE_INPUT_ROWS_MODE_CODES,
    TABLE_SCROLLBAR_CODES,
    TABLE_SELECTION_MODE_CODES,
    TABLE_VIEW_PROFILE_BITS,
    COLUMN_INPUT_FLAGS,
    compress_table_column_value_payload,
    decode_column_input,
    action_records,
    apply_geometry_bindings_to_raw,
    asset_path_in,
    attribute_link_table,
    attribute_record_from_xml,
    auto_assign_missing_ids,
    bool_record_from_xml,
    collect_explicit_data_links,
    control_stream_from_xml,
    control_stream_from_xml_with_page,
    control_type_from_xml_tag,
    events_from_xml,
    event_table_from_xml,
    form_stream_from_object_xml,
    geometry_stream_from_xml,
    get_multilang_text,
    group_box_border_code,
    localized_text_record,
    panel_pages_representation_code,
    panel_position_records,
    reference_input_record,
    panel_state_record,
    position_size,
    root_panel_base_info_record,
    shortcut_record_from_xml,
    shortcut_text_from_record,
    table_column_pattern_record_from_xml,
    column_style_with_read_only,
    table_column_record,
    table_column_type_pattern_from_xml,
    table_column_value_payload_from_xml,
    table_enum_code,
    table_view_profile_from_xml,
    text_or_default,
    type_pattern_from_xml,
)
from onec_ordinary_forms.bracket import control_index_from_root
from onec_ordinary_forms.ui_values import ORDINARY_STYLE_COLOR_NAMES
from onec_ordinary_forms.value_codec import (
    TYPE_CODE_NAMES,
    clean_atom,
    localized_text_from_record as decode_localized_text_record,
    parse_type_domain_pattern,
    quote_atom,
)


SCHEMA_VERSION = "0.1"
XSI_NS = "http://www.w3.org/2001/XMLSchema-instance"
ORDINARY_FORM_SCHEMA = "OrdinaryForm.xsd"
PLATFORM_CONFIG_SCHEMA = "PlatformConfigStructure.xsd"
KNOWN_SCHEMAS = (ORDINARY_FORM_SCHEMA, PLATFORM_CONFIG_SCHEMA)

ET.register_namespace("xsi", XSI_NS)


TYPE_CODE_MAP = {key: value for key, value in TYPE_CODE_NAMES.items() if key != "U"}

ANCHOR_KIND_MAP = {
    "0": "none",
    "1": "absolute",
    "2": "targetEdgeOffset",
    "3": "targetCenterOffset",
    "4": "expression",
    "5": "relative",
    "6": "group",
}

EDGE_NAME_MAP = {
    "-1": "unknown",
    "0": "top",
    "1": "bottom",
    "2": "left",
    "3": "right",
    "4": "width",
    "5": "height",
    "6": "none",
}

BINDING_SLOT_ROLE = {
    1: "top",
    2: "bottom",
    3: "left",
    4: "right",
    5: "verticalCenter",
    6: "horizontalCenter",
}

DIMENSION_SLOT_ROLE = {
    1: "height",
    2: "minHeight",
    3: "stretch",
    4: "width",
}

DIMENSION_MODE_MAP = {
    "0": "fixed",
    "1": "auto",
    "2": "bound",
    "20": "stretch",
}

BINDING_MODE_MAP = {
    "0": "edgeToEdge",
    "1": "group",
    "10": "compound",
}

BINDING_COORDINATE_SLOT = {value: key for key, value in BINDING_SLOT_ROLE.items()}
DIMENSION_NAME_SLOT = {value: key for key, value in DIMENSION_SLOT_ROLE.items()}


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def set_text(parent: ET.Element, tag: str, text: object | None) -> ET.Element:
    child = ET.SubElement(parent, tag)
    child.text = "" if text is None else str(text)
    return child


def raw_to_text(value: object) -> str:
    if isinstance(value, list):
        return " ".join(raw_to_text(item) for item in value)
    return str(value)


def clean_token(value: object) -> str:
    return clean_atom(value)


def scalar_kind(value: object) -> str:
    text = clean_token(value)
    if text in ("true", "false"):
        return "boolean"
    try:
        int(text)
        return "integer"
    except (TypeError, ValueError):
        pass
    try:
        float(text)
        return "number"
    except (TypeError, ValueError):
        return "string"


def is_scalar(value: object) -> bool:
    return not isinstance(value, list)


def set_typed_attr(node: ET.Element, name: str, value: object) -> None:
    node.set(name, clean_token(value))
    node.set(f"{name}Type", scalar_kind(value))


def pattern_node_from_prop(prop: dict) -> list | None:
    raw = prop.get("raw", [])
    for index, item in enumerate(raw):
        if item == '"Pattern"' and index + 1 < len(raw):
            return raw[index + 1] if isinstance(raw[index + 1], list) else [raw[index + 1]]
        if isinstance(item, list) and item and item[0] == '"Pattern"':
            if len(item) == 1:
                return []
            tail = item[1:]
            return tail[0] if len(tail) == 1 and isinstance(tail[0], list) else tail
    return None


def pattern_from_prop(prop: dict) -> str:
    pattern = pattern_node_from_prop(prop)
    return "" if pattern is None else raw_to_text(pattern)


def metadata_object_type_map(metadata: dict | None) -> dict[str, str]:
    if not metadata:
        return {}
    result: dict[str, str] = {}
    name = metadata.get("name")
    header = metadata.get("header", [])
    try:
        object_uuid = header[0][3][1][1][1]
    except (IndexError, TypeError):
        object_uuid = None
    if name and object_uuid:
        result[str(object_uuid)] = f"cfg:ExternalDataProcessorObject.{name}"
    return result


def decoded_pattern_types(pattern: list | None, object_types: dict[str, str]) -> list[dict[str, str]]:
    return [
        {
            "code": item.code,
            "name": item.type_name,
            "kind": item.kind,
            **({"uuid": item.uuid} if item.uuid else {}),
        }
        for item in parse_type_domain_pattern(pattern, object_types)
    ]


def add_type(parent: ET.Element, pattern: list | None, object_types: dict[str, str], tag: str = "Type") -> None:
    type_node = ET.SubElement(parent, tag)
    decoded = decoded_pattern_types(pattern, object_types)
    if pattern is None:
        type_node.set("source", "missingPattern")
    elif not decoded:
        type_node.set("source", "emptyPattern")
    else:
        type_node.set("source", "TypeDomainPattern")
    if pattern is not None:
        pattern_node = ET.SubElement(type_node, "Pattern")
        pattern_node.set("encoding", "TypeDomainPattern")
        pattern_node.set("itemCount", str(len(decoded)))
        index = 0
        while index < len(pattern):
            code = clean_token(pattern[index])
            item_node = ET.SubElement(pattern_node, "PatternItem")
            item_node.set("code", code)
            if code == "#" and index + 1 < len(pattern):
                uuid = clean_token(pattern[index + 1])
                item_node.set("uuid", uuid)
                item_node.set("typeName", object_types.get(uuid, f"cfg:uuid.{uuid}"))
                index += 2
            else:
                item_node.set("typeName", TYPE_CODE_MAP.get(code, f"unknown:{code}"))
                index += 1

    for item in decoded:
        item_node = ET.SubElement(type_node, "TypeName")
        item_node.set("code", item["code"])
        item_node.set("kind", item["kind"])
        if item.get("uuid"):
            item_node.set("uuid", item["uuid"])
        item_node.text = item["name"]
    if pattern is not None and not decoded:
        item_node = ET.SubElement(type_node, "TypeName")
        item_node.set("kind", "any")
        item_node.set("code", "")
        item_node.text = "xs:anyType"


def add_multilang_text(parent: ET.Element, tag: str, value: str) -> ET.Element:
    node = ET.SubElement(parent, tag)
    item = ET.SubElement(node, "Item")
    item.set("lang", "ru")
    item.text = value
    return node


def get_multilang_text(parent: ET.Element | None, tag: str) -> str:
    if parent is None:
        return ""
    node = parent.find(tag)
    if node is None:
        return ""
    for item in node.findall("Item"):
        if item.get("lang") in (None, "ru"):
            return item.text or ""
    first = node.find("Item")
    return "" if first is None else (first.text or "")


def quote_form_string(value: str) -> str:
    return value.replace('"', '""')


def page_title(page_data: dict | None) -> str:
    if not isinstance(page_data, dict):
        return ""
    raw = page_data.get("raw") or []
    try:
        return clean_token(raw[1][2][1])
    except (IndexError, TypeError):
        return ""


def localized_text_from_record(value: object) -> str:
    return decode_localized_text_record(value)


def update_caption(previous, value):
    """Update Russian text while retaining other languages in the stream."""
    if (isinstance(previous, list) and len(previous) >= 3 and previous[0] == "1"
            and previous[1] == str(len(previous) - 2)
            and all(isinstance(row, list) and len(row) == 2 for row in previous[2:])):
        result = copy.deepcopy(previous)
        for row in result[2:]:
            if clean_token(row[0]) == "ru":
                row[1] = quote_atom(value)
                return result
        result.append([quote_atom("ru"), quote_atom(value)])
        result[1] = str(len(result) - 2)
        return result
    return localized_text_record(value)


def item_title(item_data: dict | None, control_type: str) -> str:
    if not isinstance(item_data, dict):
        return ""
    raw = item_data.get("raw") or []
    if not isinstance(raw, list):
        return ""
    if len(raw) <= 2 or not isinstance(raw[2], list):
        return first_localized_text_without_base_tooltip(raw, control_type)
    info = raw[2]
    if clean_token(info[0]) == "3" and len(info) > 1 and isinstance(info[1], list) and len(info[1]) > 2:
        return localized_text_from_record(info[1][2])
    if clean_token(info[0]) == "0" and control_type == "GroupBox" and len(info) > 1 and isinstance(info[1], list) and len(info[1]) > 2:
        return localized_text_from_record(info[1][2])
    if clean_token(info[0]) == "1" and len(info) > 1 and isinstance(info[1], list):
        if len(info[1]) > 2:
            title = localized_text_from_record(info[1][2])
            if title:
                return title
        if control_type == "Panel":
            pages = panel_pages_from_raw(raw)
            return pages[0]["title"] if pages else ""
    return first_localized_text_without_base_tooltip(raw, control_type)


def first_localized_text_without_base_tooltip(value: object, control_type: str = "") -> str:
    if not isinstance(value, list):
        return ""
    if event_binding_from_record(value, control_type):
        return ""
    text = localized_text_from_record(value)
    if text:
        return text
    base = value if len(value) >= 13 and clean_token(value[0]) == "10" else None
    for index, child in enumerate(value):
        if base is not None and index == 12:
            continue
        found = first_localized_text_without_base_tooltip(child, control_type)
        if found:
            return found
    return ""


def build_element_index(control_index: dict) -> dict[str, dict[str, str]]:
    data = control_index.get("data", {})
    result: dict[str, dict[str, str]] = {}
    for path, value in data.items():
        if not isinstance(value, dict) or value.get("id") is None:
            continue
        result[str(value["id"])] = {
            "id": str(value["id"]),
            "name": path.rsplit("/", 1)[-1],
            "path": path,
        }
    return result


def action_binding(item_data: dict | None) -> dict[str, str]:
    if not isinstance(item_data, dict):
        return {}
    raw = item_data.get("raw") or []
    result: dict[str, str] = {}

    def walk(value: object) -> None:
        if result.get("name") and result.get("uuid"):
            return
        if not isinstance(value, list):
            return
        if (
            len(value) >= 3
            and clean_token(value[0]) == "3"
            and isinstance(value[1], str)
            and isinstance(value[2], str)
            and re.fullmatch(
                r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
                clean_token(value[2]),
            )
        ):
            result["name"] = clean_token(value[1])
            result["uuid"] = clean_token(value[2])
            return
        if (
            len(value) >= 3
            and isinstance(value[1], str)
            and re.fullmatch(
                r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
                value[1],
            )
            and isinstance(value[2], list)
            and len(value[2]) >= 2
        ):
            if value[2][0] == "3":
                result["id"] = clean_token(value[0])
                result["uuid"] = value[1]
                result["name"] = clean_token(value[2][1])
                title = first_localized_text(value[2])
                if title:
                    result["title"] = title
                return
            if value[2][0] == "6":
                result["id"] = clean_token(value[0])
                result["uuid"] = value[1]
                result["kind"] = "6"
                result["name"] = "StandardAction"
                result["payload"] = json.dumps(value[2], ensure_ascii=False)
                return
        for index, child in enumerate(value):
            walk(child)

    walk(raw)
    return result


def geometry_from_raw(raw: object) -> dict[str, str]:
    if not isinstance(raw, list) or len(raw) < 5:
        return {}
    try:
        left, top, right, bottom = (int(raw[1]), int(raw[2]), int(raw[3]), int(raw[4]))
    except (TypeError, ValueError):
        return {}
    return {
        "left": str(left),
        "top": str(top),
        "right": str(right),
        "bottom": str(bottom),
        "width": str(right - left),
        "height": str(bottom - top),
    }


def control_geometry_record(raw: object) -> list[object] | None:
    if not isinstance(raw, list):
        return None
    for child in reversed(raw):
        if isinstance(child, list) and geometry_from_raw(child):
            return child
    return None


def control_metadata_record(raw: object) -> list[object] | None:
    if not isinstance(raw, list):
        return None
    for child in reversed(raw):
        if isinstance(child, list) and len(child) >= 2 and clean_token(child[0]) == "14":
            return child
    return None


def int_attr(node: ET.Element, name: str, value: object) -> None:
    try:
        node.set(name, str(int(value)))
    except (TypeError, ValueError):
        node.set(name, clean_token(value))


def describe_target(target: object, current_id: str, element_index: dict[str, dict[str, str]]) -> dict[str, str]:
    target_id = clean_token(target)
    if target_id == "-1":
        return {"target": "none"}
    if target_id == "0":
        return {"target": "parent"}
    if target_id == current_id:
        entry = element_index.get(target_id, {})
        return {"target": "self", "targetId": target_id, "targetName": entry.get("name", "")}
    entry = element_index.get(target_id)
    if entry:
        return {"target": "element", "targetId": target_id, "targetName": entry["name"]}
    return {"target": "unknown", "targetId": target_id}


def add_raw_value(parent: ET.Element, tag: str, value: object, *, index: int | None = None) -> ET.Element:
    node = ET.SubElement(parent, tag)
    if index is not None:
        node.set("index", str(index))
    if isinstance(value, list):
        node.set("kind", "list")
        node.set("count", str(len(value)))
        for child_index, child in enumerate(value, start=1):
            add_raw_value(node, "Value", child, index=child_index)
    else:
        quoted = isinstance(value, str) and len(value) >= 2 and value[0] == value[-1] == '"'
        node.set("kind", "quotedString" if quoted else scalar_kind(value))
        node.text = clean_token(value)
    return node


def is_simple_anchor(value: object) -> bool:
    return isinstance(value, list) and len(value) == 4 and all(is_scalar(item) for item in value)


def add_anchor(
    parent: ET.Element,
    tag: str,
    value: object,
    current_id: str,
    element_index: dict[str, dict[str, str]],
) -> None:
    node = ET.SubElement(parent, tag)
    if is_simple_anchor(value):
        kind = clean_token(value[0])
        node.set("relation", ANCHOR_KIND_MAP.get(kind, f"kind{kind}"))
        if len(value) > 1:
            for name, attr_value in describe_target(value[1], current_id, element_index).items():
                if attr_value:
                    node.set(name, attr_value)
        if len(value) > 2:
            edge = clean_token(value[2])
            node.set("side", EDGE_NAME_MAP.get(edge, f"edge{edge}"))
        if len(value) > 3:
            node.set("offset", clean_token(value[3]))
    elif isinstance(value, list):
        node.set("relation", "rawList")
        node.set("count", str(len(value)))
        for index, item in enumerate(value, start=1):
            add_raw_value(node, "Value", item, index=index)
    else:
        set_typed_attr(node, "value", value)


def add_binding(
    parent: ET.Element,
    tag: str,
    slot: int,
    binding: object,
    current_id: str,
    element_index: dict[str, dict[str, str]],
) -> None:
    node = ET.SubElement(parent, tag)
    if tag == "Binding":
        node.set("coordinate", BINDING_SLOT_ROLE.get(slot, f"slot{slot}"))
    elif tag == "DimensionBinding":
        node.set("dimension", DIMENSION_SLOT_ROLE.get(slot, f"slot{slot}"))
        if isinstance(binding, list):
            if binding:
                int_attr(node, "mode", binding[0])
                mode = clean_token(binding[0])
                node.set("modeName", DIMENSION_MODE_MAP.get(mode, f"mode{mode}"))
            if len(binding) > 1:
                for name, attr_value in describe_target(binding[1], current_id, element_index).items():
                    if attr_value:
                        node.set(name, attr_value)
            if len(binding) > 2:
                edge = clean_token(binding[2])
                node.set("side", EDGE_NAME_MAP.get(edge, f"edge{edge}"))
            for extra_index, extra in enumerate(binding[3:], start=1):
                add_anchor(node, f"Extra{extra_index}", extra, current_id, element_index)
            return
    if isinstance(binding, list):
        if binding:
            int_attr(node, "mode", binding[0])
            mode = clean_token(binding[0])
            node.set("modeName", BINDING_MODE_MAP.get(mode, f"mode{mode}"))
        if len(binding) > 1:
            add_anchor(node, "From", binding[1], current_id, element_index)
        if len(binding) > 2:
            add_anchor(node, "To", binding[2], current_id, element_index)
        for extra_index, extra in enumerate(binding[3:], start=1):
            add_anchor(node, f"Extra{extra_index}", extra, current_id, element_index)
    else:
        node.set("value", clean_token(binding))


def add_geometry(
    parent: ET.Element,
    item_data: dict | None,
    element_index: dict[str, dict[str, str]],
) -> None:
    if not isinstance(item_data, dict):
        return
    raw = item_data.get("raw") or []
    if not isinstance(raw, list):
        return
    geometry_raw = control_geometry_record(raw)
    if geometry_raw is None:
        return
    geometry = geometry_from_raw(geometry_raw)
    if not geometry:
        return
    current_id = str(item_data.get("id", ""))
    node = ET.SubElement(parent, "Position")
    for key, value in geometry.items():
        node.set(key, value)
    if len(geometry_raw) > 5 and clean_token(geometry_raw[5]) != "1":
        node.set("layoutMode", clean_token(geometry_raw[5]))
    add_layout_group(node, geometry_raw)
    node.set("unit", "form")

    anchors = ET.SubElement(node, "Bindings")
    if isinstance(geometry_raw, list):
        for index, binding in enumerate(geometry_raw[6:12], start=1):
            add_binding(anchors, "Binding", index, binding, current_id, element_index)
        if add_flagged_height_width_dimension_bindings(node, anchors, geometry_raw, current_id, element_index):
            return
        if add_inline_segmented_dimension_bindings(node, anchors, geometry_raw, current_id, element_index):
            return
        if add_inline_dual_counted_dimension_bindings(node, anchors, geometry_raw, current_id, element_index):
            return
        if add_inline_counted_dimension_bindings(node, anchors, geometry_raw, current_id, element_index):
            return
        if add_counted_dimension_bindings(node, anchors, geometry_raw, current_id, element_index):
            return
        if add_four_slot_dimension_bindings(node, anchors, geometry_raw, current_id, element_index):
            return
        for index, binding in enumerate(geometry_raw[13:17], start=1):
            add_binding(anchors, "DimensionBinding", index, binding, current_id, element_index)


def add_four_slot_dimension_bindings(
    position: ET.Element,
    bindings: ET.Element,
    geometry_raw: list[object],
    current_id: str,
    element_index: dict[str, dict[str, str]],
) -> bool:
    """Decode the 4 counted dependency sections (top/bottom/left/right) at geometry[12:]."""

    if len(geometry_raw) < 17:
        return False
    cursor = 12
    sections: list[list[object]] = []
    for _ in range(4):
        if cursor >= len(geometry_raw) or isinstance(geometry_raw[cursor], list):
            return False
        try:
            count = int(clean_token(geometry_raw[cursor]))
        except ValueError:
            return False
        if count < 0:
            return False
        cursor += 1
        end = cursor + count
        if end > len(geometry_raw):
            return False
        records = geometry_raw[cursor:end]
        if any(not isinstance(record, list) for record in records):
            return False
        sections.append(records)
        cursor = end
    if not any(sections):
        return False
    tail_values = geometry_raw[cursor:]
    if any(isinstance(value, list) for value in tail_values):
        return False
    position.set("dimensionProfile", "fourSlot")
    position.set("dimensionSegments", " ".join(str(len(section)) for section in sections))
    tail = [clean_token(value) for value in tail_values]
    if tail:
        position.set("layoutTail", " ".join(tail))
    for slot_index, records in enumerate(sections):
        for index, binding in enumerate(records, start=1):
            add_binding(bindings, "DimensionBinding", index, binding, current_id, element_index)
            bindings[-1].set("section", f"slot{slot_index}")
    return True


def add_counted_dimension_bindings(
    position: ET.Element,
    bindings: ET.Element,
    geometry_raw: list[object],
    current_id: str,
    element_index: dict[str, dict[str, str]],
) -> bool:
    if len(geometry_raw) < 15:
        return False
    try:
        primary_count = int(clean_token(geometry_raw[13]))
    except ValueError:
        return False
    primary_start = 14
    primary_end = primary_start + primary_count
    if primary_count <= 0 or primary_end >= len(geometry_raw):
        return False
    if not all(isinstance(record, list) for record in geometry_raw[primary_start:primary_end]):
        return False
    try:
        secondary_count = int(clean_token(geometry_raw[primary_end + 1]))
    except (IndexError, ValueError):
        return False
    secondary_start = primary_end + 2
    secondary_end = secondary_start + secondary_count
    if secondary_end > len(geometry_raw):
        return False
    if secondary_count > 0 and not all(isinstance(record, list) for record in geometry_raw[secondary_start:secondary_end]):
        return False
    position.set("dimensionProfile", "counted")
    position.set("primaryDimensionMarker", clean_token(geometry_raw[12]))
    position.set("secondaryDimensionMarker", clean_token(geometry_raw[primary_end]))
    tail = [clean_token(value) for value in geometry_raw[secondary_end:]]
    if tail:
        position.set("layoutTail", " ".join(tail))
    for index, binding in enumerate(geometry_raw[primary_start:primary_end], start=1):
        add_binding(bindings, "DimensionBinding", index, binding, current_id, element_index)
        bindings[-1].set("section", "primary")
    for index, binding in enumerate(geometry_raw[secondary_start:secondary_end], start=1):
        add_binding(bindings, "DimensionBinding", index, binding, current_id, element_index)
        bindings[-1].set("section", "secondary")
    return True


def add_flagged_height_width_dimension_bindings(
    position: ET.Element,
    bindings: ET.Element,
    geometry_raw: list[object],
    current_id: str,
    element_index: dict[str, dict[str, str]],
) -> bool:
    if len(geometry_raw) < 20:
        return False
    if not (
        clean_token(geometry_raw[12]) == "1"
        and isinstance(geometry_raw[13], list)
        and clean_token(geometry_raw[14]) == "0"
        and clean_token(geometry_raw[15]) == "0"
        and clean_token(geometry_raw[16]) == "1"
        and isinstance(geometry_raw[17], list)
        and clean_token(geometry_raw[18]) == "0"
        and clean_token(geometry_raw[19]) == "0"
    ):
        return False
    tail_values = geometry_raw[20:]
    if any(isinstance(value, list) for value in tail_values):
        return False
    position.set("dimensionProfile", "flaggedHeightWidth")
    tail = [clean_token(value) for value in tail_values]
    if tail:
        position.set("layoutTail", " ".join(tail))
    add_binding(bindings, "DimensionBinding", 1, geometry_raw[13], current_id, element_index)
    add_binding(bindings, "DimensionBinding", 4, geometry_raw[17], current_id, element_index)
    return True


def add_inline_counted_dimension_bindings(
    position: ET.Element,
    bindings: ET.Element,
    geometry_raw: list[object],
    current_id: str,
    element_index: dict[str, dict[str, str]],
) -> bool:
    if len(geometry_raw) < 14:
        return False
    try:
        count = int(clean_token(geometry_raw[12]))
    except ValueError:
        return False
    if count <= 0:
        return False
    start = 13
    end = start + count
    if end > len(geometry_raw):
        return False
    records = geometry_raw[start:end]
    if any(not isinstance(record, list) for record in records):
        return False
    tail_values = geometry_raw[end:]
    if any(isinstance(value, list) for value in tail_values):
        return False
    position.set("dimensionProfile", "inlineCounted")
    position.set("primaryDimensionMarker", str(count))
    tail = [clean_token(value) for value in tail_values]
    if tail:
        position.set("layoutTail", " ".join(tail))
    for index, binding in enumerate(records, start=1):
        add_binding(bindings, "DimensionBinding", index, binding, current_id, element_index)
        bindings[-1].set("section", "primary")
    return True


def add_inline_segmented_dimension_bindings(
    position: ET.Element,
    bindings: ET.Element,
    geometry_raw: list[object],
    current_id: str,
    element_index: dict[str, dict[str, str]],
) -> bool:
    if len(geometry_raw) < 16:
        return False
    try:
        count = int(clean_token(geometry_raw[12]))
    except ValueError:
        return False
    if count <= 0:
        return False
    cursor = 13
    first_end = cursor + count
    if first_end > len(geometry_raw) or not all(isinstance(record, list) for record in geometry_raw[cursor:first_end]):
        return False
    segments: list[tuple[str, list[object]]] = [("", geometry_raw[cursor:first_end])]
    cursor = first_end
    while cursor < len(geometry_raw):
        marker = clean_token(geometry_raw[cursor])
        if isinstance(geometry_raw[cursor], list):
            return False
        try:
            marker_count = int(marker)
        except ValueError:
            break
        if cursor + 1 < len(geometry_raw) and isinstance(geometry_raw[cursor + 1], list):
            count = marker_count
            marker = ""
            cursor += 1
        elif cursor + 2 < len(geometry_raw) and isinstance(geometry_raw[cursor + 2], list):
            try:
                count = int(clean_token(geometry_raw[cursor + 1]))
            except ValueError:
                break
            cursor += 2
        else:
            break
        end = cursor + count
        if count <= 0 or end > len(geometry_raw):
            return False
        records = geometry_raw[cursor:end]
        if not all(isinstance(record, list) for record in records):
            return False
        segments.append((marker, records))
        cursor = end
    if len(segments) <= 1:
        return False
    tail_values = geometry_raw[cursor:]
    if any(isinstance(value, list) for value in tail_values):
        return False
    position.set("dimensionProfile", "inlineSegmented")
    position.set("dimensionSegments", " ".join(segment_spec(marker, len(records)) for marker, records in segments))
    tail = [clean_token(value) for value in tail_values]
    if tail:
        position.set("layoutTail", " ".join(tail))
    for segment_index, (_marker, records) in enumerate(segments):
        section = "primary" if segment_index == 0 else f"segment{segment_index + 1}"
        for index, binding in enumerate(records, start=1):
            add_binding(bindings, "DimensionBinding", index, binding, current_id, element_index)
            bindings[-1].set("section", section)
    return True


def segment_spec(marker: str, count: int) -> str:
    return f"{marker}:{count}" if marker else str(count)


def add_inline_dual_counted_dimension_bindings(
    position: ET.Element,
    bindings: ET.Element,
    geometry_raw: list[object],
    current_id: str,
    element_index: dict[str, dict[str, str]],
) -> bool:
    if len(geometry_raw) < 17:
        return False
    try:
        primary_count = int(clean_token(geometry_raw[12]))
    except ValueError:
        return False
    if primary_count <= 0:
        return False
    primary_start = 13
    primary_end = primary_start + primary_count
    if primary_end + 1 >= len(geometry_raw):
        return False
    primary = geometry_raw[primary_start:primary_end]
    if not all(isinstance(record, list) for record in primary):
        return False
    secondary_marker = clean_token(geometry_raw[primary_end])
    try:
        secondary_count = int(clean_token(geometry_raw[primary_end + 1]))
    except ValueError:
        return False
    secondary_start = primary_end + 2
    secondary_end = secondary_start + secondary_count
    if secondary_count <= 0 or secondary_end > len(geometry_raw):
        return False
    secondary = geometry_raw[secondary_start:secondary_end]
    if not all(isinstance(record, list) for record in secondary):
        return False
    tail_values = geometry_raw[secondary_end:]
    if any(isinstance(value, list) for value in tail_values):
        return False
    position.set("dimensionProfile", "inlineDualCounted")
    position.set("primaryDimensionMarker", str(primary_count))
    position.set("secondaryDimensionMarker", secondary_marker)
    tail = [clean_token(value) for value in tail_values]
    if tail:
        position.set("layoutTail", " ".join(tail))
    for index, binding in enumerate(primary, start=1):
        add_binding(bindings, "DimensionBinding", index, binding, current_id, element_index)
        bindings[-1].set("section", "primary")
    for index, binding in enumerate(secondary, start=1):
        add_binding(bindings, "DimensionBinding", index, binding, current_id, element_index)
        bindings[-1].set("section", "secondary")
    return True


def add_layout_group(node: ET.Element, geometry_raw: list[object]) -> None:
    if len(geometry_raw) < 5 or clean_token(geometry_raw[0]) == "3":
        return
    if any(isinstance(value, list) for value in geometry_raw[-5:]):
        return
    group, order, next_order, flag1, flag2 = [clean_token(value) for value in geometry_raw[-5:]]
    prefix = layout_group_prefix_tail(geometry_raw)
    if prefix:
        node.set("layoutPreTail", " ".join(prefix))
    node.set("layoutGroup", group)
    node.set("layoutOrder", order)
    if flag1 != "0":
        node.set("layoutFlag1", flag1)
    if flag2 != "0":
        node.set("layoutFlag2", flag2)
    try:
        if int(next_order) != int(order) + 1:
            node.set("layoutNextOrder", next_order)
    except ValueError:
        node.set("layoutNextOrder", next_order)


def layout_group_prefix_tail(geometry_raw: list[object]) -> list[str]:
    if len(geometry_raw) <= 22:
        return []
    if not all(not isinstance(value, list) for value in geometry_raw[-5:]):
        return []
    cursor = 17
    if len(geometry_raw) > 12:
        try:
            count = int(clean_token(geometry_raw[12]))
        except ValueError:
            count = 0
        if count > 0:
            cursor = 13 + count
    prefix = geometry_raw[cursor:-5]
    if any(isinstance(value, list) for value in prefix):
        return []
    return [clean_token(value) for value in prefix]


def find_base64_payload(value: object) -> str:
    if isinstance(value, str):
        text = clean_token(value)
        if text.startswith("#base64:"):
            return text[8:]
    if isinstance(value, list):
        for child in value:
            found = find_base64_payload(child)
            if found:
                return found
    return ""


def add_picture(parent: ET.Element, item_data: dict | None, item_name: str, asset_root: Path) -> None:
    if not isinstance(item_data, dict):
        return
    payload = find_base64_payload(item_data.get("raw"))
    if not payload:
        return
    add_picture_node_from_payload(parent, payload, item_name, asset_root)


def add_picture_node_from_payload(parent: ET.Element, payload: str, item_name: str, asset_root: Path) -> None:
    try:
        data = base64.b64decode(payload)
    except Exception:
        data = b""
    if data.startswith(b"GIF"):
        ext = "gif"
        mime = "image/gif"
    elif data.startswith(b"\x89PNG\r\n\x1a\n"):
        ext = "png"
        mime = "image/png"
    else:
        ext = "bin"
        mime = ""
    rel_path = Path("Items") / item_name / f"Picture.{ext}"
    asset_path = asset_path_in(asset_root, rel_path)
    asset_path.parent.mkdir(parents=True, exist_ok=True)
    if data:
        asset_path.write_bytes(data)
    node = ET.SubElement(parent, "Picture")
    node.set("file", rel_path.as_posix())
    node.set("size", str(len(data)))
    if data:
        node.set("sha256", sha256_bytes(data))
        if mime:
            node.set("mime", mime)


def add_button_picture(parent: ET.Element, item: dict, item_data: object, asset_root: Path) -> None:
    if str(item.get("type", "")) != "Button":
        return
    if not isinstance(item_data, dict):
        return
    raw = item_data.get("raw")
    if not isinstance(raw, list) or len(raw) <= 2 or not isinstance(raw[2], list):
        return
    info = raw[2]
    if len(info) <= 1 or not isinstance(info[1], list):
        return
    button_info = info[1]
    if len(button_info) <= 8:
        return
    picture = button_info[8]
    payload = find_base64_payload(picture)
    if payload:
        add_picture_node_from_payload(parent, payload, str(item.get("name", "Button")), asset_root)
        return
    if (
        isinstance(picture, list)
        and len(picture) >= 3
        and clean_token(picture[0]) == "4"
        and clean_token(picture[1]) == "1"
        and isinstance(picture[2], list)
        and picture[2]
    ):
        node = ET.SubElement(parent, "Picture")
        if len(picture[2]) >= 2 and clean_token(picture[2][0]) == "0":
            node.set("standardUuid", clean_token(picture[2][1]))
        else:
            node.set("standardId", clean_token(picture[2][0]))


def add_activex_properties(parent: ET.Element, item: dict, item_data: object) -> None:
    if str(item.get("type", "")) != "ActiveXControl":
        return
    if not isinstance(item_data, dict):
        return
    raw = item_data.get("raw")
    if not isinstance(raw, list) or len(raw) <= 2 or not isinstance(raw[2], list):
        return
    info = raw[2]
    if len(info) > 1:
        set_text(parent, "Clsid", clean_token(info[1]))
    state = ET.SubElement(parent, "State")
    added = 0
    for index, value in ((1, info[4] if len(info) > 4 else None), (2, info[8] if len(info) > 8 else None)):
        payload = find_base64_payload(value)
        if not payload:
            continue
        blob = ET.SubElement(state, "StateBlob")
        blob.set("slot", str(index))
        blob.set("encoding", "base64")
        blob.text = "".join(payload.split())
        added += 1
    if not added:
        parent.remove(state)


def add_semantic_item(
    parent: ET.Element,
    item: dict,
    data: dict,
    raw_key: str,
    element_index: dict[str, dict[str, str]],
    asset_root: Path,
) -> None:
    item_type = str(item.get("type") or "")
    public_type = "Panel" if item_type == "Item" else item_type
    descriptor = control_descriptor(public_type)
    node = ET.SubElement(parent, descriptor.xml_tag if descriptor is not None else str(item.get("type") or "Item"))
    node.set("name", str(item.get("name", "")))
    children = item.get("child") or []
    item_data = data.get(raw_key)
    if not isinstance(item_data, dict) and isinstance(item.get("raw"), list):
        item_data = item
    item_id = ""
    if isinstance(item_data, dict) and item_data.get("id") is not None:
        item_id = str(item_data["id"])
        node.set("id", item_id)
    link_info = (data.get("-links-") or {}).get(item_id) if isinstance(data, dict) and item_id else None
    if isinstance(link_info, dict):
        if link_info.get("kind"):
            node.set("dataLinkKind", str(link_info["kind"]))
        if link_info.get("slot"):
            node.set("dataLinkSlot", str(link_info["slot"]))
        if link_info.get("uuid"):
            node.set("dataLinkUuid", str(link_info["uuid"]))
    if public_type == "CommandBar" and isinstance(item_data, dict) and isinstance(item_data.get("raw"), list):
        meta = control_metadata_record(item_data["raw"])
        if meta is not None and len(meta) > 2:
            target_id = clean_token(meta[2])
            if target_id not in {"", "0", "4294967295"} and target_id in element_index:
                target_name = element_index[target_id].get("name", "")
                if target_name:
                    node.set("actionSource", target_name)
    # A table has no own caption slot. Do not borrow the first column caption.
    title = "" if public_type == "Table" else item_title(item_data, public_type)
    if title:
        add_multilang_text(node, "Title", title)
    add_group_box_properties(node, public_type, item_data)
    add_panel_properties(node, public_type, item_data)
    add_tooltip(node, item_data)
    if isinstance(link_info, dict) and link_info.get("slot"):
        slot = str(link_info["slot"])
        for attribute_name, attribute_slot in (data.get("-attributeSlots-") or {}).items():
            if str(attribute_slot) == slot:
                set_text(node, "DataPath", attribute_name)
                break
    if not (node.findtext("DataPath") or "") and isinstance(item_data, dict) and isinstance(item_data.get("raw"), list):
        metadata = control_metadata_record(item_data["raw"])
        if metadata is not None and len(metadata) > 1:
            candidate = clean_token(metadata[1])
            if candidate and (
                candidate in (data.get("-attributeSlots-") or {})
                or str(item.get("type")) in {"InputField", "CheckBox", "RadioButton", "ChoiceField"}
            ):
                set_text(node, "DataPath", candidate)
    if isinstance(item_data, dict):
        read_special(node, item_data.get("raw"))
    add_first_in_group(node, item, item_data)
    add_visible(node, item_data)
    add_read_only(node, item, item_data)
    add_input_field_properties(node, item, item_data)
    add_choice_field_properties(node, item, item_data)
    add_table_view_properties(node, item, item_data)
    add_table_columns(node, item, item_data, asset_root)
    add_chart_properties(node, item, item_data)
    add_pivot_chart_properties(node, item, item_data)
    add_geographical_schema_properties(node, item, item_data)
    add_activex_properties(node, item, item_data)
    add_button_picture(node, item, item_data, asset_root)
    add_label_properties(node, item, item_data)
    add_button_style_properties(node, item, item_data)
    add_default_action(node, public_type, item_data)
    if public_type == "Label":
        add_color(node, "TextColor", item_data, 3)
        add_color(node, "BackColor", item_data, 2)
    else:
        add_text_color(node, item_data)
        add_back_color(node, item_data)
    add_border_color(node, item_data)
    add_font(node, item_data)
    add_geometry(node, item_data, element_index)
    add_panel_serialization_profile(node, public_type, item_data)
    add_command_bar_serialization_profile(node, public_type, item_data)
    add_picture_decoration_serialization_profile(node, public_type, item_data)
    if public_type == "Image":
        add_picture(node, item_data, str(item.get("name", "Picture")), asset_root)
        add_picture_decoration_properties(node, item_data)
    action = action_binding(item_data) if public_type in {"Button", "Label", "ChoiceField"} else {}
    if action:
        action_node = ET.SubElement(node, "Action")
        for key, value in action.items():
            action_node.set(key, value)
    add_control_events(node, public_type, item_data)

    page_names = data.get(f"{raw_key}/-pages-", [])
    parsed_pages = panel_pages_from_raw(item_data.get("raw") if isinstance(item_data, dict) else None)
    page_descriptors = (
        parsed_pages
        if parsed_pages
        else [{"name": str(page_name), "title": page_title(data.get(f"{raw_key}/{page_name}"))} for page_name in page_names]
    )
    if page_descriptors:
        pages = ET.SubElement(node, "Pages")
        placed_child_keys: set[str] = set()

        def child_key_for_page(child: dict) -> str:
            return str(child.get("rawKey") or f"{raw_key}/{child.get('name', '')}")

        def child_belongs_to_page(child: dict, page_index: int, page_name: object, page_path: str) -> bool:
            geometry_page_index = child_page_index(data, raw_key, child)
            if geometry_page_index is not None:
                return geometry_page_index == page_index
            return str(child.get("page", "")) == str(page_name) or str(child.get("page", "")) == page_path

        for page_index, page_descriptor in enumerate(page_descriptors):
            page_name = page_descriptor["name"]
            page_path = f"{raw_key}/{page_name}"
            page = ET.SubElement(pages, "Page")
            page.set("name", str(page_name))
            if page_descriptor.get("styleMode") is not None:
                page.set("styleMode", str(page_descriptor["styleMode"]))
            title = page_descriptor.get("title") or page_title(data.get(page_path))
            if title:
                add_multilang_text(page, "Title", title)
            page_items = [
                child
                for child in children
                if child_belongs_to_page(child, page_index, page_name, page_path)
            ]
            page_items_node = page
            for child in page_items:
                child_key = child_key_for_page(child)
                placed_child_keys.add(child_key)
                add_semantic_item(page_items_node, child, data, child_key, element_index, asset_root)
        loose_children = [
            child
            for child in children
            if child_key_for_page(child) not in placed_child_keys
        ]
        if loose_children:
            for child in loose_children:
                child_key = child_key_for_page(child)
                add_semantic_item(node, child, data, child_key, element_index, asset_root)
    elif children:
        for child in children:
            child_key = str(child.get("rawKey") or f"{raw_key}/{child.get('name', '')}")
            add_semantic_item(node, child, data, child_key, element_index, asset_root)


DATA_BOUND_CONTROL_TYPES = {
    "InputField",
    "CheckBox",
    "Table",
    "ChoiceField",
    "SpreadsheetDocumentField",
    "RadioButton",
    "Chart",
    "PivotChart",
    "GeographicalSchemaField",
    "GraphicalSchemaField",
    "ListBox",
    "HTMLDocumentField",
    "ProgressBar",
    "TrackBar",
    "CalendarField",
    "PeriodChooser",
    "TextDocumentField",
    "GanttChart",
    "Dendrogram",
}


def add_data_path(parent: ET.Element, item: dict, item_data: object) -> None:
    if str(item.get("type", "")) not in DATA_BOUND_CONTROL_TYPES:
        return
    if not isinstance(item_data, dict):
        return
    raw = item_data.get("raw")
    if not isinstance(raw, list):
        return
    metadata = control_metadata_record(raw)
    if metadata is None:
        return
    if len(metadata) < 2:
        return
    data_path = clean_token(metadata[1])
    if not data_path:
        return
    set_text(parent, "DataPath", data_path)


PANEL_PROFILE_DIMENSION_NAMES = {
    "0": "top",
    "1": "bottom",
    "2": "left",
    "3": "right",
}


def add_panel_serialization_profile(parent: ET.Element, public_type: str, item_data: object) -> None:
    if public_type != "Panel" or not isinstance(item_data, dict):
        return
    raw = item_data.get("raw")
    if not isinstance(raw, list) or len(raw) <= 2 or not isinstance(raw[2], list):
        return
    info = raw[2][1] if len(raw[2]) > 1 and isinstance(raw[2][1], list) else None
    if not isinstance(info, list) or len(info) < 3 or clean_token(info[1]) != "26":
        return
    dependencies, cursor = panel_dependency_groups_from_info(info)
    page_layouts = panel_page_layouts_from_info(info, cursor)
    page_capacity = len(page_layouts)
    if not dependencies and not page_layouts:
        return
    profile = ET.SubElement(parent, "SerializationProfile")
    if page_capacity:
        profile.set("pageCapacity", str(page_capacity))
    for order, records in enumerate(dependencies, start=1):
        group = ET.SubElement(profile, "DependencyGroup")
        group.set("order", str(order))
        for record in records:
            dependency = ET.SubElement(group, "Dependency")
            dependency.set("targetId", clean_token(record[1]))
            dimension = clean_token(record[2])
            dependency.set("dimension", PANEL_PROFILE_DIMENSION_NAMES.get(dimension, f"dimension{dimension}"))
    for layout in page_layouts:
        page = ET.SubElement(profile, "PageLayout")
        for key, value in layout.items():
            page.set(key, value)


def add_command_bar_serialization_profile(parent: ET.Element, public_type: str, item_data: object) -> None:
    if public_type != "CommandBar" or not isinstance(item_data, dict):
        return
    raw = item_data.get("raw")
    if not isinstance(raw, list) or len(raw) <= 2 or not isinstance(raw[2], list):
        return
    info = raw[2][1] if len(raw[2]) > 1 and isinstance(raw[2][1], list) else None
    if not isinstance(info, list) or len(info) <= 10:
        return
    if len(info) > 3:
        autofill_flag = clean_token(info[3])
        if autofill_flag in {"0", "1"}:
            set_text(parent, "Autofill", "true" if autofill_flag == "1" else "false")
    items = info[7] if len(info) > 7 and isinstance(info[7], list) else None
    if not isinstance(items, list) or len(items) < 2:
        return
    profile = ET.SubElement(parent, "SerializationProfile")
    graph = ET.SubElement(profile, "ActionGraph")
    graph.set("rootUuid", clean_token(items[1]))
    if len(items) > 2:
        graph.set("rootKind", clean_token(items[2]))
    if len(info) > 10:
        graph.set("profileUuid", clean_token(info[10]))
    for source_index, attr_name in (
        (3, "actionPlacement"),
        (4, "actionAlignment"),
        (5, "commandSource"),
        (11, "actionProfileState"),
        (12, "actionProfileFlag1"),
        (13, "actionProfileFlag2"),
    ):
        if len(info) > source_index:
            graph.set(attr_name, clean_token(info[source_index]))
    base = info[0] if info and isinstance(info[0], list) else None
    if isinstance(base, list):
        presentation = base[11] if len(base) > 11 and isinstance(base[11], list) else None
        if isinstance(presentation, list):
            if len(presentation) > 3:
                graph.set("presentationScope", clean_token(presentation[3]))
            if len(presentation) > 4:
                graph.set("presentationScopeEnabled", clean_token(presentation[4]))
            if len(presentation) > 6:
                graph.set("presentationScopeUuid", clean_token(presentation[6]))
        for source_index, attr_name in (
            (16, "buttonPanelMode"),
            (17, "buttonPanelState"),
            (18, "buttonPanelVisible"),
            (19, "buttonPanelDefaultMode"),
        ):
            if len(base) > source_index:
                graph.set(attr_name, clean_token(base[source_index]))
    metadata = raw[4] if len(raw) > 4 and isinstance(raw[4], list) else None
    if isinstance(metadata, list) and len(metadata) > 2:
        graph.set("metadataScope", clean_token(metadata[2]))
    branch = items[9] if len(items) > 9 and isinstance(items[9], list) else items[6] if len(items) > 6 and isinstance(items[6], list) else None
    if isinstance(branch, list):
        if len(branch) > 1:
            graph.set("branchUuid", clean_token(branch[1]))
        if len(branch) > 3:
            graph.set("branchKind", clean_token(branch[3]))
        if len(branch) > 4:
            graph.set("branchMode", clean_token(branch[4]))
    action = items[7] if len(items) > 7 and isinstance(items[7], list) else None
    if isinstance(action, list):
        if len(action) > 1:
            graph.set("actionUuid", clean_token(action[1]))
        if len(action) > 3:
            graph.set("actionTargetUuid", clean_token(action[3]))
        if len(action) > 6:
            graph.set("actionMode", clean_token(action[6]))
    if len(items) > 9 and isinstance(items[9], list):
        children = items[9]
        if len(children) > 5:
            graph.set("defaultActionUuid", clean_token(children[5]))
    if len(items) > 6 and isinstance(items[6], list) and len(items[6]) > 1:
        graph.set("closeUuid", clean_token(items[6][1]))
    if len(items) > 5 and isinstance(items[5], list) and len(items[5]) > 1:
        graph.set("separatorUuid", clean_token(items[5][1]))
    if not graph.attrib:
        parent.remove(profile)
    add_command_bar_buttons(parent, items)


def add_picture_decoration_serialization_profile(parent: ET.Element, public_type: str, item_data: object) -> None:
    if public_type != "Image":
        return
    if not isinstance(item_data, dict):
        return
    raw = item_data.get("raw")
    if not isinstance(raw, list) or len(raw) <= 2 or not isinstance(raw[2], list):
        return
    info = raw[2][1] if len(raw[2]) > 1 and isinstance(raw[2][1], list) else None
    if not isinstance(info, list) or not info:
        return
    base = info[0] if isinstance(info[0], list) else None
    if base is None or len(base) <= 19:
        return
    profile = ET.SubElement(parent, "SerializationProfile")
    if len(info) > 2:
        profile.set("displayMode", clean_token(info[2]))
    if len(info) > 3:
        profile.set("displayState", clean_token(info[3]))
    picture_style = info[4] if len(info) > 4 and isinstance(info[4], list) else None
    if isinstance(picture_style, list) and len(picture_style) > 1:
        profile.set("pictureStyleMode", clean_token(picture_style[1]))
    style = ET.SubElement(profile, "StyleProfile")
    style.set("mode", clean_token(base[16]))
    style.set("state", clean_token(base[17]))
    style.set("visible", clean_token(base[18]))
    style.set("defaultMode", clean_token(base[19]))


def add_command_bar_buttons(parent: ET.Element, items: list[object]) -> None:
    if len(items) < 5 or clean_token(items[0]) != "5":
        return
    action_count = safe_int_token(items[4])
    if action_count < 0:
        return
    actions_start = 5
    actions_end = actions_start + action_count
    if len(items) < actions_end + 1:
        return
    group_count = safe_int_token(items[actions_end])
    if group_count < 0:
        return
    groups_start = actions_end + 1
    groups = [group for group in items[groups_start : groups_start + group_count] if isinstance(group, list)]
    if not action_count and not groups:
        return
    buttons = ET.SubElement(parent, "Buttons")
    buttons.set("rootUuid", clean_token(items[1]))
    buttons.set("rootKind", clean_token(items[2]))
    buttons.set("rootFlag", clean_token(items[3]))
    actions_node = ET.SubElement(buttons, "Actions")
    action_std_commands: dict[str, str] = {}
    for order, action in enumerate(items[actions_start:actions_end], start=1):
        if not isinstance(action, list) or len(action) < 6 or clean_token(action[0]) not in {"6", "7", "8"}:
            continue
        action_node = ET.SubElement(actions_node, "Action")
        action_node.set("order", str(order))
        if clean_token(action[0]) != "8":
            action_node.set("recordKind", clean_token(action[0]))
        action_uuid = clean_token(action[1])
        action_node.set("uuid", action_uuid)
        action_node.set("enabled", clean_token(action[2]))
        action_node.set("eventUuid", clean_token(action[3]))
        if (
            clean_token(action[3]).lower() == STANDARD_COMMAND_EVENT_UUID
            and isinstance(action[4], list)
            and len(action[4]) > 3
        ):
            std_name = STANDARD_COMMANDBAR_NAME_BY_ID.get(clean_token(action[4][3]))
            if std_name:
                action_node.set("standardCommand", std_name)
                if action_uuid:
                    action_std_commands[action_uuid] = std_name
        handler, title = command_bar_action_handler_and_title(action[4])
        if handler:
            action_node.set("handler", handler)
        if title:
            action_node.set("title", title)
        action_node.set("kind", command_bar_value_to_attr(action[4]))
        for index, value in enumerate(action[5:], start=5):
            action_node.set(f"field{index}", command_bar_value_to_attr(value))
    groups_node = ET.SubElement(buttons, "Groups")
    for order, group in enumerate(groups, start=1):
        if len(group) < 6 or clean_token(group[0]) != "5":
            continue
        group_node = ET.SubElement(groups_node, "Group")
        group_node.set("order", str(order))
        group_node.set("uuid", clean_token(group[1]))
        group_node.set("kind", clean_token(group[2]))
        group_node.set("mode", clean_token(group[3]))
        button_count = safe_int_token(group[4])
        group_node.set("buttonCount", str(max(button_count, 0)))
        cursor = 5
        for button_order in range(max(button_count, 0)):
            if cursor + 1 >= len(group):
                break
            action_uuid = clean_token(group[cursor])
            descriptor = group[cursor + 1] if isinstance(group[cursor + 1], list) else []
            cursor += 2
            button_node = ET.SubElement(group_node, "Button")
            button_node.set("order", str(button_order + 1))
            button_node.set("actionUuid", action_uuid)
            if action_uuid in action_std_commands:
                button_node.set("standardCommand", action_std_commands[action_uuid])
            if isinstance(descriptor, list):
                add_command_bar_button_descriptor(button_node, descriptor)
        if cursor < len(group):
            placement = ET.SubElement(group_node, "Placement")
            placement.set("value", command_bar_value_to_attr(group[cursor]))


def add_command_bar_button_descriptor(button_node: ET.Element, descriptor: list[object]) -> None:
    if len(descriptor) < 16:
        if len(descriptor) >= 2 and clean_token(descriptor[1]):
            button_node.set("name", clean_token(descriptor[1]))
        elif button_node.get("order"):
            button_node.set("name", f"Button{button_node.get('order')}")
        button_node.set("descriptor", command_bar_value_to_attr(descriptor))
        return
    button_node.set("name", clean_token(descriptor[1]))
    button_node.set("state", clean_token(descriptor[2]))
    button_node.set("visible", clean_token(descriptor[3]))
    title = localized_title_from_record(descriptor[4])
    if title:
        add_multilang_text(button_node, "Title", title)
    button_node.set("hasAction", clean_token(descriptor[5]))
    button_node.set("ownerUuid", clean_token(descriptor[6]))
    button_node.set("position", clean_token(descriptor[7]))
    button_node.set("style", clean_token(descriptor[8]))
    button_node.set("kind", clean_token(descriptor[9]))
    button_node.set("groupMode", clean_token(descriptor[10]))
    button_node.set("enabled", clean_token(descriptor[11]))
    button_node.set("checked", clean_token(descriptor[12]))
    button_node.set("showText", clean_token(descriptor[13]))
    button_node.set("shortcut", clean_token(descriptor[14]))
    button_node.set("default", clean_token(descriptor[15]))


def command_bar_action_handler_and_title(value: object) -> tuple[str, str]:
    if not isinstance(value, list) or len(value) < 3:
        return "", ""
    handler = clean_token(value[1]) if clean_token(value[0]) in {"1", "3"} else ""
    title = localized_title_from_record(value[2]) if isinstance(value[2], list) else ""
    return handler, title


def localized_title_from_record(value: object) -> str:
    if (
        isinstance(value, list)
        and len(value) >= 3
        and clean_token(value[0]) == "1"
        and isinstance(value[2], list)
        and len(value[2]) >= 2
    ):
        return clean_token(value[2][1])
    return ""


def command_bar_value_to_attr(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"))


def safe_int_token(value: object) -> int:
    try:
        return int(clean_token(value))
    except (TypeError, ValueError):
        return -1


def six_dependency_groups(info: list) -> tuple[list, int] | None:
    """Skip empty groups. The first empty group does not end the list."""
    cursor = 2
    groups = []
    for _ in range(6):
        if cursor >= len(info) or not isinstance(info[cursor], str) or not info[cursor].isdigit():
            return None
        count = int(info[cursor])
        cursor += 1
        records = info[cursor:cursor + count]
        if len(records) != count or any(not isinstance(r, list) or len(r) != 3 or r[0] != "0" for r in records):
            return None
        groups.append(records)
        cursor += count
    if cursor < len(info) and isinstance(info[cursor], list) and len(info[cursor]) >= 5:
        return groups, cursor
    return None


def panel_dependency_groups_from_info(info: list[object]) -> tuple[list[list[list[object]]], int]:
    if parsed := six_dependency_groups(info):
        return parsed
    groups: list[list[list[object]]] = []
    cursor = 2
    while cursor < len(info):
        try:
            count = int(clean_token(info[cursor]))
        except ValueError:
            break
        cursor += 1
        if count == 0:
            if cursor < len(info) and clean_token(info[cursor]) == "0":
                cursor += 1
            break
        records: list[list[object]] = []
        for _index in range(count):
            if cursor >= len(info) or not isinstance(info[cursor], list):
                return groups, cursor
            record = info[cursor]
            if len(record) >= 3:
                records.append(record)
            cursor += 1
        groups.append(records)
    return groups, cursor


def panel_page_layouts_from_info(info: list[object], cursor: int) -> list[dict[str, str]]:
    while cursor < len(info) and not (isinstance(info[cursor], list) and len(info[cursor]) >= 5 and clean_token(info[cursor][0]) in {"8", "10"}):
        cursor += 1
    if cursor >= len(info):
        return []
    cursor += 1
    while cursor < len(info) and not (isinstance(info[cursor], list) and clean_token(info[cursor][0]) == "1"):
        cursor += 1
    if cursor + 4 >= len(info):
        return []
    cursor += 4
    try:
        record_count = int(clean_token(info[cursor]))
    except ValueError:
        return []
    cursor += 1
    records = info[cursor : cursor + record_count]
    if record_count <= 0 or len(records) != record_count:
        return []
    layouts: list[dict[str, str]] = []
    for offset in range(0, len(records), 4):
        chunk = records[offset : offset + 4]
        if len(chunk) != 4 or not all(isinstance(record, list) and len(record) >= 9 for record in chunk):
            break
        page_index = clean_token(chunk[0][5])
        layouts.append(
            {
                "page": page_index,
                "left": clean_token(chunk[0][1]),
                "top": clean_token(chunk[1][1]),
                "width": clean_token(chunk[2][1]),
                "height": clean_token(chunk[3][1]),
                "horizontalMode": clean_token(chunk[2][7]),
                "verticalMode": clean_token(chunk[3][7]),
            }
        )
    return layouts


def add_first_in_group(parent: ET.Element, item: dict, item_data: object) -> None:
    if str(item.get("type", "")) != "RadioButton":
        return
    if not isinstance(item_data, dict):
        return
    raw = item_data.get("raw")
    if not isinstance(raw, list):
        return
    metadata = control_metadata_record(raw)
    if metadata is None or len(metadata) <= 5:
        return
    if clean_token(metadata[5]) == "1":
        set_text(parent, "FirstInGroup", "true")


def add_default_action(parent: ET.Element, control_type: str, item_data: object) -> None:
    if control_type not in {"Label", "Button"}:
        return
    if not isinstance(item_data, dict):
        return
    metadata = control_metadata_record(item_data.get("raw"))
    if metadata is None:
        return
    if control_type == "Label" and len(metadata) > 4 and clean_token(metadata[4]) == "1":
        set_text(parent, "DefaultAction", "true")
    if control_type == "Button" and len(metadata) > 5 and clean_token(metadata[5]) == "1":
        set_text(parent, "DefaultAction", "true")


def add_visible(parent: ET.Element, item_data: object) -> None:
    base = base_info_from_item_data(item_data)
    if base is None or len(base) <= 1:
        return
    value = clean_token(base[1])
    if value == "0":
        set_text(parent, "Visible", "false")


def add_tooltip(parent: ET.Element, item_data: object) -> None:
    base = base_info_from_item_data(item_data)
    if base is None or len(base) <= 12:
        return
    tooltip = localized_text_from_record(base[12])
    if tooltip:
        add_multilang_text(parent, "ToolTip", tooltip)


def add_read_only(parent: ET.Element, item: dict, item_data: object) -> None:
    if str(item.get("type", "")) != "InputField":
        return
    input_info = input_field_info_record(item_data)
    if input_info is None or len(input_info) <= 13:
        return
    if clean_token(input_info[13]) == "1":
        set_text(parent, "ReadOnly", "true")


def add_input_field_properties(parent: ET.Element, item: dict, item_data: object) -> None:
    if str(item.get("type", "")) != "InputField":
        return
    if isinstance(item_data, dict):
        raw = item_data.get("raw")
        if isinstance(raw, list) and len(raw) > 2 and isinstance(raw[2], list):
            info = raw[2]
            if len(info) > 1 and isinstance(info[1], list) and info[1] and clean_token(info[1][0]) == "Pattern":
                pat = info[1][1] if len(info[1]) > 1 and isinstance(info[1][1], list) else []
                data_path = parent.findtext("DataPath") or ""
                if ("." in data_path and pat) or len(pat) > 1 or (pat and clean_token(pat[0]) == "#"):
                    add_type(parent, pat, {}, tag="ValueType")
    input_info = input_field_info_record(item_data)
    if input_info is None:
        return
    if len(input_info) > 3 and clean_token(input_info[3]) != "0":
        set_text(parent, "EditMode", clean_token(input_info[3]))
    if len(input_info) > 4 and clean_token(input_info[4]) != "1":
        set_text(parent, "ChoiceMode", clean_token(input_info[4]))
    if len(input_info) > 5 and clean_token(input_info[5]) == "1":
        set_text(parent, "PasswordMode", "true")
    if len(input_info) > 6 and clean_token(input_info[6]) == "1":
        set_text(parent, "ChoiceListButton", "true")
    if len(input_info) > 7 and clean_token(input_info[7]) == "1":
        set_text(parent, "ChoiceButton", "true")
    if len(input_info) > 8 and clean_token(input_info[8]) == "1":
        set_text(parent, "OpenButton", "true")
    if len(input_info) > 14 and clean_token(input_info[14]) not in {"", "0"}:
        set_text(parent, "MaxLength", clean_token(input_info[14]))
    if len(input_info) > 23 and clean_token(input_info[23]) == "0":
        set_text(parent, "ClearButton", "false")
    if len(input_info) > 26 and clean_token(input_info[26]) == "1":
        set_text(parent, "MultiLine", "true")
    if len(input_info) > 33:
        shortcut = shortcut_text_from_record(input_info[33])
        if shortcut:
            set_text(parent, "Shortcut", shortcut)
    if len(input_info) > 35 and clean_token(input_info[35]) == "1":
        set_text(parent, "AutoMarkIncomplete", "true")
    if len(input_info) > 36 and clean_token(input_info[36]) == "1":
        set_text(parent, "AutoSelectIncomplete", "true")
    if len(input_info) > 37 and clean_token(input_info[37]) != "0":
        set_text(parent, "IncompleteChoiceMode", clean_token(input_info[37]))
    if not isinstance(item_data, dict):
        return
    raw = item_data.get("raw")
    if not isinstance(raw, list) or len(raw) <= 2 or not isinstance(raw[2], list):
        return
    info = raw[2]
    if len(info) <= 3 or not isinstance(info[3], list) or len(info[3]) <= 1:
        return
    if info[3] == reference_input_record():
        set_text(parent, "DataBindingMode", "8585207b")
        return
    data_link = info[3][1]
    if isinstance(data_link, list) and data_link and clean_token(data_link[0]) == "763308b0-510d-4302-8689-9d9f2a562598":
        set_text(parent, "DataBindingMode", "763308b0")
        return
    if not isinstance(data_link, list) or len(data_link) <= 1 or not isinstance(data_link[1], list):
        return
    payload = data_link[1]
    if len(payload) > 3 and clean_token(payload[3]) != "0":
        set_text(parent, "DataBindingMode", clean_token(payload[3]))
    if len(payload) > 5 and clean_token(payload[5]) != "0":
        set_text(parent, "DataBindingFlag", clean_token(payload[5]))


def add_choice_field_properties(parent: ET.Element, item: dict, item_data: object) -> None:
    if str(item.get("type", "")) != "ChoiceField":
        return
    choice_info = choice_field_info_record(item_data)
    if choice_info is None:
        return
    if len(choice_info) > 4 and clean_token(choice_info[4]) == "0":
        set_text(parent, "AutoMarkIncomplete", "false")
    if len(choice_info) > 12 and clean_token(choice_info[12]) == "1":
        set_text(parent, "ReadOnly", "true")
    if len(choice_info) > 23 and clean_token(choice_info[23]) == "0":
        set_text(parent, "ChoiceButton", "false")
    if len(choice_info) > 24 and clean_token(choice_info[24]) == "0":
        set_text(parent, "ClearButton", "false")
    if len(choice_info) > 25 and clean_token(choice_info[25]) == "1":
        set_text(parent, "OpenButton", "true")
    if len(choice_info) > 26:
        add_choice_list(parent, choice_info[26])


def choice_field_info_record(item_data: object) -> list[object] | None:
    if not isinstance(item_data, dict):
        return None
    raw = item_data.get("raw")
    if not isinstance(raw, list) or len(raw) <= 2 or not isinstance(raw[2], list):
        return None
    info = raw[2]
    if not info or clean_token(info[0]) != "2" or len(info) <= 1 or not isinstance(info[1], list):
        return None
    return info[1]


def add_choice_list(parent: ET.Element, value: object) -> None:
    if not isinstance(value, list) or len(value) < 4 or clean_token(value[0]) != "9":
        return
    table = value[2]
    if not isinstance(table, list) or len(table) < 9 or clean_token(table[0]) != "2":
        return
    rows = table[6]
    if not isinstance(rows, list) or len(rows) < 2 or clean_token(rows[0]) != "1":
        return
    choice_list = ET.SubElement(parent, "ChoiceList")
    choice_list.set("currentIndex", clean_token(table[7]))
    choice_list.set("selectionIndex", clean_token(table[8]))
    try:
        declared_count = int(clean_token(rows[1]))
    except ValueError:
        declared_count = max(len(rows) - 2, 0)
    for row in rows[2 : 2 + declared_count]:
        parsed = choice_list_item(row)
        if parsed is None:
            continue
        item = ET.SubElement(choice_list, "Item")
        item.set("index", parsed["index"])
        item.set("valueType", parsed["valueType"])
        item.set("value", parsed["value"])
        item.set("presentationType", parsed["presentationType"])
        add_multilang_text(item, "Presentation", parsed["presentation"])
    if not list(choice_list):
        parent.remove(choice_list)


def choice_list_item(row: object) -> dict[str, str] | None:
    if not isinstance(row, list) or len(row) < 6 or clean_token(row[0]) != "2":
        return None
    value = row[3]
    presentation = row[4]
    if not isinstance(value, list) or len(value) < 2:
        return None
    if not isinstance(presentation, list) or len(presentation) < 3:
        return None
    return {
        "index": clean_token(row[1]),
        "valueType": clean_token(value[0]),
        "value": clean_token(value[1]),
        "presentationType": clean_token(presentation[1]),
        "presentation": choice_list_presentation_text(presentation[2]),
    }


def choice_list_presentation_text(value: object) -> str:
    if (
        isinstance(value, list)
        and len(value) >= 3
        and clean_token(value[0]) == "1"
        and clean_token(value[1]) == "ru"
    ):
        return clean_token(value[2])
    return localized_text_from_record(value)


SCROLLBAR_NAME_BY_CODE = {"0": "none", "1": "always", "2": "auto"}
INPUT_ROWS_NAME_BY_CODE = {"0": "atEnd", "1": "atBottom", "2": "afterCurrent"}
SELECTION_MODE_NAME_BY_CODE = {"0": "single", "1": "multiple"}


def add_table_view_properties(parent: ET.Element, item: dict, item_data: object) -> None:
    if str(item.get("type", "")) != "Table":
        return
    if isinstance(item_data, dict):
        raw = item_data.get("raw")
        if isinstance(raw, list) and len(raw) > 2 and isinstance(raw[2], list):
            info = raw[2]
            if len(info) > 1 and isinstance(info[1], list) and info[1] and clean_token(info[1][0]) == "Pattern":
                pat = info[1][1] if len(info[1]) > 1 and isinstance(info[1][1], list) else []
                add_type(parent, pat, {}, tag="ValueType")
            if len(info) > 3 and isinstance(info[3], list) and info[3]:
                ds = info[3]
                ds_guid = clean_token(ds[0])
                if ds_guid and ds_guid != "00000000-0000-0000-0000-000000000000":
                    ds_node = ET.SubElement(parent, "DataSource")
                    ds_node.set("guid", ds_guid)
                    ds_node.set("raw", json.dumps(ds[1:], ensure_ascii=False))
    view = table_view_from_item_data(item_data)
    if view is None:
        return
    raw_vp = clean_token(view[1]) if len(view) > 1 else ""
    if raw_vp and raw_vp != str(DEFAULT_TABLE_VIEW_PROFILE):
        set_text(parent, "ViewProfile", raw_vp)
    if raw_vp.isdigit():
        vp_int = int(raw_vp)
        default_table_flags = {
            "Header": True,
            "Footer": False,
            "VerticalLines": True,
            "HorizontalLines": True,
            "AlternateRowColors": False,
            "AllowDragStart": False,
            "AutoInsertNewRow": False,
            "AllowDrag": False,
            "AllowColumnSetup": True,
            "AllowChangeColumnOrder": True,
        }
        for bit, tag, inverted in TABLE_VIEW_PROFILE_BITS:
            if tag == "ReadOnly":
                continue
            bit_set = bool(vp_int & (1 << bit))
            enabled = (not bit_set) if inverted else bit_set
            if enabled != default_table_flags.get(tag):
                set_text(parent, tag, "true" if enabled else "false")
    if len(view) > 9 and clean_token(view[9]) != "2":
        code = clean_token(view[9])
        set_text(parent, "HorizontalScrollBar", SCROLLBAR_NAME_BY_CODE.get(code, code))
    if len(view) > 10 and clean_token(view[10]) != "2":
        code = clean_token(view[10])
        set_text(parent, "VerticalScrollBar", SCROLLBAR_NAME_BY_CODE.get(code, code))
    if len(view) > 13 and clean_token(view[13]) != "0":
        code = clean_token(view[13])
        set_text(parent, "InputRowsMode", INPUT_ROWS_NAME_BY_CODE.get(code, code))
    if len(view) > 14 and clean_token(view[14]) == "1":
        set_text(parent, "ReadOnly", "true")
    if len(view) > 15 and clean_token(view[15]) != "0":
        code = clean_token(view[15])
        set_text(parent, "SelectionMode", SELECTION_MODE_NAME_BY_CODE.get(code, code))
    if clean_token(view[0]) == "12":
        if len(view) > 20 and clean_token(view[20]) != "0":
            set_text(parent, "RowsCount", clean_token(view[20]))
        if len(view) > 21 and clean_token(view[21]) != "0":
            set_text(parent, "ColumnsCount", clean_token(view[21]))
    else:
        if len(view) > 20 and clean_token(view[20]) != "0":
            set_text(parent, "LeftFixedColumns", clean_token(view[20]))
        if len(view) > 21 and clean_token(view[21]) != "0":
            set_text(parent, "RightFixedColumns", clean_token(view[21]))
    if len(view) > 22 and clean_token(view[22]) == "0":
        set_text(parent, "AllowChangeRows", "false")
    if len(view) > 35 and clean_token(view[35]) != "1":
        set_text(parent, "ViewSetupMode", clean_token(view[35]))
    if len(view) > 6 and not is_default_color_record(view[6]):
        add_color_node_from_record(parent, "FieldBackColor", view[6])


def add_table_columns(parent: ET.Element, item: dict, item_data: object, asset_root: Path) -> None:
    if str(item.get("type", "")) != "Table":
        return
    columns = table_columns_from_item_data(item_data)
    if not columns:
        return
    columns_node = ET.SubElement(parent, "Columns")
    for column in columns:
        column_node = ET.SubElement(columns_node, "Column")
        column_node.set("name", column["name"])
        column_node.set("order", column["order"])
        if column.get("uuid"):
            column_node.set("uuid", column["uuid"])
        if column.get("record_kind") and column["record_kind"] != "8":
            column_node.set("recordKind", column["record_kind"])
        if column.get("column_guid") and column["column_guid"] != "737535a4-21e6-4971-8513-3e3173a9fedd":
            column_node.set("columnGuid", column["column_guid"])
        add_multilang_text(column_node, "Title", column["title"])
        if column["data_path"]:
            set_text(column_node, "DataPath", column["data_path"])
        set_text(column_node, "Width", column["width"])
        if column["style"] != "12590592":
            set_text(column_node, "Style", column["style"])
        if column["text_color"]:
            add_color_node_from_record(column_node, "TextColor", column["text_color"])
        if column["visible"] == "0":
            set_text(column_node, "Visible", "false")
        if column["read_only"] == "1":
            set_text(column_node, "ReadOnly", "true")
        if column["location"] != "0":
            set_text(column_node, "Location", column["location"])
        if column["column_kind"] != "0":
            set_text(column_node, "ColumnKind", column["column_kind"])
        set_text(column_node, "CheckMode", column["check_mode"])
        if column["output_mode"] != "0":
            set_text(column_node, "OutputMode", column["output_mode"])
        set_text(column_node, "DataPathMode", column["data_path_mode"])
        set_text(column_node, "PresentationIndex", column["presentation_index"])
        if column["editor_control"] and column["editor_control"] not in {"InputField"}:
            set_text(column_node, "EditorControl", column["editor_control"])
        if column["use_picture"] == "1":
            set_text(column_node, "UsePicture", "true")
        if column["format"]:
            add_multilang_text(column_node, "Format", column["format"])
        if column["font"]:
            add_font_node_from_record(column_node, column["font"])
        if column["picture"]:
            add_picture_node_from_payload(column_node, column["picture"], f"{item.get('name', 'Table')}/{column['name']}", asset_root)
        add_type(column_node, column["pattern"], {})
        if column["value_descriptor"]:
            descriptor = ET.SubElement(column_node, "ValueDescriptor")
            descriptor.set("encoding", "base64")
            descriptor.text = column["value_descriptor"]
            if column["editor_control"] in ("", "InputField"):
                decoded = decode_column_input(descriptor.text)
                if decoded is not None:
                    stream, _ = decoded
                    for tag, slot in COLUMN_INPUT_FLAGS.items():
                        set_text(column_node, tag, "true" if stream[2][0][slot] == "1" else "false")
                    add_control_events(column_node, "InputField", {"raw": stream[4]})


def unwrap_table_column(record: object) -> tuple[str, str, str, str, list[object]] | None:
    """Return ``(column_guid, record_kind, col_uuid, data_path, body)`` for nested or direct column wrappers."""

    if not isinstance(record, list) or len(record) < 2 or not isinstance(record[1], list):
        return None
    column_guid = clean_token(record[0])
    wrapper = record[1]
    if len(wrapper) <= 1 or not isinstance(wrapper[1], list):
        return None
    record_kind = clean_token(wrapper[0])
    # Direct wrapper: ['8', body, ref1, ref2, ref3] where wrapper[1] is already the column body.
    if len(wrapper[1]) > 35 and wrapper[1] and isinstance(wrapper[1][0], str) and clean_token(wrapper[1][0]).isdigit():
        body = wrapper[1]
        col_uuid = ""
        if len(wrapper) > 2 and isinstance(wrapper[2], list) and len(wrapper[2]) >= 2 and clean_token(wrapper[2][0]) == "0":
            col_uuid = clean_token(wrapper[2][1])
        return column_guid, record_kind, col_uuid, "", body
    # Nested wrapper: ['4'|'1'|'8', ['8', body, ...], ...]
    inner = wrapper[1]
    if len(inner) <= 1 or not isinstance(inner[1], list) or len(inner[1]) <= 35:
        return None
    body = inner[1]
    col_uuid = ""
    data_path = ""
    if len(inner) > 2 and isinstance(inner[2], list) and len(inner[2]) >= 2 and clean_token(inner[2][0]) == "0":
        col_uuid = clean_token(inner[2][1])
    if len(wrapper) > 2 and not isinstance(wrapper[2], list):
        data_path = clean_token(wrapper[2])
        if data_path == "0" and record_kind == "1":
            data_path = ""
    return column_guid, record_kind, col_uuid, data_path, body


def table_columns_from_item_data(item_data: object) -> list[dict[str, object]]:
    view = table_view_from_item_data(item_data)
    if not isinstance(view, list) or len(view) <= 23 or not isinstance(view[23], list):
        return []
    result: list[dict[str, object]] = []
    for column in view[23][1:]:
        unwrapped = unwrap_table_column(column)
        if unwrapped is None:
            continue
        column_guid, record_kind, col_uuid, data_path, body = unwrapped
        title = first_localized_text(body[1]) if len(body) > 1 else ""
        width = clean_token(body[4]) if len(body) > 4 else "1e2"
        order = clean_token(body[5]) if len(body) > 5 else str(len(result))
        style = clean_token(body[9]) if len(body) > 9 else "12590592"
        text_color = body[17] if len(body) > 17 and isinstance(body[17], list) and not is_default_color_record(body[17]) else []
        visible = clean_token(body[25]) if len(body) > 25 else "1"
        read_only = "1" if int(style) & 2 else "0"
        style = column_style_with_read_only(style, "0")
        location = clean_token(body[26]) if len(body) > 26 else "0"
        column_kind = clean_token(body[27]) if len(body) > 27 else "0"
        check_mode = clean_token(body[28]) if len(body) > 28 else "4"
        output_mode = clean_token(body[29]) if len(body) > 29 else "0"
        name = clean_token(body[30]) if len(body) > 30 else title
        if not data_path and record_kind == "1" and name:
            data_path = name
        presentation_index = clean_token(body[32]) if len(body) > 32 else "15"
        use_picture = clean_token(body[33]) if len(body) > 33 else "0"
        format_text = localized_text_from_record(body[34]) if len(body) > 34 else ""
        pattern_record = body[35]
        pattern: list[object] = []
        if isinstance(pattern_record, list):
            for item in pattern_record[1:]:
                if isinstance(item, list):
                    pattern.extend(item)
        data_path_mode = clean_token(body[37]) if len(body) > 37 else "1"
        raw_editor_type = ORDINARY_CONTROL_CLASS_BY_GUID.get(clean_token(body[38]).lower(), "") if len(body) > 38 else ""
        editor_descriptor = control_descriptor(raw_editor_type) if raw_editor_type else None
        editor_control = editor_descriptor.xml_tag if editor_descriptor is not None else raw_editor_type
        font = body[22] if len(body) > 22 and isinstance(body[22], list) and body[22] != ["8", "3", "0", "1", "100"] else []
        picture = find_base64_payload(body[11]) if len(body) > 11 else ""
        value_descriptor = ""
        if len(body) > 39 and isinstance(body[39], list) and body[39] and isinstance(body[39][0], list) and body[39][0]:
            payload = clean_token(body[39][0][0])
            if payload.startswith("#base64:"):
                value_descriptor = "".join(payload.removeprefix("#base64:").split())
        if not title and name:
            title = name
        if title or name:
            result.append(
                {
                    "name": name or title,
                    "title": title,
                    "data_path": data_path,
                    "uuid": col_uuid,
                    "record_kind": record_kind,
                    "column_guid": column_guid,
                    "width": width,
                    "order": order,
                    "style": style,
                    "text_color": text_color,
                    "visible": visible,
                    "read_only": read_only,
                    "location": location,
                    "column_kind": column_kind,
                    "check_mode": check_mode,
                    "output_mode": output_mode,
                    "presentation_index": presentation_index,
                    "use_picture": use_picture,
                    "format": format_text,
                    "data_path_mode": data_path_mode,
                    "editor_control": editor_control,
                    "font": font,
                    "picture": picture,
                    "pattern": pattern,
                    "value_descriptor": value_descriptor,
                }
            )
    return result


def table_view_from_item_data(item_data: object) -> list[object] | None:
    if not isinstance(item_data, dict):
        return None
    raw = item_data.get("raw")
    if not isinstance(raw, list) or len(raw) <= 2 or not isinstance(raw[2], list):
        return None
    info = raw[2]
    if len(info) <= 2 or not isinstance(info[2], list) or len(info[2]) <= 1:
        return None
    view = info[2][1]
    return view if isinstance(view, list) else None


def add_pivot_chart_properties(parent: ET.Element, item: dict, item_data: object) -> None:
    if str(item.get("type", "")) != "PivotChart":
        return
    presentation = pivot_chart_presentation_record(item_data)
    if presentation is None or len(presentation) <= 4:
        return
    kind = clean_token(presentation[4])
    if kind:
        set_text(parent, "PivotChartKind", kind)
    add_pivot_chart_fields(parent, presentation)
    add_pivot_chart_source_data(parent, presentation)


def add_chart_properties(parent: ET.Element, item: dict, item_data: object) -> None:
    if str(item.get("type", "")) != "Chart":
        return
    if not isinstance(item_data, dict):
        return
    raw = item_data.get("raw")
    if not isinstance(raw, list) or len(raw) <= 3 or not isinstance(raw[3], list):
        return
    presentation = raw[3]
    if len(presentation) > 20:
        set_text(parent, "ChartKind", clean_token(presentation[20]))


def pivot_chart_presentation_record(item_data: object) -> list[object] | None:
    if not isinstance(item_data, dict):
        return None
    raw = item_data.get("raw")
    if not isinstance(raw, list) or len(raw) <= 2 or not isinstance(raw[2], list):
        return None
    info = raw[2]
    if len(info) <= 1 or not isinstance(info[1], list):
        return None
    body = info[1]
    if len(body) <= 2 or not isinstance(body[2], list):
        return None
    presentation = body[2]
    if presentation and str(presentation[0]) == "75":
        return presentation
    return None


def add_pivot_chart_fields(parent: ET.Element, presentation: list[object]) -> None:
    fields_node = ET.SubElement(parent, "Fields")
    added = 0
    added += add_pivot_chart_field_group(
        fields_node,
        presentation,
        role="dimension",
        count_index=1,
        start_index=2,
        title_offset=6,
        axis_offset=5,
        value_offset=10,
        color_offset=3,
        enabled_offset=7,
    )
    added += add_pivot_chart_field_group(
        fields_node,
        presentation,
        role="measure",
        count_index=61,
        start_index=62,
        title_offset=0,
        axis_offset=5,
        value_offset=2,
        color_offset=3,
        enabled_offset=1,
    )
    if added == 0:
        parent.remove(fields_node)


def add_pivot_chart_field_group(
    parent: ET.Element,
    presentation: list[object],
    *,
    role: str,
    count_index: int,
    start_index: int,
    title_offset: int,
    axis_offset: int,
    value_offset: int,
    color_offset: int,
    enabled_offset: int,
) -> int:
    if len(presentation) <= count_index:
        return 0
    try:
        count = int(clean_token(presentation[count_index]))
    except ValueError:
        return 0
    added = 0
    for order in range(count):
        offset = start_index + order * 11
        record = presentation[offset : offset + 11]
        if len(record) < 11:
            break
        title = localized_text_from_record(record[title_offset])
        if not title:
            continue
        node = ET.SubElement(parent, "Field")
        node.set("role", role)
        node.set("order", str(order))
        node.set("title", title)
        node.set("axis", clean_token(record[axis_offset]))
        node.set("value", clean_token(record[value_offset]))
        node.set("enabled", bool_text_from_record(record[enabled_offset], default=True))
        color = color_value_from_record(record[color_offset])
        if color:
            node.set("color", color)
        added += 1
    return added


def add_pivot_chart_source_data(parent: ET.Element, presentation: list[object]) -> None:
    source_node = ET.SubElement(parent, "SourceData")
    added = 0
    for index in range(len(presentation) - 2):
        value = presentation[index]
        unit = presentation[index + 1]
        label = presentation[index + 2]
        label_text = clean_token(label)
        if not (
            isinstance(value, list)
            and len(value) >= 2
            and isinstance(unit, list)
            and len(unit) == 1
            and isinstance(label, str)
            and "\n" in label_text
        ):
            continue
        point = ET.SubElement(source_node, "Point")
        point.set("valueType", clean_token(value[0]))
        point.set("value", clean_token(value[1]))
        point.set("unit", clean_token(unit[0]))
        point.text = label_text
        added += 1
    if added == 0:
        parent.remove(source_node)


def color_value_from_record(value: object) -> str:
    if isinstance(value, list) and len(value) >= 3 and isinstance(value[2], list) and value[2]:
        return clean_token(value[2][0])
    return ""


def bool_text_from_record(value: object, *, default: bool) -> str:
    text = clean_token(value)
    if text in {"0", "false"}:
        return "false"
    if text in {"1", "true"}:
        return "true"
    return "true" if default else "false"


def add_geographical_schema_properties(parent: ET.Element, item: dict, item_data: object) -> None:
    if str(item.get("type", "")) != "GeographicalSchemaField":
        return
    if not isinstance(item_data, dict):
        return
    raw = item_data.get("raw")
    if not isinstance(raw, list) or len(raw) <= 3:
        return
    info = raw[2]
    if isinstance(info, list) and len(info) > 15 and clean_token(info[0]) == "19":
        set_text(parent, "Output", clean_token(info[1]))
        set_text(parent, "Scale", clean_token(info[15]))
    settings = raw[3]
    if isinstance(settings, list) and len(settings) > 1 and clean_token(settings[0]) == "2":
        set_text(parent, "ScaleSupport", clean_token(settings[1]))


def add_picture_decoration_properties(parent: ET.Element, item_data: object) -> None:
    if not isinstance(item_data, dict):
        return
    raw = item_data.get("raw")
    if not isinstance(raw, list) or len(raw) <= 2 or not isinstance(raw[2], list):
        return
    info = raw[2]
    if len(info) <= 1 or not isinstance(info[1], list) or len(info[1]) <= 4:
        return
    picture_group = info[1][4]
    if not isinstance(picture_group, list) or len(picture_group) <= 10 or clean_token(picture_group[0]) != "10":
        return
    set_text(parent, "PictureSize", clean_token(picture_group[6]))
    set_text(parent, "ScalePicture", bool_text_from_record(picture_group[7], default=True))
    rendering = ET.SubElement(parent, "PictureRendering")
    rendering.set("horizontalMode", clean_token(picture_group[9]))
    rendering.set("verticalMode", clean_token(picture_group[10]))


def add_label_properties(parent: ET.Element, item: dict, item_data: object) -> None:
    if str(item.get("type", "")) != "Label":
        return
    if not isinstance(item_data, dict):
        return
    raw = item_data.get("raw")
    if not isinstance(raw, list) or len(raw) <= 2 or not isinstance(raw[2], list):
        return
    info = raw[2]
    if len(info) <= 1 or not isinstance(info[1], list):
        return
    label_info = info[1]
    if len(label_info) > 3:
        set_text(parent, "HorizontalAlign", clean_token(label_info[3]))
        set_text(parent, "TextPosition", clean_token(label_info[3]))
    if len(label_info) > 4:
        set_text(parent, "VerticalAlign", clean_token(label_info[4]))
    if len(label_info) > 5:
        set_text(parent, "Hyperlink", bool_text_from_record(label_info[5], default=False))
    if len(label_info) > 11:
        set_text(parent, "PictureSize", clean_token(label_info[11]))
    if len(label_info) > 12 and isinstance(label_info[12], list) and len(label_info[12]) > 1:
        set_text(parent, "PicturePosition", clean_token(label_info[12][1]))


def add_group_box_properties(parent: ET.Element, public_type: str, item_data: object) -> None:
    if public_type != "GroupBox" or not isinstance(item_data, dict):
        return
    raw = item_data.get("raw")
    if not isinstance(raw, list) or len(raw) <= 2 or not isinstance(raw[2], list):
        return
    info = raw[2][1] if len(raw[2]) > 1 and isinstance(raw[2][1], list) else None
    if not isinstance(info, list):
        return
    if len(info) > 2 and info[2] == ["1", "0"]:
        set_text(parent, "ShowTitle", "false")
    if len(info) > 3 and isinstance(info[3], list) and len(info[3]) > 3:
        border_code = clean_token(info[3][3])
        if border_code and border_code != "6":
            set_text(parent, "Border", border_code)


def add_panel_properties(parent: ET.Element, public_type: str, item_data: object) -> None:
    if public_type != "Panel" or not isinstance(item_data, dict):
        return
    raw = item_data.get("raw")
    if not isinstance(raw, list) or len(raw) <= 2 or not isinstance(raw[2], list):
        return
    pi = raw[2][1] if len(raw[2]) > 1 and isinstance(raw[2][1], list) else None
    if not isinstance(pi, list):
        return
    for idx, el in enumerate(pi):
        if (
            idx >= 2
            and isinstance(el, list)
            and len(el) >= 2
            and clean_token(el[0]) == "1"
            and clean_token(el[1]).isdigit()
            and any(isinstance(s, list) and s and clean_token(s[0]) in {"3", "4", "5", "6"} for s in el[2:])
        ):
            repr_code = clean_token(pi[idx - 2])
            if repr_code and repr_code != "1":
                set_text(parent, "PagesRepresentation", PANEL_PAGES_REPR_NAME_BY_CODE.get(repr_code, repr_code))
            break


def add_button_style_properties(parent: ET.Element, item: dict, item_data: object) -> None:
    if str(item.get("type", "")) != "Button":
        return
    base = base_info_from_item_data(item_data)
    if base is not None:
        if len(base) > 9 and not is_default_button_text_color_record(base[9]):
            add_color_node_from_record(parent, "ButtonTextColor", base[9])
        if len(base) > 10 and not is_default_button_back_color_record(base[10]):
            add_color_node_from_record(parent, "ButtonBackColor", base[10])
    if not isinstance(item_data, dict):
        return
    raw = item_data.get("raw")
    if not isinstance(raw, list) or len(raw) <= 2 or not isinstance(raw[2], list) or len(raw[2]) <= 1:
        return
    binfo = raw[2][1]
    if not isinstance(binfo, list):
        return
    if len(binfo) > 6 and clean_token(binfo[6]) not in {"", "0"}:
        pos_code = clean_token(binfo[6])
        pos_name = {"0": "left", "1": "right", "2": "top", "3": "bottom"}.get(pos_code, pos_code)
        set_text(parent, "PicturePosition", pos_name)
    if len(binfo) > 9:
        shortcut = shortcut_text_from_record(binfo[9])
        if shortcut:
            set_text(parent, "Shortcut", shortcut)
    if len(binfo) > 10 and clean_token(binfo[10]) == "1":
        set_text(parent, "MultiLine", "true")


def add_control_events(parent: ET.Element, control_type: str, item_data: object) -> None:
    if not isinstance(item_data, dict):
        return
    raw = item_data.get("raw")
    if not isinstance(raw, list):
        return
    events = control_events_from_raw(raw, control_type)
    if not events:
        return
    events_node = ET.SubElement(parent, "Events")
    seen: set[tuple[str, str]] = set()
    for event in events:
        key = (event["name"], event["handler"])
        if key in seen:
            continue
        seen.add(key)
        node = ET.SubElement(events_node, "Event")
        node.set("name", event["name"])
        if event.get("uuid"):
            node.set("uuid", event["uuid"])
        if event.get("id"):
            node.set("id", event["id"])
        if event.get("title"):
            node.set("title", event["title"])
        node.text = event["handler"]


def control_events_from_raw(raw: object, control_type: str) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []

    def walk(value: object) -> None:
        event = event_binding_from_record(value, control_type)
        if event:
            result.append(event)
            return
        if isinstance(value, list):
            for child in value:
                walk(child)

    walk(raw)
    return result


def event_binding_from_record(record: object, control_type: str) -> dict[str, str]:
    if not isinstance(record, list) or len(record) < 3:
        return {}
    uuid = clean_token(record[1])
    payload = record[2]
    if not isinstance(payload, list) or len(payload) < 3 or clean_token(payload[0]) != "3":
        return {}
    if not re.fullmatch(r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}", uuid):
        return {}
    handler = clean_token(payload[1])
    if not handler:
        return {}
    title = first_localized_text(payload[2])
    event_id = clean_token(record[0])
    event_name = infer_platform_event_name(control_type, handler, title, event_id=event_id)
    if not event_name:
        return {}
    return {"name": event_name, "handler": handler, "uuid": uuid, "id": event_id, "title": title}


def infer_platform_event_name(control_type: str, handler: str, title: str = "", event_id: str = "") -> str:
    descriptor = control_descriptor(control_type)
    if descriptor is None:
        return ""
    candidates = sorted((member.name for member in descriptor.platform_events), key=len, reverse=True)
    handler_key = compact_event_text(handler)
    title_key = compact_event_text(title)
    for event_name in candidates:
        event_key = compact_event_text(event_name)
        if event_key and (handler_key.endswith(event_key) or title_key.endswith(event_key)):
            return event_name
    mapped = CONTROL_EVENT_NAME_BY_TYPE_AND_ID.get((control_type, event_id))
    if mapped:
        return mapped
    if control_type == "ActiveXControl" and (title or handler):
        return title or handler
    if len(candidates) == 1:
        return candidates[0]
    return ""


def compact_event_text(value: str) -> str:
    return re.sub(r"[^0-9A-Za-zА-Яа-яЁё]", "", value).lower()


def input_field_info_record(item_data: object) -> list[object] | None:
    if not isinstance(item_data, dict):
        return None
    raw = item_data.get("raw")
    if not isinstance(raw, list) or len(raw) <= 2 or not isinstance(raw[2], list):
        return None
    info = raw[2]
    if not info or clean_token(info[0]) != "9" or len(info) <= 2 or not isinstance(info[2], list):
        return None
    for candidate in info[2]:
        if isinstance(candidate, list) and candidate and isinstance(candidate[0], list):
            return candidate
    return None


def panel_pages_from_raw(raw: object) -> list[dict[str, str]]:
    if not isinstance(raw, list) or len(raw) <= 2 or not isinstance(raw[2], list):
        return []
    info = raw[2]
    if len(info) <= 1 or not isinstance(info[1], list):
        return []
    for child in info[1]:
        if not isinstance(child, list) or len(child) < 3 or clean_token(child[0]) != "1":
            continue
        try:
            count = int(clean_token(child[1]))
        except ValueError:
            continue
        states = [
            state
            for state in child[2:]
            if isinstance(state, list) and state and clean_token(state[0]) in {"3", "4", "5", "6"}
        ]
        if count != len(states) or not states:
            continue
        result: list[dict[str, str]] = []
        for state in states:
            name = clean_token(state[6]) if len(state) > 6 else ""
            title = first_localized_text(state)
            if name:
                descriptor = {"name": name, "title": title or name}
                if len(state) > 2 and isinstance(state[2], list) and len(state[2]) > 6:
                    descriptor["styleMode"] = clean_token(state[2][6])
                result.append(descriptor)
        if result:
            return result
    return []


def first_localized_text(value: object) -> str:
    if isinstance(value, list):
        text = localized_text_from_record(value)
        if text:
            return text
        for child in value:
            found = first_localized_text(child)
            if found:
                return found
    return ""


def child_page_index(data: dict, parent_raw_key: str, child: dict) -> int | None:
    child_key = str(child.get("rawKey") or f"{parent_raw_key}/{child.get('name', '')}")
    child_data = data.get(child_key)
    if not isinstance(child_data, dict) and isinstance(child.get("raw"), list):
        child_data = child
    if not isinstance(child_data, dict):
        return None
    raw = child_data.get("raw")
    if not isinstance(raw, list):
        return None
    geometry = control_geometry_record(raw)
    if geometry is None or len(geometry) <= 18:
        return None
    # Walk the 4 counted dimension segments starting at index 12 to locate real 1C trailing layout tail
    cursor = 12
    for _ in range(4):
        if cursor >= len(geometry) or isinstance(geometry[cursor], list):
            cursor = -1
            break
        try:
            seg_count = int(clean_token(geometry[cursor]))
        except ValueError:
            cursor = -1
            break
        cursor += 1 + max(seg_count, 0)
    if 0 <= cursor and cursor + 7 <= len(geometry):
        tail = geometry[cursor:]
        if not any(isinstance(v, list) for v in tail[-2:]):
            p_last = clean_token(tail[-1])
            p_prev = clean_token(tail[-2])
            if p_last.isdigit() and p_prev == p_last and int(p_last) > 0:
                return int(p_last)
    try:
        return int(clean_token(geometry[18]))
    except ValueError:
        return None


def add_font(parent: ET.Element, item_data: object) -> None:
    base = base_info_from_item_data(item_data)
    if base is None:
        return
    if len(base) <= 4 or not isinstance(base[4], list):
        return
    font = base[4]
    if font == ["6", "3", "0", "1"] or len(font) < 4:
        return
    add_font_node_from_record(parent, font)


def add_font_node_from_record(parent: ET.Element, font: list[object]) -> None:
    node = ET.SubElement(parent, "Font")
    node.set("kind", clean_token(font[0]))
    node.set("family", clean_token(font[1]))
    node.set("style", clean_token(font[2]))
    if isinstance(font[3], list):
        for value in font[3]:
            delta = ET.SubElement(node, "Delta")
            delta.text = clean_token(value)
    else:
        node.set("delta", clean_token(font[3]))
    for index, value in enumerate(font[4:], start=1):
        extra = ET.SubElement(node, "Value")
        extra.set("index", str(index))
        clean_value = clean_token(value)
        if isinstance(value, str) and value.startswith('"'):
            extra.set("atom", value)
        if index == 1 and re.fullmatch(r"[+-]?(?:\d+(?:\.\d*)?|\.\d+)", clean_value):
            node.set("size", clean_value)
            node.set("height", clean_value)
        extra.text = clean_value


def add_back_color(parent: ET.Element, item_data: object) -> None:
    add_color(parent, "BackColor", item_data, 3)


def add_text_color(parent: ET.Element, item_data: object) -> None:
    add_color(parent, "TextColor", item_data, 2)


def add_border_color(parent: ET.Element, item_data: object) -> None:
    add_color(parent, "BorderColor", item_data, 6)


def add_color(parent: ET.Element, tag: str, item_data: object, slot: int) -> None:
    base = base_info_from_item_data(item_data)
    if base is None or len(base) <= slot or is_default_color_record(base[slot]):
        return
    add_color_node_from_record(parent, tag, base[slot])


def add_color_node_from_record(parent: ET.Element, tag: str, value: object) -> None:
    if isinstance(value, list) and len(value) >= 3 and isinstance(value[2], list) and value[2]:
        color_value = clean_token(value[2][0])
        node = ET.SubElement(parent, tag)
        node.set("value", color_value)
        node.set("recordKind", clean_token(value[0]))
        if len(value) > 1:
            node.set("recordSubKind", clean_token(value[1]))
        if len(value) > 3:
            node.set("tailKind", clean_token(value[3]))
        style_name = ORDINARY_STYLE_COLOR_NAMES.get(color_value)
        if style_name:
            node.set("kind", "StyleItem")
            node.set("name", style_name)
            node.text = f"style:{style_name}"
            return
        node.set("kind", "Absolute")
        rgb = color_decimal_to_rgb(color_value)
        if rgb:
            node.set("rgb", rgb)
            node.text = rgb
        else:
            node.text = color_value


def color_decimal_to_rgb(value: str) -> str | None:
    try:
        number = int(value)
    except ValueError:
        return None
    if number < 0 or number > 0xFFFFFF:
        return None
    return "#" + number.to_bytes(3, "little").hex().upper()


def is_default_color_record(value: object) -> bool:
    return value in (["3", "4", ["0"]], ["4", "4", ["0"], "4"])


def is_default_button_text_color_record(value: object) -> bool:
    return value in (["3", "3", ["-7"]], ["4", "3", ["-7"], "3"])


def is_default_button_back_color_record(value: object) -> bool:
    return value in (["3", "3", ["-21"]], ["4", "3", ["-21"], "3"])


def base_info_from_item_data(item_data: object) -> list[object] | None:
    if not isinstance(item_data, dict):
        return None
    raw = item_data.get("raw")
    if not isinstance(raw, list) or len(raw) <= 2 or not isinstance(raw[2], list):
        return None
    return find_base_info_record(raw[2])


def find_base_info_record(value: object) -> list[object] | None:
    if not isinstance(value, list):
        return None
    if (
        len(value) >= 13
        and (clean_token(value[0]) in {"10", "16", "19"}
             or (value[0] == "15" and len(value) == 17 and isinstance(value[4], list)
                 and isinstance(value[12], list)))
        and not isinstance(value[1], list)
        and clean_token(value[1]) in {"0", "1"}
        and isinstance(value[2], list)
    ):
        return value
    for child in value:
        found = find_base_info_record(child)
        if found is not None:
            return found
    return None


def add_semantic_pages(
    parent: ET.Element,
    control_index: dict,
    element_index: dict[str, dict[str, str]],
    asset_root: Path,
) -> None:
    data = control_index.get("data", {})
    pages = ET.SubElement(parent, "Pages")
    for page_name in data.get("-pages-", []):
        page_path = str(page_name)
        page = ET.SubElement(pages, "Page")
        page.set("name", page_path)
        title = page_title(data.get(page_path))
        if title:
            add_multilang_text(page, "Title", title)
        for item in control_index.get("tree", []):
            if str(item.get("page", "")) != page_path:
                continue
            raw_key = str(item.get("rawKey") or f"{page_path}/{item.get('name', '')}")
            add_semantic_item(page, item, data, raw_key, element_index, asset_root)


@dataclass
class SourceForm:
    binary: bytes
    form: bytes
    module: bytes
    document: object
    xml: ET.Element
    trailing: str
    extra_streams: bool

    def ensure_editable(self) -> None:
        if self.extra_streams:
            raise ValueError("Editing this container could discard extra streams")


def read_source(binary: bytes, asset_root: Path, metadata_path: Path | None = None) -> SourceForm:
    """Parse the container once and share the tree between the index and XML."""
    streams = parse_form_bin_container(binary).files
    files = {f.name: f for f in streams}
    if "form" not in files or "module" not in files:
        raise ValueError("Missing form or module stream in the container")
    form = files["form"].payload
    module = files["module"].payload
    parsed = parse_list_stream_document(form.decode("utf-8-sig"), allow_trailing=True)
    form_root = parsed.value
    control_index = control_index_from_root(form_root)
    metadata = json.loads(metadata_path.read_text(encoding="utf-8")) if metadata_path else None
    container_file_times = {name: (f.created, f.modified) for name, f in files.items()}
    object_types = metadata_object_type_map(metadata)
    element_index = build_element_index(control_index)
    link_map = form_link_map_from_form_root(form_root)
    if link_map:
        control_index.setdefault("data", {})["-links-"] = link_map
    control_index.setdefault("data", {})["-attributeSlots-"] = attribute_slots_from_form_root(form_root)
    root_title = str((control_index.get("data", {}).get("-pages-") or [""])[0])

    root = ET.Element("Form")
    root.set("version", SCHEMA_VERSION)
    root.set(f"{{{XSI_NS}}}noNamespaceSchemaLocation", ORDINARY_FORM_SCHEMA)
    set_container_time_attributes(root, container_file_times)

    if root_title:
        add_multilang_text(root, "Title", root_title)
    add_form_properties(root, form_root)
    add_form_events(root, form_root)

    attrs = ET.SubElement(root, "Attributes")
    attribute_slots = attribute_slots_from_form_root(form_root)
    for prop in control_index.get("props", []):
        prop_name = str(prop.get("name", ""))
        if re.fullmatch(r"Attribute\d+", prop_name):
            continue
        attr = ET.SubElement(attrs, "Attribute")
        attr.set("name", prop_name)
        attr.set("id", str(prop.get("id", "")))
        if prop_name in attribute_slots:
            attr.set("slot", attribute_slots[prop_name])
        if attribute_control_data_flag(form_root, prop_name) == "0":
            attr.set("controlData", "false")
        if attribute_save_value_flag(form_root, prop_name) == "1":
            attr.set("saveValue", "true")
        pattern_node = pattern_node_from_prop(prop)
        add_type(attr, pattern_node, object_types)

    add_semantic_pages(root, control_index, element_index, asset_root)

    return SourceForm(binary, form, module, form_root, root, parsed.trailing, len(streams) != 2)


def add_form_properties(parent: ET.Element, form_root: object) -> None:
    if not isinstance(form_root, list) or len(form_root) <= 1 or not isinstance(form_root[1], list):
        return
    form_record = form_root[1]
    if len(form_record) <= 4:
        return
    record_kind = clean_token(form_record[0])
    if record_kind.isdigit():
        width = clean_token(form_record[3])
        height = clean_token(form_record[4])
        if width.isdigit():
            set_text(parent, "Width", width)
        if height.isdigit():
            set_text(parent, "Height", height)
    if record_kind == "18" and len(form_record) > 10:
        counter = clean_token(form_record[10])
        if counter.isdigit():
            set_text(parent, "SerializationCounter", counter)
    if record_kind.isdigit():
        add_form_serialization_profile(parent, form_record, form_root)


def add_form_serialization_profile(parent: ET.Element, form_record: list[object], form_root: list[object]) -> None:
    profile = ET.SubElement(parent, "SerializationProfile")
    root_record = ET.SubElement(profile, "RootRecord")
    root_record.set("recordKind", clean_token(form_record[0]))
    if len(form_record) > 1 and isinstance(form_record[1], list) and len(form_record[1]) > 2:
        root_record.set("titleMarker", clean_token(form_record[1][1]))
        root_record.set("titleScope", clean_token(form_record[1][2]))
    for index in range(5, min(len(form_record), 11)):
        root_record.set(f"slot{index}", clean_token(form_record[index]))
    root_panel_info = form_root_panel_info(form_record)
    if root_panel_info is not None:
        add_form_root_panel_profile(profile, root_panel_info)
    add_form_object_profile(profile, form_root)
    if not list(profile):
        parent.remove(profile)


def add_form_object_profile(profile: ET.Element, form_root: list[object]) -> None:
    if len(form_root) <= 3 or not isinstance(form_root[3], list):
        return
    object_info = form_root[3]
    if object_info == ["00000000-0000-0000-0000-000000000000", "0"] or len(object_info) < 2:
        return
    node = ET.SubElement(profile, "FormObject")
    node.set("uuid", clean_token(object_info[0]))
    node.set("kind", clean_token(object_info[1]))
    if len(object_info) > 2 and isinstance(object_info[2], list):
        state = object_info[2]
        if len(state) > 0:
            node.set("stateKind", clean_token(state[0]))
        if len(state) > 1:
            node.set("stateMode", clean_token(state[1]))
        if len(state) > 4:
            node.set("stateFlag", clean_token(state[4]))


def form_root_panel_info(form_record: list[object]) -> list[object] | None:
    try:
        root_panel = form_record[2]
        info_record = root_panel[1]
        info = info_record[1]
    except (IndexError, TypeError):
        return None
    return info if isinstance(info, list) else None


def add_form_root_panel_profile(profile: ET.Element, info: list[object]) -> None:
    if len(info) < 2 or clean_token(info[1]) != "26":
        return
    root_panel = ET.SubElement(profile, "RootPanel")
    if info and isinstance(info[0], list):
        add_form_root_panel_base_style(root_panel, info[0])
    dependencies, cursor = form_root_panel_dependency_groups_and_cursor(info)
    dependency_prefix = [] if len(dependencies) == 6 else form_root_panel_dependency_prefix(info)
    for order, records in enumerate(dependencies, start=1):
        group = ET.SubElement(root_panel, "DependencyGroup")
        group.set("order", str(order))
        if order == 1 and dependency_prefix:
            group.set("prefix", " ".join(dependency_prefix))
        if records and isinstance(records[0], list) and len(records[0]) == 1 and isinstance(records[0][0], list):
            group.set("header", " ".join(clean_token(value) for value in records[0][0]))
            records = records[1:]
        for record in records:
            dependency = ET.SubElement(group, "Dependency")
            dependency.set("targetId", clean_token(record[1]))
            dimension = clean_token(record[2])
            dependency.set("dimension", PANEL_PROFILE_DIMENSION_NAMES.get(dimension, f"dimension{dimension}"))
    dependency_tail = form_root_panel_dependency_tail(info, cursor)
    if dependency_tail:
        root_panel.set("dependencyTail", " ".join(dependency_tail))
    page_state_flag, current_page_index = form_root_panel_page_state_scalars(info, cursor)
    if page_state_flag:
        root_panel.set("pageStateFlag", page_state_flag)
    if current_page_index:
        root_panel.set("currentPageIndex", current_page_index)
    pages = form_root_panel_pages_from_info(info)
    for page_descriptor in pages:
        state = ET.SubElement(root_panel, "PageState")
        state.set("name", page_descriptor["name"])
        if page_descriptor.get("styleMode") is not None:
            state.set("styleMode", page_descriptor["styleMode"])
        add_multilang_text(state, "Title", page_descriptor.get("title") or page_descriptor["name"])
    header = form_root_panel_page_layout_header(info, cursor)
    if header:
        root_panel.set("pageLayoutHeader", " ".join(header))
    layouts = panel_page_layouts_from_info(info, cursor)
    for layout_descriptor in layouts:
        layout = ET.SubElement(root_panel, "PageLayout")
        for key, value in layout_descriptor.items():
            layout.set(key, value)
    before_color, after_color = form_root_panel_post_layout_tail(info, cursor)
    if before_color:
        root_panel.set("postLayoutTailBeforeColor", " ".join(before_color))
    if after_color:
        root_panel.set("postLayoutTailAfterColor", " ".join(after_color))
    if not list(root_panel) and not root_panel.attrib:
        profile.remove(root_panel)


def add_form_root_panel_base_style(root_panel: ET.Element, base: list[object]) -> None:
    if base == root_panel_base_info_record():
        return
    style = ET.SubElement(root_panel, "BaseStyle")
    if len(base) > 4 and isinstance(base[4], list) and base[4] != ["8", "3", "0", "1", "100"]:
        add_font_node_from_record(style, base[4])
    if len(base) > 2:
        add_root_panel_base_color_node(style, "TextColor", base[2])
    if len(base) > 3:
        add_root_panel_base_color_node(style, "BackColor", base[3])
    if len(base) > 6:
        add_root_panel_base_color_node(style, "BorderColor", base[6])
    if not list(style):
        root_panel.remove(style)


def add_root_panel_base_color_node(parent: ET.Element, tag: str, value: object) -> None:
    if is_default_color_record(value) and isinstance(value, list):
        node = ET.SubElement(parent, tag)
        node.set("kind", "Auto")
        node.set("value", clean_token(value[2][0]))
        node.set("recordKind", clean_token(value[0]))
        node.set("recordSubKind", clean_token(value[1]))
        if len(value) >= 4:
            node.set("tailKind", clean_token(value[3]))
        node.text = "auto"
        return
    add_color_node_from_record(parent, tag, value)


def form_root_panel_dependency_groups_from_info(info: list[object]) -> list[list[list[object]]]:
    groups, _cursor = form_root_panel_dependency_groups_and_cursor(info)
    return groups


def form_root_panel_dependency_prefix(info: list[object]) -> list[str]:
    try:
        first_count = int(clean_token(info[2]))
    except (IndexError, ValueError):
        first_count = -1
    if first_count > 0 and len(info) >= 3 + first_count and all(isinstance(value, list) for value in info[3 : 3 + first_count]):
        return []
    cursor = 2
    result: list[str] = []
    while cursor < len(info) and not isinstance(info[cursor], list):
        result.append(clean_token(info[cursor]))
        cursor += 1
    return result if cursor > 2 and cursor < len(info) else []


def form_root_panel_dependency_groups_and_cursor(info: list[object]) -> tuple[list[list[list[object]]], int]:
    if parsed := six_dependency_groups(info):
        return parsed
    groups: list[list[list[object]]] = []
    cursor = 2
    try:
        first_count = int(clean_token(info[cursor]))
    except (IndexError, ValueError):
        first_count = -1
    if first_count > 0 and len(info) >= cursor + 1 + first_count and all(isinstance(value, list) for value in info[cursor + 1 : cursor + 1 + first_count]):
        while cursor < len(info):
            try:
                count = int(clean_token(info[cursor]))
            except ValueError:
                break
            if count == 0:
                break
            cursor += 1
            records: list[list[object]] = []
            for _index in range(count):
                if cursor >= len(info) or not isinstance(info[cursor], list):
                    return groups, cursor
                record = info[cursor]
                if len(record) >= 3:
                    records.append(record)
                cursor += 1
            groups.append(records)
        return groups, cursor
    while cursor < len(info) and not isinstance(info[cursor], list):
        cursor += 1
    if cursor > 2 and cursor < len(info):
        while cursor < len(info):
            records: list[list[object]] = []
            if isinstance(info[cursor], list):
                header = info[cursor]
                try:
                    count = int(clean_token(info[cursor + 1]))
                except (IndexError, ValueError):
                    break
                cursor += 2
                records.append([header])
            else:
                try:
                    count = int(clean_token(info[cursor]))
                except ValueError:
                    break
                if count <= 0:
                    break
                cursor += 1
            for _index in range(count):
                if cursor >= len(info) or not isinstance(info[cursor], list):
                    return groups, cursor
                record = info[cursor]
                if len(record) >= 3:
                    records.append(record)
                cursor += 1
            groups.append(records)
        return groups, cursor
    cursor = 2
    while cursor < len(info):
        try:
            count = int(clean_token(info[cursor]))
        except ValueError:
            break
        if count <= 0:
            break
        cursor += 1
        records: list[list[object]] = []
        for _index in range(count):
            if cursor >= len(info) or not isinstance(info[cursor], list):
                return groups, cursor
            record = info[cursor]
            if len(record) >= 3:
                records.append(record)
            cursor += 1
        groups.append(records)
    return groups, cursor


def form_root_panel_page_layout_header(info: list[object], cursor: int) -> list[str]:
    while cursor < len(info) and not (isinstance(info[cursor], list) and len(info[cursor]) >= 5 and clean_token(info[cursor][0]) in {"8", "10"}):
        cursor += 1
    if cursor >= len(info):
        return []
    cursor += 1
    while cursor < len(info) and not (isinstance(info[cursor], list) and clean_token(info[cursor][0]) == "1"):
        cursor += 1
    if cursor + 4 >= len(info):
        return []
    return [clean_token(value) for value in info[cursor + 1 : cursor + 4] if not isinstance(value, list)]


def form_root_panel_page_state_scalars(info: list[object], cursor: int) -> tuple[str, str]:
    while cursor < len(info) and not (isinstance(info[cursor], list) and len(info[cursor]) >= 5 and clean_token(info[cursor][0]) in {"8", "10"}):
        cursor += 1
    if cursor + 2 >= len(info):
        return "", ""
    page_state_flag = clean_token(info[cursor + 1]) if not isinstance(info[cursor + 1], list) else ""
    current_page_index = clean_token(info[cursor + 2]) if not isinstance(info[cursor + 2], list) else ""
    return page_state_flag, current_page_index


def form_root_panel_dependency_tail(info: list[object], cursor: int) -> list[str]:
    result: list[str] = []
    while cursor < len(info) and not isinstance(info[cursor], list):
        result.append(clean_token(info[cursor]))
        cursor += 1
    return result


def form_root_panel_post_layout_tail(info: list[object], cursor: int) -> tuple[list[str], list[str]]:
    while cursor < len(info) and not (isinstance(info[cursor], list) and len(info[cursor]) >= 5 and clean_token(info[cursor][0]) in {"8", "10"}):
        cursor += 1
    if cursor >= len(info):
        return [], []
    cursor += 1
    while cursor < len(info) and not (isinstance(info[cursor], list) and clean_token(info[cursor][0]) == "1"):
        cursor += 1
    if cursor + 4 >= len(info):
        return [], []
    cursor += 4
    try:
        record_count = int(clean_token(info[cursor]))
    except ValueError:
        return [], []
    tail = info[cursor + 1 + record_count :]
    color_index = next((index for index, value in enumerate(tail) if isinstance(value, list) and is_default_color_record(value)), -1)
    if color_index < 0:
        return [], []
    before = [clean_token(value) for value in tail[:color_index] if not isinstance(value, list)]
    after = [clean_token(value) for value in tail[color_index + 1 :] if not isinstance(value, list)]
    return before, after


def form_root_panel_pages_from_info(info: list[object]) -> list[dict[str, str]]:
    for child in info:
        if not isinstance(child, list) or len(child) < 3 or clean_token(child[0]) != "1":
            continue
        try:
            count = int(clean_token(child[1]))
        except ValueError:
            continue
        states = [
            state
            for state in child[2:]
            if isinstance(state, list) and state and clean_token(state[0]) in {"3", "4", "5", "6"}
        ]
        if count != len(states) or not states:
            continue
        result: list[dict[str, str]] = []
        for state in states:
            name = clean_token(state[6]) if len(state) > 6 else ""
            title = first_localized_text(state)
            if name:
                descriptor = {"name": name, "title": title or name}
                if len(state) > 2 and isinstance(state[2], list) and len(state[2]) > 6:
                    descriptor["styleMode"] = clean_token(state[2][6])
                result.append(descriptor)
        if result:
            return result
    return []


def attribute_record_name(record: list[object]) -> str:
    if len(record) >= 2 and isinstance(record[-1], list) and record[-1] and clean_token(record[-1][0]) == "Pattern":
        return clean_token(record[-2])
    if len(record) > 4:
        return clean_token(record[4])
    return ""


def add_form_events(parent: ET.Element, form_root: object) -> None:
    if not isinstance(form_root, list) or len(form_root) <= 4 or not isinstance(form_root[4], list):
        return
    event_table = form_root[4]
    if not event_table or clean_token(event_table[0]) not in {"1", str(max(len(event_table) - 1, 0))}:
        return
    events_node = ET.SubElement(parent, "Events")
    for event_record in event_table[1:]:
        event = event_from_record(event_record)
        if event:
            node = ET.SubElement(events_node, "Event")
            node.set("name", event["name"])
            node.set("uuid", event["uuid"])
            if event.get("id"):
                node.set("id", event["id"])
            if event.get("title"):
                node.set("title", event["title"])
            node.text = event["name"]
    if len(events_node) == 0:
        parent.remove(events_node)


def form_link_map_from_form_root(form_root: object) -> dict[str, dict[str, str]]:
    if not isinstance(form_root, list) or len(form_root) <= 2 or not isinstance(form_root[2], list):
        return {}
    table = form_root[2]
    if len(table) <= 3 or not isinstance(table[3], list):
        return {}
    result: dict[str, dict[str, str]] = {}
    for entry in table[3][1:]:
        if not isinstance(entry, list) or len(entry) < 2 or not isinstance(entry[1], list):
            continue
        control_id = clean_token(entry[0])
        binding = entry[1]
        kind = clean_token(binding[0]) if binding else ""
        slot = ""
        uuid = ""
        if len(binding) > 1 and isinstance(binding[1], list) and binding[1]:
            slot = clean_token(binding[1][0])
        if kind == "2" and len(binding) > 2 and isinstance(binding[2], list) and len(binding[2]) > 1:
            uuid = clean_token(binding[2][1])
        if control_id and (uuid or slot):
            result[control_id] = {"kind": kind, "slot": slot, "uuid": uuid}
    return result


def attribute_slots_from_form_root(form_root: object) -> dict[str, str]:
    if not isinstance(form_root, list) or len(form_root) <= 2 or not isinstance(form_root[2], list):
        return {}
    table = form_root[2]
    if len(table) <= 2 or not isinstance(table[2], list):
        return {}
    result: dict[str, str] = {}
    for record in table[2][1:]:
        if not isinstance(record, list) or len(record) < 5:
            continue
        slot_record = record[0]
        if isinstance(slot_record, list) and slot_record:
            name = attribute_record_name(record)
            if name:
                result[name] = clean_token(slot_record[0])
    return result


def attribute_control_data_flag(form_root: object, name: str) -> str:
    record = attribute_record_from_form_root(form_root, name)
    if record is None or len(record) <= 1:
        return "1"
    return clean_token(record[1])


def attribute_save_value_flag(form_root: object, name: str) -> str:
    record = attribute_record_from_form_root(form_root, name)
    if record is None or len(record) <= 2:
        return "0"
    if len(record) == 5:
        # Compact attribute record has no saveValue slot: its third field is the
        # "form attribute" marker, so such attributes are not saved.
        return "0"
    return clean_token(record[2])


def attribute_record_from_form_root(form_root: object, name: str) -> list[object] | None:
    if not isinstance(form_root, list) or len(form_root) <= 2 or not isinstance(form_root[2], list):
        return None
    table = form_root[2]
    if len(table) <= 2 or not isinstance(table[2], list):
        return None
    for record in table[2][1:]:
        if isinstance(record, list) and attribute_record_name(record) == name:
            return record
    return None


def event_from_record(record: object) -> dict[str, str]:
    if not isinstance(record, list) or len(record) < 3:
        return {}
    uuid = clean_token(record[1])
    payload = record[2]
    if not isinstance(payload, list) or len(payload) < 2:
        return {}
    name = clean_token(payload[1])
    if not name or not re.fullmatch(
        r"[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}",
        uuid,
    ):
        return {}
    title = first_localized_text(payload[2]) if len(payload) > 2 else ""
    return {"name": name, "uuid": uuid, "title": title, "id": clean_token(record[0])}


XML_TEXT_NEWLINE_SENTINEL = "__ONEC_ORDINARY_FORMS_XML_TEXT_LF_8F6F0B2194AA4F0C__"


def _encode_multiline_text_nodes(document: object) -> None:
    for element in document.iter():
        text = getattr(element, "text", None)
        if text and text.strip() and "\n" in text:
            element.text = text.replace("\r\n", "\n").replace("\r", "\n").replace(
                "\n",
                XML_TEXT_NEWLINE_SENTINEL,
            )


def _restore_text_newline_entities(xml: bytes) -> bytes:
    return xml.replace(XML_TEXT_NEWLINE_SENTINEL.encode("ascii"), b"&#10;")


def pretty_xml_bytes(root: ET.Element) -> bytes:
    try:
        from lxml import etree
    except ImportError:
        ET.indent(root, space="  ")
        _encode_multiline_text_nodes(root)
        return _restore_text_newline_entities(
            ET.tostring(root, encoding="utf-8", xml_declaration=True)
        )
    parser = etree.XMLParser(remove_blank_text=True)
    document = etree.fromstring(ET.tostring(root, encoding="utf-8"), parser)
    _encode_multiline_text_nodes(document)
    return _restore_text_newline_entities(
        etree.tostring(
            document,
            encoding="utf-8",
            xml_declaration=True,
            pretty_print=True,
        )
    )


def write_pretty_xml(root: ET.Element, path: Path) -> None:
    path.write_bytes(pretty_xml_bytes(root))


def set_container_time_attributes(root: ET.Element, file_times: dict[str, tuple[int | None, int | None]]) -> None:
    created, modified = file_times.get("form", file_times.get("module", (None, None)))
    if created is not None:
        root.set("containerCreatedTicks", str(created))
    if modified is not None:
        root.set("containerModifiedTicks", str(modified))


def container_file_times_from_xml(root: ET.Element) -> dict[str, tuple[int | None, int | None]]:
    try:
        created = int(root.get("containerCreatedTicks", ""))
        modified = int(root.get("containerModifiedTicks", ""))
    except ValueError:
        return {}
    return {"form": (created, modified), "module": (created, modified)}


def semantic_model_hash(root: ET.Element) -> str:
    model = ET.Element("SemanticModel")
    for tag in ("Title", "Events", "Attributes", "Pages"):
        child = root.find(tag)
        if child is not None:
            model.append(clone_without_blank_text(child))
    return sha256_bytes(ET.tostring(model, encoding="utf-8"))


def clone_without_blank_text(element: ET.Element) -> ET.Element:
    clone = ET.Element(element.tag, element.attrib)
    if element.text and element.text.strip():
        clone.text = normalize_xml_text_for_hash(element.text)
    for child in element:
        clone.append(clone_without_blank_text(child))
    if element.tail and element.tail.strip():
        clone.tail = normalize_xml_text_for_hash(element.tail)
    return clone


def normalize_xml_text_for_hash(value: str) -> str:
    return value.replace("\r\r\n", "\n").replace("\r\n", "\n").replace("\r", "\n")


def schema_path(name: str = ORDINARY_FORM_SCHEMA) -> Path:
    if name not in KNOWN_SCHEMAS:
        raise ValueError(f"Unknown bundled schema: {name}")
    return Path(str(importlib.resources.files("onec_ordinary_forms") / "schemas" / name))


@lru_cache(maxsize=1)
def _bundled_schema():
    from lxml import etree

    return etree.XMLSchema(etree.parse(str(schema_path())))


def validate_xml_file(xml_path: Path, xsd_path: Path | None = None) -> None:
    try:
        from lxml import etree
    except ImportError as exc:
        raise RuntimeError("XML schema validation requires lxml") from exc
    schema = etree.XMLSchema(etree.parse(str(xsd_path))) if xsd_path else _bundled_schema()
    document = etree.parse(str(xml_path))
    schema.assertValid(document)


def validate_xml(args: argparse.Namespace) -> None:
    validate_xml_file(Path(args.xml), Path(args.schema) if args.schema else None)
    print("XML matches the schema")


def list_schemas(args: argparse.Namespace) -> None:
    for name in KNOWN_SCHEMAS:
        print(schema_path(name))


def format_xml_file(path: Path) -> None:
    try:
        from lxml import etree
    except ImportError as exc:
        raise RuntimeError("XML formatting requires lxml") from exc
    parser = etree.XMLParser(remove_blank_text=True)
    document = etree.parse(str(path), parser)
    path.write_bytes(etree.tostring(document, encoding="utf-8", xml_declaration=True, pretty_print=True))


def format_xml(args: argparse.Namespace) -> None:
    format_xml_file(Path(args.xml))


def module_data_from_xml(root: ET.Element, asset_root: Path) -> bytes:
    module_path = asset_root / "Module.bsl"
    if not module_path.exists():
        return b""
    return module_path.read_bytes()


def form_title_from_xml(root: ET.Element) -> str:
    return get_multilang_text(root, "Title")


def top_level_pages(root: ET.Element) -> list[ET.Element]:
    return root.findall("./Pages/Page")


def item_container(element: ET.Element) -> ET.Element | None:
    return element


def form_controls_signature(root: ET.Element) -> list[tuple[str, str]]:
    return [
        (child.tag, child.get("name") or "")
        for page in root.findall("./Pages/Page")
        for child in page
        if control_type_from_xml_tag(child.tag)
    ]


def same_xml_section(left: ET.Element | None, right: ET.Element | None) -> bool:
    if left is None or right is None:
        return left is right
    # Parent indentation does not affect leaf values.
    return (left.tag == right.tag and left.attrib == right.attrib and len(left) == len(right)
            and (len(left) > 0 or normalize_xml_text_for_hash(left.text or "") ==
                 normalize_xml_text_for_hash(right.text or ""))
            and all(same_xml_section(a, b) for a, b in zip(left, right)))


def set_column_slot(body, slot, value):
    # Designer restores the column width from slot 45 on import. Preserve
    # distinct values and unknown profiles until their semantics are verified.
    if slot == 4 and (body[0], len(body)) in (("19", 46), ("23", 52)) and body[45] == body[4]:
        body[45] = value
    body[slot] = value


def patch_column_values(root: ET.Element, base: SourceForm) -> bool:
    """For scalar edits keep every structural record, even on multi-page forms.

    Match the same XML position in both trees and the same table ID and
    column ordinal in the stream. Names alone are not unique on old forms.
    """
    from .ordinary_model import parse_ordinary_form_model

    changes = []
    slots = {"Width": 4, "Visible": 25, "ReadOnly": 9, "Title": 1}

    def compare(new, old, table_id=None):
        if new.tag != old.tag or new.attrib != old.attrib:
            return False
        if new.tag == "Table":
            table_id = new.get("id")
        if new.tag == "Columns" and table_id:
            if len(new) != len(old):
                return False
            for i, (col, ref) in enumerate(zip(new, old)):
                if col.tag != "Column" or ref.tag != "Column" or col.attrib != ref.attrib:
                    return False
                other = [n for n in col if n.tag not in slots]
                expected = [n for n in ref if n.tag not in slots]
                if len(other) != len(expected) or not all(same_xml_section(a, b) for a, b in zip(other, expected)):
                    return False
                for tag, slot in slots.items():
                    field = col.find(tag)
                    if same_xml_section(field, ref.find(tag)):
                        continue
                    if field is None or len(col.findall(tag)) != 1:
                        return False
                    if tag == "Title":
                        if len(field) != 1 or field[0].get("lang") != "ru":
                            return False
                        value = localized_text_record(get_multilang_text(col, tag))
                    elif tag == "Width":
                        value = field.text or ""
                        if not re.fullmatch(r"[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?", value):
                            return False
                    else:
                        value = bool_record_from_xml(col, tag, default=tag == "Visible")
                    changes.append((table_id, i, slot, value))
            return True
        if not len(new):
            return same_xml_section(new, old)
        return len(new) == len(old) and all(compare(a, b, table_id) for a, b in zip(new, old))

    if not compare(root, base.xml) or not changes:
        return False
    tables = {}
    for control in parse_ordinary_form_model(base.document).flatten():
        if control.type != "Table":
            continue
        if control.object_id in tables:
            raise ValueError(f"Ambiguous table ID {control.object_id}")
        view = table_view_from_item_data({"raw": control.raw})
        if view and len(view) > 23 and isinstance(view[23], list):
            tables[control.object_id] = [item[4] for raw in view[23][1:]
                                         if (item := unwrap_table_column(raw)) is not None]
    for table_id, i, slot, value in changes:
        if i >= len(tables.get(table_id, [])):
            raise ValueError(f"Cannot locate column {i + 1} of table {table_id}")
        body = tables[table_id][i]
        if slot == 1:
            value = update_caption(body[slot], clean_token(value[2][1]))
        elif slot == 9:
            value = column_style_with_read_only(body[slot], value)
        set_column_slot(body, slot, value)
    return True


def serialize_source(base: SourceForm) -> bytes:
    from .liststream import dumps_list_out_stream

    suffix = "\r\n" + base.trailing if base.trailing else ""
    return ("\ufeff" + dumps_list_out_stream(base.document) + suffix).encode("utf-8")


def patch_special_values(root, base):
    """Patch scalar control fields by ID without rebuilding parent or sibling records."""
    from .ordinary_model import parse_ordinary_form_model

    leaf = {"LabelDecoration": {"Title", "Visible", "TextColor", "BackColor", "Font"},
            "Button": {"Title", "Visible"}, "GroupBox": {"Title", "Visible", "ShowTitle"},
            "CheckBox": {"Title", "Visible"}}
    if not any(n.tag in ("RadioButton", *RANGE_SLOTS, *leaf) for n in root.iter()):
        return False
    changes = []

    def compare(new, old):
        if new.tag != old.tag or new.attrib != old.attrib:
            return False
        if new.tag in leaf and new.get("id") and new.find("Position") is not None:
            allowed = leaf[new.tag]
            left = [c for c in new if c.tag not in allowed]
            right = [c for c in old if c.tag not in allowed]
            if len(left) != len(right) or not all(same_xml_section(x, y) for x, y in zip(left, right)):
                return False
            if any(not same_xml_section(new.find(f), old.find(f)) for f in allowed):
                changes.append((new, old))
            return True
        if len(new) != len(old):
            return False
        if not len(new):
            return same_xml_section(new, old)
        fields = ("SelectedValue",) if new.tag == "RadioButton" else RANGE_SLOTS.get(new.tag, {})
        changed = False
        for child, previous in zip(new, old):
            if child.tag in fields and child.tag == previous.tag:
                changed |= not same_xml_section(child, previous)
            elif not compare(child, previous):
                return False
        if changed:
            changes.append((new, old))
        return True

    if not compare(root, base.xml) or not changes:
        return False
    controls = parse_ordinary_form_model(base.document).flatten()
    for element, reference in changes:
        candidates = [c for c in controls if c.object_id == element.get("id")]
        if len(candidates) != 1 or candidates[0].type != control_type_from_xml_tag(element.tag):
            raise ValueError("Cannot identify a unique source control")
        if element.tag in leaf:
            if patch_leaf_control_record(candidates[0].raw, element, reference) is None:
                raise ValueError("Unsupported leaf control profile")
        else:
            patch_special(candidates[0].raw, element, reference)
    return True


def patched_form_stream_from_base(
    root: ET.Element,
    base: SourceForm,
    asset_root: Path | None,
) -> bytes | None:
    """Patch the parsed copy and retain the original bytes and XML for verification."""
    base.ensure_editable()
    if patch_special_values(root, base) or patch_column_values(root, base):
        return serialize_source(base)
    reference_root = base.xml
    if not same_xml_section(root.find("SerializationProfile"), reference_root.find("SerializationProfile")):
        return None
    attributes_changed = not same_xml_section(root.find("Attributes"), reference_root.find("Attributes"))

    document = base.document
    if not isinstance(document, list) or len(document) < 5 or not isinstance(document[1], list):
        return None

    user_title = get_multilang_text(root, "Title")
    reference_title = get_multilang_text(reference_root, "Title")
    if user_title != reference_title and isinstance(document[1], list) and len(document[1]) > 1:
        document[1][1][0] = localized_text_record(user_title)

    if not same_xml_section(root.find("Events"), reference_root.find("Events")):
        document[4] = action_records(events_from_xml(root))

    root_pages = root.findall("./Pages/Page")
    ref_root_pages = reference_root.findall("./Pages/Page")
    if (
        [p.get("name") or "" for p in root_pages] != [p.get("name") or "" for p in ref_root_pages]
        or [get_multilang_text(p, "Title") for p in root_pages] != [get_multilang_text(p, "Title") for p in ref_root_pages]
    ):
        root_panel_info = form_root_panel_info(document[1])
        if root_panel_info is None or not patch_panel_pages_info(root_panel_info, root, reference_root, is_root=True):
            return None

    attribute_type_patterns: dict[str, list[object]] = {}
    attribute_slots: dict[str, str] = {}
    for attribute in root.findall("./Attributes/Attribute"):
        name = attribute.get("name", "")
        if not name:
            continue
        attribute_type_patterns[name] = type_pattern_from_xml(attribute)
        slot = attribute.get("slot") or attribute.get("id")
        if slot:
            attribute_slots[name] = slot
    control_ids_by_name = {
        element.get("name", ""): element.get("id", "")
        for element in root.iter()
        if control_type_from_xml_tag(element.tag) and element.get("name") and element.get("id")
    }

    reference_controls = {
        (child.tag, child.get("name") or ""): child
        for page in reference_root.findall("./Pages/Page")
        for child in page
        if control_type_from_xml_tag(child.tag)
    }
    reference_order = [
        (child.tag, child.get("name") or "")
        for page in reference_root.findall("./Pages/Page")
        for child in page
        if control_type_from_xml_tag(child.tag)
    ]
    children_table = document[1][2][2]
    if not isinstance(children_table, list):
        return None
    records_by_key: dict[tuple[str, str], object] = {}
    for index, key in enumerate(reference_order):
        if index + 1 < len(children_table):
            records_by_key[key] = children_table[index + 1]

    new_children: list[object] = []
    for page in root.findall("./Pages/Page"):
        for child in page:
            if not control_type_from_xml_tag(child.tag):
                continue
            key = (child.tag, child.get("name") or "")
            reference = reference_controls.get(key)
            original = records_by_key.get(key)
            if reference is not None and original is not None and same_xml_section(child, reference):
                new_children.append(copy.deepcopy(original))
                continue
            if reference is not None and original is not None:
                patched_record = patch_control_record(
                    copy.deepcopy(original),
                    child,
                    reference,
                    asset_root,
                    attribute_type_patterns,
                    attribute_slots,
                    control_ids_by_name,
                )
                if patched_record is not None:
                    new_children.append(patched_record)
                    continue
            record = control_stream_from_xml(
                child,
                asset_root,
                attribute_type_patterns,
                attribute_slots,
                {},
                control_ids_by_name,
            )
            if record is None:
                return None
            new_children.append(record)

    children_table[:] = [str(len(new_children)), *new_children]

    if attributes_changed:
        reference_attributes = {
            attribute.get("name"): attribute
            for attribute in reference_root.findall("./Attributes/Attribute")
            if attribute.get("name")
        }
        original_table = document[2] if len(document) > 2 else None
        original_records: dict[str, list[object]] = {}
        if isinstance(original_table, list) and len(original_table) > 2 and isinstance(original_table[2], list):
            for record in original_table[2][1:]:
                if isinstance(record, list) and len(record) >= 5:
                    name_index = 3 if len(record) == 5 else 4
                    original_records[clean_token(record[name_index])] = record
        field_count = len(next(iter(original_records.values()))) if original_records else 6
        any_saved = any(
            (attribute.get("saveValue") or "").strip().lower() in {"true", "1"}
            for attribute in root.findall("./Attributes/Attribute")
        )
        upgrade_compact_to_extended = field_count == 5 and any_saved

        new_records: list[object] = []
        for attribute in root.findall("./Attributes/Attribute"):
            name = attribute.get("name")
            if not name:
                continue
            reference = reference_attributes.get(name)
            original = original_records.get(name)
            if reference is not None and original is not None and same_xml_section(attribute, reference):
                kept = copy.deepcopy(original)
                if upgrade_compact_to_extended and len(kept) == 5:
                    kept = [kept[0], kept[1], "0", kept[2], kept[3], kept[4]]
                new_records.append(kept)
                continue
            record = attribute_record_from_xml(attribute)
            if field_count == 5 and not upgrade_compact_to_extended and len(record) == 6:
                # Compact record: [id], flag, "form attribute" marker, name, type.
                # Real compact forms keep the flag at "0"; the extended record
                # carries saveValue separately and a "1" flag.
                record = [record[0], "0", record[3], record[4], record[5]]
            elif upgrade_compact_to_extended and len(record) == 6:
                # Upgrading compact form attribute table when saveValue="true" is introduced:
                # saved attributes keep save_value="1" at index 2; unsaved use flag="0", save="0".
                if record[2] != "1":
                    record[1] = "0"
            new_records.append(record)

        marker = copy.deepcopy(original_table[0]) if isinstance(original_table, list) and original_table else ["1"]
        slots = [
            int(str(record[0][0]))
            for record in new_records
            if isinstance(record[0], list) and str(record[0][0]).isdigit()
        ]
        slot_count = str(max(slots) + 1) if slots else "0"
        expanded_records = [
            record
            if len(record) >= 6
            else [record[0], record[1], ["0"], record[2], record[3], record[4]]
            for record in new_records
        ]
        link_table = attribute_link_table(
            expanded_records,
            new_children,
            collect_explicit_data_links(root),
        )
        document[2] = [marker, slot_count, [str(len(new_records)), *new_records], link_table]

    return serialize_source(base)


def control_child_elements(element: ET.Element) -> list[ET.Element]:
    """Return nested control elements of a container control."""

    # A panel can contain both pages and children outside their page ranges.
    containers = [element]
    if element.tag == "Panel":
        containers.extend(element.findall("./Pages/Page"))
    return [child for parent in containers for child in parent if control_type_from_xml_tag(child.tag)]


def control_record_name(record: object) -> str:
    if not isinstance(record, list):
        return ""
    for child in record:
        if isinstance(child, list) and child and str(child[0]) == "14" and len(child) > 1:
            return clean_token(child[1])
    return ""


def control_record_children_table(record: object, expected_names: set[str] | None = None) -> list[object] | None:
    """Find the nested control table inside a raw control record."""

    if not isinstance(record, list):
        return None
    best: list[object] | None = None
    best_score = -1
    for child in record:
        if not isinstance(child, list) or len(child) < 2:
            continue
        if not str(child[0]).isdigit():
            continue
        items = child[1:]
        names = {control_record_name(item) for item in items if control_record_name(item)}
        if not names or len(items) != int(str(child[0])):
            continue
        if expected_names is not None and not (names <= expected_names or expected_names <= names):
            continue
        score = len(names & expected_names) if expected_names else len(names)
        if score > best_score:
            best = child
            best_score = score
    return best


def panel_child_placements(element: ET.Element) -> dict[int, tuple[int | None, int | None, tuple[str, str] | None]]:
    """Map ``id(child)`` -> ``(page_index, page_order, parent_size)`` for Panel pages."""

    if element.tag != "Panel":
        return {}
    parent_size = position_size(element.find("Position"))
    placements: dict[int, tuple[int | None, int | None, tuple[str, str] | None]] = {}
    for page_index, page in enumerate(element.findall("./Pages/Page")):
        order = 0
        for child in page:
            if control_type_from_xml_tag(child.tag):
                placements[id(child)] = (page_index, order, parent_size)
                order += 1
    return placements


def panel_without_page_content(element: ET.Element) -> bytes:
    """Serialize Panel stripping nested controls, Pages, and PagesRepresentation."""

    clone = clone_without_blank_text(element)
    for node in list(clone):
        if node.tag in ("Pages", "PagesRepresentation") or control_type_from_xml_tag(node.tag):
            clone.remove(node)
    return ET.tostring(clone)


def find_panel_state_index(info: list[object]) -> int | None:
    for idx, node in enumerate(info):
        if (
            isinstance(node, list)
            and len(node) >= 2
            and clean_token(node[0]) == "1"
            and clean_token(node[1]).isdigit()
            and any(isinstance(st, list) and st and clean_token(st[0]) in {"3", "4", "5", "6"} for st in node[2:])
        ):
            return idx
    return None


def patch_panel_pages_info(
    info: list[object],
    element: ET.Element,
    reference_element: ET.Element,
    *,
    is_root: bool = False,
) -> bool:
    """Update Panel / FormRootPanel page states, titles, representation, and layouts in place."""

    pages = element.findall("./Pages/Page")
    ref_pages = reference_element.findall("./Pages/Page")
    if not pages:
        return False
    state_idx = find_panel_state_index(info)
    if state_idx is None:
        return False

    if not is_root and state_idx >= 2:
        if (element.findtext("PagesRepresentation") or "") != (reference_element.findtext("PagesRepresentation") or ""):
            info[state_idx - 2] = panel_pages_representation_code(element, default="1")

    state_table = info[state_idx]
    assert isinstance(state_table, list)
    old_states = [st for st in state_table[2:] if isinstance(st, list)]
    if not old_states:
        return False
    states_by_name: dict[str, list[object]] = {}
    for st in old_states:
        sname = clean_token(st[6]) if len(st) > 6 else ""
        if sname:
            states_by_name[sname] = st

    names = [p.get("name") or "Страница1" for p in pages]
    previous = {p.get("name"): p for p in ref_pages}
    if len(set(names)) != len(names) or len(previous) != len(ref_pages):
        raise ValueError("Duplicate page name")
    new_states = []
    for page, pname in zip(pages, names):
        matched = states_by_name.get(pname)
        state = copy.deepcopy(matched if matched is not None else old_states[0])
        prior = previous.get(pname)
        if prior is None or not same_xml_section(page.find("Title"), prior.find("Title")):
            state[1] = update_caption(state[1] if matched is not None else None,
                                      get_multilang_text(page, "Title") or pname)
        if matched is None and len(state) > 6:
            state[6] = quote_atom(pname)
        if (page.get("styleMode") is not None and len(state) > 2
                and isinstance(state[2], list) and len(state[2]) > 6):
            state[2][6] = page.get("styleMode")
        new_states.append(state)

    if names != list(previous):
        pos_idx = state_idx + 4
        if pos_idx >= len(info) or not str(info[pos_idx]).isdigit():
            raise ValueError("Unknown page layout count")
        end = pos_idx + 1 + int(info[pos_idx])
        records = info[pos_idx + 1:end]
        if end > len(info) or any(not isinstance(r, list) or len(r) < 6
                                  or not str(r[5]).isdigit() for r in records):
            raise ValueError("Incomplete page guide list")
        # A single layout can be shared by all tabs. Otherwise remap every
        # guide by its own page, including custom guides and interleaved rows.
        def unscoped(row):
            # Custom guides may have a sentinel instead of a page number.
            return len(row) == 9 and row[0] == "2" and row[4:6] == ["0", "2147483647"]

        indexed = {int(r[5]) for r in records if not unscoped(r)}
        if indexed and not (indexed == {0} and len(ref_pages) > 1):
            old_names = list(previous)
            if not indexed.issubset(range(len(old_names))):
                raise ValueError("Page guide outside the original page list")
            order = {name: i for i, name in enumerate(names)}
            updated = []
            for row in records:
                if unscoped(row):
                    updated.append(row)
                    continue
                name = old_names[int(row[5])]
                if name in order:
                    row = row.copy()
                    row[5] = str(order[name])
                    updated.append(row)
            template = [r for r in records if r[5] == "0" and r[4] in ("1", "2", "3", "4")]
            for index, name in enumerate(names):
                if name not in previous:
                    if sorted(r[4] for r in template) != ["1", "2", "3", "4"]:
                        raise ValueError("Missing reference page guides")
                    for row in template:
                        row = row.copy()
                        row[5] = str(index)
                        updated.append(row)
            # The marker array may contain control IDs as well as sentinel values.
            tail = info[end + 1:end + 1 + len(old_names)]
            if (len(tail) == len(old_names) and all(isinstance(v, str) and v.isdigit() for v in tail)
                    and info[end] in ("0", "1")):
                markers = dict(zip(old_names, tail))
                info[end + 1:end + 1 + len(old_names)] = [markers.get(n, "4294967295") for n in names]
            info[pos_idx:end] = [str(len(updated)), *updated]
    state_table[:] = ["1", str(len(new_states)), *new_states]
    return True


def patch_child_geometry_page(record: list[object], page_index: int | None, page_order: int | None) -> None:
    if page_index is None:
        return
    geom = control_geometry_record(record)
    if geom is None or len(geom) < 19:
        return
    cursor = 12
    for _ in range(4):
        if cursor >= len(geom) or isinstance(geom[cursor], list):
            cursor = -1
            break
        try:
            seg_count = int(clean_token(geom[cursor]))
        except ValueError:
            cursor = -1
            break
        cursor += 1 + max(seg_count, 0)
    if 0 <= cursor and cursor + 7 <= len(geom) and not any(isinstance(v, list) for v in geom[cursor:]):
        if len(geom[cursor:]) >= 5 and clean_token(geom[-1]).isdigit() and clean_token(geom[-2]) == clean_token(geom[-1]):
            geom[-2] = str(page_index)
            geom[-1] = str(page_index)
            if page_order is not None and len(geom) >= 4:
                geom[-4] = str(page_order)
                geom[-3] = str(page_order + 1)
            return
    if clean_token(geom[18]).isdigit():
        geom[18] = str(page_index)
        if page_order is not None and len(geom) > 19 and clean_token(geom[19]).isdigit():
            geom[19] = str(page_order)


def patch_panel_page_titles(record: object, element: ET.Element, reference_element: ET.Element) -> bool:
    """Update Panel page states/titles/layouts in place."""

    if not isinstance(record, list) or len(record) <= 2 or not isinstance(record[2], list) or len(record[2]) <= 1:
        return False
    info = record[2][1]
    if not isinstance(info, list):
        return False
    return patch_panel_pages_info(info, element, reference_element, is_root=False)


def control_without_leaf_patchables(element: ET.Element) -> bytes:
    clone = clone_without_blank_text(element)
    common = {"Title", "ToolTip", "Visible", "Position", "Events"}
    specific: dict[str, set[str]] = {
        "InputField": {
            "ReadOnly", "EditMode", "ChoiceMode", "PasswordMode", "ChoiceListButton",
            "ChoiceButton", "OpenButton", "MaxLength", "ClearButton", "MultiLine",
            "Shortcut", "AutoMarkIncomplete", "AutoSelectIncomplete", "IncompleteChoiceMode",
        },
        "Button": {"DefaultButton", "DefaultAction", "PicturePosition", "Shortcut", "MultiLine"},
        "GroupBox": {"ShowTitle", "Border", "Representation"},
        "LabelDecoration": {"Hyperlink", "DefaultAction", "TextColor", "BackColor", "Font"},
        "ChoiceField": {"AutoMarkIncomplete", "ReadOnly", "ChoiceButton", "ClearButton", "OpenButton", "CreateButton", "EditButton"},
        "CheckBox": set(),
    }
    drop = common | specific.get(element.tag, set())
    for tag in drop:
        for child in list(clone.findall(tag)):
            clone.remove(child)
    return ET.tostring(clone)


def patch_position(record: object, element: ET.Element, reference: ET.Element) -> bool:
    pos = element.find("Position")
    old = reference.find("Position")
    if same_xml_section(pos, old):
        return True
    geom = control_geometry_record(record)
    if geom is None or pos is None or old is None:
        return False
    for index, start, end, size in ((1, "left", "right", "width"), (2, "top", "bottom", "height")):
        origin = pos.get(start, str(geom[index]))
        edge = pos.get(end)
        extent = pos.get(size)
        # Dumps contain both edges and extents. Respect an explicitly edited edge.
        if extent is not None and (edge is None or (edge == old.get(end) and extent != old.get(size))):
            edge = str(int(origin) + int(extent))
        geom[index] = origin
        if edge is not None:
            geom[index + 2] = edge
    if not same_xml_section(pos.find("Bindings"), old.find("Bindings")):
        # Counted dimension records share the tail with page and layout data.
        # Editing one edge must never rewrite that tail as four fixed slots.
        delta = ET.Element("Position")
        changes = ET.SubElement(delta, "Bindings")
        for tag in ("Binding", "DimensionBinding"):
            current = pos.findall("Bindings/" + tag)
            previous = old.findall("Bindings/" + tag)
            if len(current) != len(previous):
                return False
            for binding, original in zip(current, previous):
                if same_xml_section(binding, original):
                    continue
                if tag == "DimensionBinding" and pos.get("dimensionProfile"):
                    # Replace a counted tail only if this profile reproduces
                    # the complete original, including page placement.
                    kind = control_type_from_xml_tag(element.tag) or element.tag
                    before = geometry_stream_from_xml(kind, old)
                    after = geometry_stream_from_xml(kind, pos)
                    if before[12:] != geom[12:] or len(after) != len(before):
                        return False
                    geom[12:] = after[12:]
                    break
                changes.append(binding)
        apply_geometry_bindings_to_raw(delta, geom)
    return True


def patch_leaf_control_record(
    record: object,
    element: ET.Element,
    reference_element: ET.Element,
) -> object | None:
    """Patch leaf control fields in place, preserving compact profiles and data links."""

    if element.tag == "CommandBar" and element.findtext("Autofill") != reference_element.findtext("Autofill"):
        old = copy.deepcopy(reference_element)
        if old.find("Autofill") is not None and element.find("Autofill") is not None:
            old.find("Autofill").text = element.findtext("Autofill")
            if same_xml_section(old, element):
                info = record[2][1]
                if not isinstance(info, list) or len(info) < 7 or info[3] not in ("0", "1"):
                    raise ValueError("Unsupported command bar profile")
                info[3] = bool_record_from_xml(element, "Autofill", default=True)
                return record
    if element.tag in ("RadioButton", *RANGE_SLOTS):
        fields = ("SelectedValue",) if element.tag == "RadioButton" else RANGE_SLOTS[element.tag]
        if any(not same_xml_section(element.find(f), reference_element.find(f)) for f in fields):
            def remaining(node):
                clone = copy.deepcopy(node)
                for child in list(clone):
                    if child.tag in fields:
                        clone.remove(child)
                return clone
            if not same_xml_section(remaining(element), remaining(reference_element)):
                raise ValueError("Apply scalar and structural edits to this control separately")
            patch_special(record, element, reference_element)
            return record
    if element.tag not in {"InputField", "Button", "GroupBox", "LabelDecoration", "ChoiceField", "CheckBox"}:
        return None
    if not isinstance(record, list) or len(record) < 5 or not isinstance(record[2], list):
        return None
    if control_without_leaf_patchables(element) != control_without_leaf_patchables(reference_element):
        return None

    # BaseInfo & Title & Visible & ToolTip
    base = find_base_info_record(record[2])
    if element.tag == "LabelDecoration":
        from .ordinary_stream import color_record_from_xml, font_record_from_xml
        for tag, slot in (("BackColor", 2), ("TextColor", 3), ("Font", 4)):
            if not same_xml_section(element.find(tag), reference_element.find(tag)):
                if base is None:
                    raise ValueError("Unsupported label style profile")
                base[slot] = (font_record_from_xml(element.find(tag)) if tag == "Font"
                              else color_record_from_xml(element, tag))
    if base is not None:
        if (element.findtext("Visible") or "") != (reference_element.findtext("Visible") or ""):
            val = (element.findtext("Visible") or "").strip().lower()
            base[1] = "0" if val in {"false", "0"} else "1"
        new_tip = get_multilang_text(element, "ToolTip")
        if new_tip != get_multilang_text(reference_element, "ToolTip") and len(base) > 12:
            base[12] = localized_text_record(new_tip) if new_tip else ["1", "0"]

    new_title = get_multilang_text(element, "Title")
    if new_title != get_multilang_text(reference_element, "Title") or (
        element.tag == "GroupBox" and (element.findtext("ShowTitle") or "") != (reference_element.findtext("ShowTitle") or "")
    ):
        info = record[2]
        if element.tag in {"Button", "GroupBox", "LabelDecoration"} and len(info) > 1 and isinstance(info[1], list) and len(info[1]) > 2:
            if element.tag == "GroupBox" and (element.findtext("ShowTitle") or "").strip().lower() in {"false", "0"}:
                info[1][2] = ["1", "0"]
            else:
                info[1][2] = update_caption(info[1][2], new_title or element.get("name") or "")
        elif element.tag == "CheckBox" and len(info) > 1 and isinstance(info[1], list) and info[1] and isinstance(info[1][0], list) and len(info[1][0]) > 2:
            info[1][0][2] = update_caption(info[1][0][2], new_title or element.get("name") or "")

    if not patch_position(record, element, reference_element):
        return None

    # Events on leaf controls (trailing list in record[2])
    control_type = control_type_from_xml_tag(element.tag)
    if not same_xml_section(element.find("Events"), reference_element.find("Events")):
        info = record[2]
        slot = 4 if element.tag == "InputField" else -1
        if (info and slot < len(info) and isinstance(info[slot], list) and info[slot]
                and clean_token(info[slot][0]).isdigit()):
            info[slot] = action_records(event_table_from_xml(element.find("Events"), control_type))
        else:
            return None

    # Control-specific slots
    if element.tag == "InputField":
        info = record[2]
        iinfo = info[2][0] if len(info) > 2 and isinstance(info[2], list) and info[2] and isinstance(info[2][0], list) else None
        if iinfo is None or len(iinfo) < 38:
            return None
        for tag, slot_idx, default in (
            ("PasswordMode", 5, False),
            ("ChoiceListButton", 6, False),
            ("ChoiceButton", 7, False),
            ("OpenButton", 8, False),
            ("ReadOnly", 13, False),
            ("ClearButton", 23, True),
            ("MultiLine", 26, False),
            ("AutoMarkIncomplete", 35, False),
            ("AutoSelectIncomplete", 36, False),
        ):
            if (element.findtext(tag) or "") != (reference_element.findtext(tag) or ""):
                iinfo[slot_idx] = bool_record_from_xml(element, tag, default=default)
        for tag, slot_idx, default in (("EditMode", 3, "0"), ("ChoiceMode", 4, "1"), ("MaxLength", 14, "0"), ("IncompleteChoiceMode", 37, "0")):
            if (element.findtext(tag) or "") != (reference_element.findtext(tag) or ""):
                iinfo[slot_idx] = text_or_default(element, tag, default)
        if (element.findtext("Shortcut") or "") != (reference_element.findtext("Shortcut") or ""):
            iinfo[33] = shortcut_record_from_xml(element)

    elif element.tag == "Button":
        binfo = record[2][1] if len(record[2]) > 1 and isinstance(record[2][1], list) else None
        meta = control_metadata_record(record)
        if binfo is None or len(binfo) < 11:
            return None
        if (element.findtext("PicturePosition") or "") != (reference_element.findtext("PicturePosition") or ""):
            pic_pos = (element.findtext("PicturePosition") or "").strip().lower()
            binfo[6] = {"left": "0", "лево": "0", "right": "1", "право": "1", "top": "2", "верх": "2", "bottom": "3", "низ": "3"}.get(
                pic_pos, pic_pos if pic_pos.isdigit() else "0"
            )
        if (element.findtext("Shortcut") or "") != (reference_element.findtext("Shortcut") or ""):
            binfo[9] = shortcut_record_from_xml(element)
        if (element.findtext("MultiLine") or "") != (reference_element.findtext("MultiLine") or ""):
            binfo[10] = bool_record_from_xml(element, "MultiLine", default=False)
        if meta is not None and len(meta) > 5:
            if (
                (element.findtext("DefaultButton") or "") != (reference_element.findtext("DefaultButton") or "")
                or (element.findtext("DefaultAction") or "") != (reference_element.findtext("DefaultAction") or "")
            ):
                is_def = bool_record_from_xml(element, "DefaultButton", default=False) == "1" or bool_record_from_xml(element, "DefaultAction", default=False) == "1"
                meta[5] = "1" if is_def else "0"

    elif element.tag == "GroupBox":
        ginfo = record[2][1] if len(record[2]) > 1 and isinstance(record[2][1], list) else None
        if ginfo is not None and len(ginfo) > 3 and isinstance(ginfo[3], list) and len(ginfo[3]) > 3:
            if (element.findtext("Border") or "") != (reference_element.findtext("Border") or "") or (
                (element.findtext("Representation") or "") != (reference_element.findtext("Representation") or "")
            ):
                ginfo[3][3] = group_box_border_code(element, "6")

    elif element.tag == "LabelDecoration":
        linfo = record[2][1] if len(record[2]) > 1 and isinstance(record[2][1], list) else None
        meta = control_metadata_record(record)
        if linfo is not None and len(linfo) > 5 and (element.findtext("Hyperlink") or "") != (reference_element.findtext("Hyperlink") or ""):
            linfo[5] = bool_record_from_xml(element, "Hyperlink", default=False)
        if meta is not None and len(meta) > 4 and (element.findtext("DefaultAction") or "") != (reference_element.findtext("DefaultAction") or ""):
            meta[4] = bool_record_from_xml(element, "DefaultAction", default=False)

    elif element.tag == "ChoiceField":
        cinfo = record[2][1] if len(record[2]) > 1 and isinstance(record[2][1], list) else None
        if cinfo is None or len(cinfo) < 28:
            return None
        for tag, slot_idx, default in (
            ("AutoMarkIncomplete", 4, True),
            ("ReadOnly", 12, False),
            ("ChoiceButton", 23, True),
            ("ClearButton", 24, True),
            ("OpenButton", 25, False),
        ):
            if (element.findtext(tag) or "") != (reference_element.findtext(tag) or ""):
                cinfo[slot_idx] = bool_record_from_xml(element, tag, default=default)
        if not isinstance(cinfo[26], list):
            if (element.findtext("CreateButton") or "") != (reference_element.findtext("CreateButton") or ""):
                cinfo[26] = bool_record_from_xml(element, "CreateButton", default=False)
            if (element.findtext("EditButton") or "") != (reference_element.findtext("EditButton") or ""):
                cinfo[27] = bool_record_from_xml(element, "EditButton", default=False)

    return record


def patch_control_record(
    record: object,
    element: ET.Element,
    reference_element: ET.Element,
    asset_root: Path | None,
    attribute_type_patterns: dict[str, list[object]],
    attribute_slots: dict[str, str],
    control_ids_by_name: dict[str, str],
) -> object | None:
    """Patch changed descendants of a control while keeping its own profile."""

    if same_xml_section(element, reference_element):
        return copy.deepcopy(record)
    if element.tag == "Table":
        patched_table = patch_table_record(copy.deepcopy(record), element, reference_element, asset_root)
        if patched_table is not None:
            return patched_table
        return None
    if element.tag == "Panel":
        if panel_without_page_content(element) != panel_without_page_content(reference_element):
            return None
        if element.find("Pages") is not None or reference_element.find("Pages") is not None:
            if not patch_panel_page_titles(record, element, reference_element):
                return None
        elif element.findtext("PagesRepresentation") != reference_element.findtext("PagesRepresentation"):
            return None
    children_xml = control_child_elements(element)
    ref_children_list = control_child_elements(reference_element)
    ref_names = {child.get("name") or "" for child in ref_children_list if child.get("name")}
    xml_names = {child.get("name") or "" for child in children_xml if child.get("name")}
    if not children_xml and not ref_names:
        return patch_leaf_control_record(record, element, reference_element)
    table = control_record_children_table(record, xml_names | ref_names if (xml_names or ref_names) else None)
    if table is None:
        return None
    reference_children = {
        (child.tag, child.get("name") or ""): child for child in ref_children_list
    }
    placements = panel_child_placements(element)
    ref_placements = panel_child_placements(reference_element)

    new_children: list[object] = []
    xml_children = {child.get("name") or "": child for child in children_xml}
    handled: set[str] = set()
    for original_child in table[1:]:
        name = control_record_name(original_child)
        child_element = xml_children.get(name)
        if child_element is None:
            # A record absent from the reference XML was never offered for deletion.
            if name not in ref_names:
                new_children.append(copy.deepcopy(original_child))
            continue
        handled.add(name)
        reference_child = reference_children.get((child_element.tag, name))
        new_place = placements.get(id(child_element), (None, None, None))
        old_place = ref_placements.get(id(reference_child), (None, None, None)) if reference_child is not None else (None, None, None)
        if reference_child is not None and same_xml_section(child_element, reference_child):
            kept_child = copy.deepcopy(original_child)
            if new_place[:2] != old_place[:2] and isinstance(kept_child, list):
                patch_child_geometry_page(kept_child, new_place[0], new_place[1])
            new_children.append(kept_child)
            continue
        patched = None
        if reference_child is not None:
            patched = patch_control_record(
                copy.deepcopy(original_child),
                child_element,
                reference_child,
                asset_root,
                attribute_type_patterns,
                attribute_slots,
                control_ids_by_name,
            )
            if isinstance(patched, list) and new_place[:2] != old_place[:2]:
                patch_child_geometry_page(patched, new_place[0], new_place[1])
        if patched is None:
            page_index, page_order, parent_size = placements.get(id(child_element), (None, None, None))
            patched = control_stream_from_xml_with_page(
                child_element,
                asset_root,
                attribute_type_patterns,
                attribute_slots,
                {},
                page_index,
                page_order,
                parent_size,
                control_ids_by_name=control_ids_by_name,
            )
        if patched is None:
            return None
        new_children.append(patched)

    for child_element in children_xml:
        if (child_element.get("name") or "") in handled:
            continue
        page_index, page_order, parent_size = placements.get(id(child_element), (None, None, None))
        record_child = control_stream_from_xml_with_page(
            child_element,
            asset_root,
            attribute_type_patterns,
            attribute_slots,
            {},
            page_index,
            page_order,
            parent_size,
            control_ids_by_name=control_ids_by_name,
        )
        if record_child is None:
            return None
        new_children.append(record_child)

    table[:] = [str(len(new_children)), *new_children]
    return record


def table_column_body(record: object) -> list[object] | None:
    unwrapped = unwrap_table_column(record)
    return unwrapped[4] if unwrapped is not None else None


def table_column_name(record: object) -> str:
    body = table_column_body(record)
    if not body:
        return ""
    if len(body) > 30:
        return clean_token(body[30])
    if len(body) > 1:
        item = body[1]
        if isinstance(item, list) and len(item) >= 3 and isinstance(item[2], list) and len(item[2]) >= 2:
            return clean_token(item[2][1])
    return ""


def table_columns_container(record: object) -> list[object] | None:
    """Find the column container inside a raw Table record."""

    if not isinstance(record, list) or len(record) <= 2:
        return None
    info = record[2]
    if not isinstance(info, list) or len(info) <= 2:
        return None
    holder = info[2]
    if not isinstance(holder, list) or len(holder) <= 1:
        return None
    view = holder[1]
    if not isinstance(view, list):
        return None
    for candidate in view:
        if not isinstance(candidate, list) or not candidate or not str(candidate[0]).isdigit():
            continue
        columns = [item for item in candidate[1:] if table_column_name(item)]
        if columns and len(columns) == int(str(candidate[0])):
            return candidate
    if len(view) > 23 and isinstance(view[23], list) and view[23] == ["0"]:
        return view[23]
    return None


def patch_table_column(
    record: object,
    element: ET.Element,
    reference: ET.Element,
    index: int = 0,
    asset_root: Path | None = None,
) -> object | None:
    """Patch column fields in place, keeping the original column profile."""

    unwrapped = unwrap_table_column(record)
    if unwrapped is None:
        return None
    body = unwrapped[4]
    if len(body) < 35 or not isinstance(record, list) or len(record) < 2 or not isinstance(record[1], list):
        return None
    wrapper = record[1]

    el_type = element.find("Type")
    ref_type = reference.find("Type")
    type_changed = not same_xml_section(el_type, ref_type)
    editor_changed = (element.findtext("EditorControl") or "") != (reference.findtext("EditorControl") or "")
    datapath_changed = (element.findtext("DataPath") or "") != (reference.findtext("DataPath") or "")

    if editor_changed:
        editor_raw = (element.findtext("EditorControl") or "").strip() or "InputField"
        editor_type = control_type_from_xml_tag(editor_raw) or editor_raw
        if len(body) > 38:
            body[38] = ORDINARY_CONTROL_GUID_BY_TYPE.get(editor_type, ORDINARY_CONTROL_GUID_BY_TYPE["InputField"])
    else:
        raw_editor = ORDINARY_CONTROL_CLASS_BY_GUID.get(clean_token(body[38]).lower(), "InputField") if len(body) > 38 else "InputField"
        editor_type = raw_editor or "InputField"

    descriptor_changed = not same_xml_section(element.find("ValueDescriptor"), reference.find("ValueDescriptor"))
    changed_flags = [
        tag for tag in COLUMN_INPUT_FLAGS
        if element.find(tag) is not None and element.findtext(tag) != reference.findtext(tag)
    ]
    events_changed = not same_xml_section(element.find("Events"), reference.find("Events"))
    list_changed = any(
        not same_xml_section(element.find(tag), reference.find(tag))
        for tag in ("ChoiceList", "ChoiceListMode")
    )
    descriptor = reference.findtext("ValueDescriptor")
    # Older dumps contained just the opaque descriptor, with no editor children.
    if descriptor and not descriptor_changed and element.find("Events") is None:
        if not all(element.find(tag) is not None for tag in COLUMN_INPUT_FLAGS):
            events_changed = False
    options_changed = list_changed or bool(changed_flags) or events_changed
    if (options_changed and descriptor and editor_type == "InputField"
            and not (type_changed or editor_changed or descriptor_changed or list_changed)):
        decoded = decode_column_input(descriptor)
        if decoded is None:
            raise ValueError(f"Unknown column editor format: {element.get('name')}")
        stream, trailer = decoded
        for tag in changed_flags:
            stream[2][0][COLUMN_INPUT_FLAGS[tag]] = bool_record_from_xml(element, tag, default=tag == "ClearButton")
        if events_changed:
            if len(stream[4]) != len(reference.findall("Events/Event")) + 1:
                raise ValueError(f"Some editor events cannot be changed: {element.get('name')}")
            stream[4] = action_records(events_from_xml(element, "TableColumn"))
        body[39][0][0] = compress_table_column_value_payload(stream, trailer)
        options_changed = False
    if type_changed or editor_changed or options_changed or descriptor_changed:
        if len(body) <= 39:
            return None
        pattern = table_column_type_pattern_from_xml(element)
        if type_changed:
            body[35] = table_column_pattern_record_from_xml(element, pattern)
        # A descriptor inherited from the dump describes the previous editor.
        # An explicitly supplied replacement still takes precedence.
        editor = element
        if not descriptor_changed and element.find("ValueDescriptor") is not None:
            editor = copy.deepcopy(element)
            editor.remove(editor.find("ValueDescriptor"))
        payload = table_column_value_payload_from_xml(editor, pattern, editor_type=editor_type)
        body[39] = [[payload], "0"]

    if datapath_changed:
        new_dp = (element.findtext("DataPath") or "").strip()
        is_direct_wrapper = len(wrapper) > 1 and isinstance(wrapper[1], list) and len(wrapper[1]) > 35 and isinstance(wrapper[1][0], str) and clean_token(wrapper[1][0]).isdigit()
        if is_direct_wrapper or clean_token(wrapper[0]) == "1" or len(wrapper) <= 2:
            return None
        wrapper[2] = quote_atom(new_dp)
        if len(wrapper) > 3 and new_dp:
            wrapper[3] = '""'

    # Reuse the new-column writer for defaults and encodings. Copy only fields
    # explicitly changed in XML, never the entire generated platform profile.
    changed = [
        slot for tag, slot in (
            ("Title", 1), ("Width", 4), ("Style", 9), ("Picture", 11),
            ("TextColor", 17), ("Font", 22), ("Visible", 25), ("ReadOnly", 9), ("Location", 26),
            ("ColumnKind", 27), ("CheckMode", 28), ("OutputMode", 29),
            ("PresentationIndex", 32), ("UsePicture", 33), ("Format", 34),
            ("DataPathMode", 37),
        )
        if not same_xml_section(element.find(tag), reference.find(tag))
    ]
    if element.get("order") != reference.get("order"):
        changed.append(5)
    if changed:
        generated = table_column_body(table_column_record(element, index, asset_root))
        if generated is None or max(changed) >= min(len(body), len(generated)):
            return None
        for slot in changed:
            set_column_slot(body, slot, generated[slot])
    return record


def table_without_patchable_sections(element: ET.Element) -> bytes:
    clone = clone_without_blank_text(element)
    # Keep layout metadata in the comparison. Edge edits use patch_position.
    position = clone.find("Position")
    if position is not None:
        for key in ("left", "top", "right", "bottom", "width", "height"):
            position.attrib.pop(key, None)
        bindings = position.find("Bindings")
        if bindings is not None:
            for binding in list(bindings):
                if binding.tag in {"Binding", "DimensionBinding"}:
                    bindings.remove(binding)
    for tag in (
        "Columns",
        "Visible",
        "ReadOnly",
        "AutoMarkIncomplete",
        "AllowChangeRows",
        "ViewProfile",
        "Header",
        "Footer",
        "HorizontalLines",
        "VerticalLines",
        "AlternateRowColors",
        "AutoInsertNewRow",
        "AllowDrag",
        "AllowDragStart",
        "AllowColumnSetup",
        "AllowChangeColumnOrder",
        "HorizontalScrollBar",
        "VerticalScrollBar",
        "InputRowsMode",
        "SelectionMode",
        "Events",
    ):
        child = clone.find(tag)
        if child is not None:
            clone.remove(child)
    return ET.tostring(clone)


def patch_table_record(
    record: object,
    element: ET.Element,
    reference_element: ET.Element,
    asset_root: Path | None = None,
) -> object | None:
    if table_without_patchable_sections(element) != table_without_patchable_sections(reference_element):
        return None
    if not isinstance(record, list) or len(record) <= 2 or not isinstance(record[2], list):
        return None
    if not patch_position(record, element, reference_element):
        return None
    info = record[2]
    if len(info) > 2 and isinstance(info[2], list) and len(info[2]) > 1:
        base = info[2][0]
        view = info[2][1]
        if isinstance(base, list) and len(base) > 1 and (element.findtext("Visible") or "") != (reference_element.findtext("Visible") or ""):
            val = (element.findtext("Visible") or "").strip().lower()
            base[1] = "0" if val in {"false", "0"} else "1"
        if isinstance(view, list):
            if len(view) > 1 and any(
                (element.findtext(tag) or "") != (reference_element.findtext(tag) or "")
                for tag in ("ViewProfile", "ReadOnly", *(t for _, t, _ in TABLE_VIEW_PROFILE_BITS))
            ):
                base_vp = (
                    element.findtext("ViewProfile")
                    or reference_element.findtext("ViewProfile")
                    or clean_token(view[1])
                )
                temp_el = copy.deepcopy(element)
                if not (temp_el.findtext("ViewProfile") or "").strip() and base_vp.isdigit():
                    ET.SubElement(temp_el, "ViewProfile").text = base_vp
                view[1] = table_view_profile_from_xml(temp_el)
            if len(view) > 9 and (element.findtext("HorizontalScrollBar") or "") != (reference_element.findtext("HorizontalScrollBar") or ""):
                view[9] = table_enum_code(element, "HorizontalScrollBar", TABLE_SCROLLBAR_CODES, "2")
            if len(view) > 10 and (element.findtext("VerticalScrollBar") or "") != (reference_element.findtext("VerticalScrollBar") or ""):
                view[10] = table_enum_code(element, "VerticalScrollBar", TABLE_SCROLLBAR_CODES, "2")
            if len(view) > 13 and (element.findtext("InputRowsMode") or "") != (reference_element.findtext("InputRowsMode") or ""):
                view[13] = table_enum_code(element, "InputRowsMode", TABLE_INPUT_ROWS_MODE_CODES, "0")
            if len(view) > 14 and (element.findtext("ReadOnly") or "") != (reference_element.findtext("ReadOnly") or ""):
                val = (element.findtext("ReadOnly") or "").strip().lower()
                view[14] = "1" if val in {"true", "1"} else "0"
            if len(view) > 15 and (element.findtext("SelectionMode") or "") != (reference_element.findtext("SelectionMode") or ""):
                view[15] = table_enum_code(element, "SelectionMode", TABLE_SELECTION_MODE_CODES, "0")
            for row_tag in ("AllowChangeRows", "AutoMarkIncomplete"):
                if len(view) > 22 and (element.findtext(row_tag) or "") != (reference_element.findtext(row_tag) or ""):
                    val = (element.findtext(row_tag) or "").strip().lower()
                    view[22] = "0" if val in {"false", "0"} else "1"
    if not same_xml_section(element.find("Events"), reference_element.find("Events")) and len(info) > 4:
        info[4] = action_records(event_table_from_xml(element.find("Events"), "Table"))
    container = table_columns_container(record)
    if container is None:
        return None
    reference_columns = {
        column.get("name") or "": column for column in reference_element.findall("./Columns/Column")
    }
    original_columns = {
        table_column_name(column): column for column in container[1:] if table_column_name(column)
    }
    new_columns: list[object] = []
    for column in element.findall("./Columns/Column"):
        name = column.get("name") or ""
        reference = reference_columns.get(name)
        original = original_columns.get(name)
        if reference is not None and original is not None and same_xml_section(column, reference):
            new_columns.append(copy.deepcopy(original))
            continue
        if reference is not None and original is not None:
            patched = patch_table_column(copy.deepcopy(original), column, reference, len(new_columns), asset_root)
            if patched is not None:
                new_columns.append(patched)
                continue
            return None
        if original is None:
            generated = table_column_record(column, len(new_columns), asset_root)
            if generated is None:
                return None
            new_columns.append(generated)
            continue
        # A column present in the base but absent in the edit is dropped.
    container[:] = [str(len(new_columns)), *new_columns]
    return record


def build_bin(args: argparse.Namespace) -> None:
    xml_path = Path(args.xml)
    out_bin = Path(args.out_bin)
    asset_root = Path(args.asset_root) if args.asset_root else xml_path.with_suffix("")
    validate_xml_file(xml_path)
    root = ET.parse(xml_path).getroot()
    base_bin = Path(args.base) if getattr(args, "base", None) else None
    form_data: bytes | None = None
    base = None
    if base_bin is not None:
        if root.find(".//Position[@anchors]") is not None:
            raise ValueError("Keep explicit Bindings with --base. The anchors shorthand only works for new forms.")
        # Treat replaced sidecars as edits even if the filename stayed the same.
        for picture in root.iter("Picture"):
            filename = picture.get("file")
            if filename and (image := asset_path_in(asset_root, filename)).is_file():
                picture.set("sha256", sha256_bytes(image.read_bytes()))
        with tempfile.TemporaryDirectory(prefix="oof-base-") as directory:
            base = read_source(base_bin.read_bytes(), Path(directory))
        if same_xml_section(root, base.xml):
            form_data = base.form
        else:
            auto_assign_missing_ids(root)
            form_data = patched_form_stream_from_base(root, base, asset_root)
    if form_data is None:
        if base and base.trailing:
            raise ValueError("A full rebuild could discard extra form records")
        form_data = form_stream_from_object_xml(root, asset_root, auto_assign_ids=True)
    module_path = asset_root / "Module.bsl"
    module_data = base.module if base and not module_path.exists() else module_data_from_xml(root, asset_root)
    if base and form_data == base.form and module_data == base.module and root.attrib == base.xml.attrib:
        # Preserve nonstandard block boundaries and table of contents padding.
        bin_data = base.binary
    else:
        if base:
            base.ensure_editable()
        bin_data = build_form_bin_container(
            form_data, module_data, file_times=container_file_times_from_xml(root),
        )
    out_bin.parent.mkdir(parents=True, exist_ok=True)
    verify = getattr(args, "verify", False)
    protect = base_bin is not None and not getattr(args, "allow_layout_loss", True)
    if not (verify or protect):
        out_bin.write_bytes(bin_data)
        return

    from .preservation import compare_layout, verify_requested

    # Compare against the untouched base even when editing in place.
    with tempfile.TemporaryDirectory(dir=out_bin.parent, prefix=".oof-") as work:
        candidate = Path(work) / "Form.bin"
        candidate.write_bytes(bin_data)
        checked = read_source(candidate.read_bytes(), Path(work) / "result")
        problems = verify_requested(root, checked.xml, asset_root) if verify else []
        if verify and root.find(".//Position[@anchors]") is not None:
            from .layout import verify_anchors
            problems.extend(verify_anchors(root, checked.xml))
        if verify and module_data.removeprefix(b"\xef\xbb\xbf") != checked.module.removeprefix(b"\xef\xbb\xbf"):
            problems.append("Module.bsl changed during the build")
        if protect and base:
            problems.extend(compare_layout(base.xml, checked.xml))
        if problems:
            for problem in problems:
                print(f"Verification failed: {problem}", file=sys.stderr)
            print("Build stopped. Output file unchanged.", file=sys.stderr)
            raise SystemExit(1)
        candidate.replace(out_bin)


def scan_corpus(args: argparse.Namespace) -> None:
    report = build_corpus_report(
        root=Path(args.root),
        name_regex=args.name_regex,
        limit=args.limit,
        exported_root=Path(args.exported_root) if args.exported_root else None,
    )
    write_report(report, Path(args.out_json) if args.out_json else None)


def unpack_bin(args: argparse.Namespace) -> None:
    unpack_form_bin(Path(args.bin), Path(args.out_dir))


def pack_bin(args: argparse.Namespace) -> None:
    pack_form_bin(Path(args.parts_dir), Path(args.out_bin))


def dump_bin(args: argparse.Namespace) -> None:
    out = Path(args.out)
    assets = out.with_suffix("")
    source = read_source(Path(args.bin).read_bytes(), assets,
                         Path(args.metadata_json) if args.metadata_json else None)
    out.parent.mkdir(parents=True, exist_ok=True)
    if not source.module and (assets / "Module.bsl").exists():
        raise ValueError("The source has no module, but Module.bsl already exists. Use a new XML path.")
    if source.module:
        assets.mkdir(parents=True, exist_ok=True)
        asset_path_in(assets, "Module.bsl").write_bytes(source.module)
    write_pretty_xml(source.xml, out)


def main() -> None:
    from . import __version__
    from .quick import register
    from lxml import etree

    parser = argparse.ArgumentParser(prog="ordinary-forms", description="1C ordinary forms")
    parser.add_argument("--version", action="version", version=__version__, help="Show the version")
    subparsers = parser.add_subparsers(dest="command", required=True, title="Commands", metavar="command")
    register(subparsers, build_bin, dump_bin)

    build_bin_parser = subparsers.add_parser("build-bin", help="Build with advanced options")
    build_bin_parser.add_argument("--xml", required=True, help="Source XML file")
    build_bin_parser.add_argument("--out-bin", required=True, help="Output form file")
    build_bin_parser.add_argument("--asset-root", help="Module and assets directory")

    build_bin_parser.add_argument(
        "--base",
        help="Original Form.bin to patch",
    )
    build_bin_parser.add_argument(
        "--allow-layout-loss",
        action="store_true",
        help="Allow changes to bindings and the default button",
    )
    build_bin_parser.add_argument("--verify", action="store_true", help="Parse and verify the result before writing")
    build_bin_parser.set_defaults(func=build_bin)

    validate_parser = subparsers.add_parser("validate", help="Validate XML against the schema")
    validate_parser.add_argument("--xml", required=True, help="XML file to validate")
    validate_parser.add_argument("--schema", help="Alternative XSD file")
    validate_parser.set_defaults(func=validate_xml)

    schemas_parser = subparsers.add_parser("schemas", help="List schema paths")
    schemas_parser.set_defaults(func=list_schemas)

    format_parser = subparsers.add_parser("format-xml", help="Format XML in place")
    format_parser.add_argument("--xml", required=True, help="XML or XSD file")
    format_parser.set_defaults(func=format_xml)

    scan_parser = subparsers.add_parser("scan-corpus", help="Inventory a directory")
    scan_parser.add_argument("--root", required=True, help="Directory of data processors and reports")
    scan_parser.add_argument("--name-regex", help="Regular expression to filter paths")
    scan_parser.add_argument("--limit", type=int, help="Maximum number of files")
    scan_parser.add_argument("--exported-root", help="ibcmd export directory")
    scan_parser.add_argument("--out-json", help="JSON report file")
    scan_parser.set_defaults(func=scan_corpus)

    unpack_bin_parser = subparsers.add_parser("unpack-bin", help="Extract container streams")
    unpack_bin_parser.add_argument("--bin", required=True, help="Source Form.bin")
    unpack_bin_parser.add_argument("--out-dir", required=True, help="Directory for streams and container metadata")
    unpack_bin_parser.set_defaults(func=unpack_bin)

    pack_bin_parser = subparsers.add_parser("pack-bin", help="Pack container streams")
    pack_bin_parser.add_argument("--parts-dir", required=True, help="Directory created by unpack-bin")
    pack_bin_parser.add_argument("--out-bin", required=True, help="Output form file")
    pack_bin_parser.set_defaults(func=pack_bin)

    dump_bin_parser = subparsers.add_parser("dump-bin", help="Dump with advanced options")
    dump_bin_parser.add_argument("--bin", required=True, help="Source Form.bin")
    dump_bin_parser.add_argument("--metadata-json")
    dump_bin_parser.add_argument("--out", required=True, help="Output XML file")
    dump_bin_parser.set_defaults(func=dump_bin)

    args = parser.parse_args()
    try:
        args.func(args)
    except (ValueError, OSError, ET.ParseError, etree.LxmlError) as exc:
        parser.exit(2, f"Error: {str(exc)[:400]}\n")


if __name__ == "__main__":
    main()
