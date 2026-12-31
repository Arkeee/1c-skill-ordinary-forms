"""Read a form description or a scoped Designer export without querying 1C."""

from dataclasses import dataclass
import json
import re
from uuid import UUID
import xml.etree.ElementTree as ET

from .batch import unique_keys

PRIMITIVES = {"string": "S", "decimal": "N", "dateTime": "D", "boolean": "B"}
REFERENCES = {"CatalogRef": "Catalogs", "DocumentRef": "Documents", "EnumRef": "Enums",
              "ChartOfAccountsRef": "ChartsOfAccounts", "ChartOfCharacteristicTypesRef": "ChartsOfCharacteristicTypes",
              "ChartOfCalculationTypesRef": "ChartsOfCalculationTypes", "ExchangePlanRef": "ExchangePlans",
              "BusinessProcessRef": "BusinessProcesses", "TaskRef": "Tasks"}
OBJECTS = {"Document": ("ДокументОбъект", "4b7f5926-3927-48c8-a955-c1b03658f9c4"),
           "Catalog": ("СправочникОбъект", "c5251418-7f99-4a2f-ba62-7f3c9e7bf914")}


@dataclass(frozen=True)
class Field:
    name: str
    title: str
    kind: str
    uuid: str = ""


@dataclass(frozen=True)
class Section:
    name: str
    title: str
    columns: list[Field]
    uuid: str = ""
    type_id: str = ""


@dataclass
class Blueprint:
    title: str
    fields: list[Field]
    tables: list[Section]
    buttons: list[Field]
    owner: str = ""
    owner_type: str = ""
    kind: str = "object"


def identifier(value):
    if not isinstance(value, str) or not value.isidentifier():
        raise ValueError(f"Expected an identifier, got {value!r}")
    return value


def title(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Expected a non-empty caption")
    return " ".join(value.split())


def uuid_text(value):
    if not value or not isinstance(value, str) or not UUID(value).int:
        raise ValueError("A nonzero UUID is required")
    return str(UUID(value))


def unique(items):
    result = {}
    for item in items:
        key = item.name.casefold()
        if key in result:
            raise ValueError(f"Duplicate name: {item.name}")
        result[key] = item
    return result


def checked(plan):
    unique([*plan.fields, *plan.tables, *plan.buttons])
    if not plan.fields and not plan.tables:
        raise ValueError("Select at least one field or table")
    for section in plan.tables:
        if not section.columns:
            raise ValueError(f"{section.name} has no columns")
        unique(section.columns)
    return plan


def read_spec(path):
    def validate(obj, allowed):
        if not isinstance(obj, dict) or obj.keys() - set(allowed.split()):
            raise ValueError(f"Expected an object with keys from: {allowed}")

    def items(obj, key):
        seq = obj.get(key, [])
        if not isinstance(seq, list):
            raise ValueError(f"Expected an array for {key}")
        return seq

    def field(obj, button=False):
        if isinstance(obj, str):
            obj = {"name": obj}
        validate(obj, "name title" if button else "name title type")
        name = identifier(obj.get("name"))
        kind = obj.get("type", "S")
        if kind not in ("S", "N", "D", "B"):
            kind = uuid_text(kind)
        return Field(name, title(obj.get("title", name)), kind)

    spec = json.loads(path.read_text(encoding="utf-8-sig"), object_pairs_hook=unique_keys)
    validate(spec, "title fields tables buttons")
    tables = []
    for obj in items(spec, "tables"):
        validate(obj, "name title columns")
        name = identifier(obj.get("name"))
        tables.append(Section(name, title(obj.get("title", name)), [field(c) for c in items(obj, "columns")]))
    return checked(Blueprint(title(spec.get("title")), [field(f) for f in items(spec, "fields")],
                             tables, [field(b, True) for b in items(spec, "buttons")]))


def read_object(path):
    root = ET.parse(path).getroot()
    if root.tag.split("}")[-1] != "MetaDataObject" or len(root) != 1:
        raise ValueError("Expected a single Designer metadata object")
    return root[0]


def generated_type(obj, category, expected=None):
    nodes = [g for g in obj.findall("{*}InternalInfo/{*}GeneratedType")
             if g.get("category") == category and (expected is None or g.get("name") == expected)]
    if len(nodes) != 1:
        raise ValueError(f"Missing or ambiguous generated type: {expected or category}")
    return uuid_text(nodes[0].findtext("{*}TypeId"))


def name_of(obj):
    return identifier(obj.findtext("{*}Properties/{*}Name"))


def caption(obj):
    for item in obj.findall("{*}Properties/{*}Synonym/{*}item"):
        if item.findtext("{*}lang") == "ru" and item.findtext("{*}content"):
            return title(item.findtext("{*}content"))
    return re.sub(r"(?<=[a-zа-яё])(?=[A-ZА-ЯЁ])", " ", name_of(obj))


def selection(nodes, names):
    index = {}
    for node in nodes:
        key = name_of(node).casefold()
        if key in index:
            raise ValueError(f"Duplicate metadata name: {key}")
        index[key] = node
    if names is None:
        return list(index.values())
    result = []
    for name in names.split(","):
        key = identifier(name.strip()).casefold()
        if key not in index:
            raise ValueError(f"Unknown metadata member: {name}")
        result.append(index[key])
    return result


class UnsupportedType(ValueError):
    """The declaration cannot be represented by one supported form type."""


def from_metadata(path, kind, fields, sections, bind, omissions=None):
    obj = read_object(path)
    owner = obj.tag.split("}")[-1]
    if owner not in ("Catalog", "Document", "DataProcessor", "ExternalDataProcessor", "Report",
                     "ExternalReport", "InformationRegister", "AccumulationRegister", "AccountingRegister",
                     "CalculationRegister", "CommonForm"):
        raise ValueError(f"Unsupported owner: {owner}")
    if kind == "group" and owner != "Catalog":
        raise ValueError("Group forms require a catalog")
    if kind == "group" and obj.findtext("{*}Properties/{*}Hierarchical") in ("false", "0"):
        raise ValueError("A non-hierarchical catalog has no group form")
    if kind == "record" and not owner.endswith("Register"):
        raise ValueError("Record forms require a register")
    if bind and (owner not in OBJECTS or kind not in ("object", "group")):
        raise ValueError("Object links require a document or catalog object/group form")
    if kind in ("list", "choice") and sections:
        raise ValueError("List and choice layouts use fields as columns")
    children = obj.findall("{*}ChildObjects/*")
    refs = {}

    def member(node):
        types = node.findall("{*}Properties/{*}Type/{*}Type")
        if (len(types) != 1 or not types[0].text
                or node.find("{*}Properties/{*}Type/{*}TypeSet") is not None):
            raise UnsupportedType("Expected one explicit type")
        raw = types[0].text.strip()
        code = raw.split(":")[-1]
        if code in PRIMITIVES:
            code = PRIMITIVES[code]
        elif code not in refs:
            family, _, target = code.partition(".")
            if family not in REFERENCES or not target.isidentifier():
                raise UnsupportedType(f"Unsupported type {raw}")
            root = path.resolve().parents[1]
            linked = (root / REFERENCES[family] / (target + ".xml")).resolve()
            if not linked.is_relative_to(root) or not linked.is_file():
                raise ValueError(f"Cannot resolve {raw} in the export")
            refs[code] = generated_type(read_object(linked), "Ref", code)
        return Field(name_of(node), caption(node), refs.get(code, code),
                     uuid_text(node.get("uuid")) if bind else "")

    def convert(nodes, prefix=""):
        result = []
        for node in nodes:
            try:
                result.append(member(node))
            except UnsupportedType as exc:
                name = prefix + name_of(node)
                if omissions is None:
                    raise ValueError(f"{name}: {exc}. Select fields or use --skip-unsupported") from exc
                omissions.append({"member": name, "reason": str(exc)})
        return result

    scalar = [n for n in children if n.tag.split("}")[-1] in ("Attribute", "Dimension", "Resource")]
    parts = [n for n in children if n.tag.split("}")[-1] == "TabularSection"]
    if owner == "Catalog" and kind in ("group", "object"):
        excluded = "ForItem" if kind == "group" else "ForFolder"
        scalar = [n for n in scalar if n.findtext("{*}Properties/{*}Use") != excluded]
        parts = [n for n in parts if n.findtext("{*}Properties/{*}Use") != excluded]
    requested = [] if fields == "-" else selection(scalar, fields)
    inputs = convert(requested)
    tables = []
    if kind in ("choice", "list"):
        tables.append(Section("Rows", caption(obj), inputs))
        inputs = []
    else:
        specs = sections if sections is not None else ([name_of(n) for n in parts] if fields is None else [])
        for spec in specs:
            name, sep, columns = spec.partition(":")
            selected = selection(parts, name)
            if len(selected) != 1:
                raise ValueError("Specify one tabular section per --section")
            part = selected[0]
            attrs = selection(part.findall("{*}ChildObjects/{*}Attribute"), columns if sep else None)
            parsed = convert(attrs, name_of(part) + ".")
            if not parsed and omissions is not None:
                omissions.append({"member": name_of(part), "reason": "No supported columns"})
                continue
            tables.append(Section(name_of(part), caption(part), parsed,
                                  uuid_text(part.get("uuid")) if bind else "",
                                  generated_type(part, "TabularSection") if bind else ""))
    if bind:
        uuids = [n.uuid for n in [*inputs, *tables]] + [col.uuid for table in tables for col in table.columns]
        if len(uuids) != len(set(uuids)):
            raise ValueError("Duplicate field UUIDs in object selection")
    return checked(Blueprint(caption(obj), inputs, tables, [], owner if bind else "",
                             generated_type(obj, "Object") if bind else "", kind))
