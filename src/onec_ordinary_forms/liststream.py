"""Clean-room parser/writer for 1C list-stream bracket text.

The platform libraries expose ListInStream/ListOutStream symbols. This module
implements the textual bracket syntax we observe in exported ordinary forms; it
does not copy platform code.
"""

from __future__ import annotations

from dataclasses import dataclass
import re


class ListStreamParseError(ValueError):
    pass


@dataclass(frozen=True)
class Token:
    kind: str
    value: str
    start: int
    end: int


@dataclass(frozen=True)
class ListStreamDocument:
    value: object
    trailing: str


def parse_list_stream(text: str, *, allow_trailing: bool = False) -> object:
    document = parse_list_stream_document(text, allow_trailing=allow_trailing)
    return document.value


def parse_list_stream_document(text: str, *, allow_trailing: bool = False) -> ListStreamDocument:
    # Build the tree in one pass without allocating a token for each separator.
    stack: list[tuple[list, str]] = []
    values: list = []
    for value, start in _scan(text):
        if not stack and values:
            if allow_trailing:
                return ListStreamDocument(values[0], text[start:])
            raise ListStreamParseError(f"Unexpected trailing token: {value}")
        if value in ("{", "["):
            child = []
            values.append(child)
            stack.append((values, "}" if value == "{" else "]"))
            values = child
        elif value in ("}", "]"):
            if not stack or value != stack[-1][1]:
                raise ListStreamParseError(f"Unexpected token: {value}")
            values, _ = stack.pop()
        elif value != ",":
            values.append(value)
        elif not stack:
            raise ListStreamParseError("Unexpected token: ,")
    if stack:
        raise ListStreamParseError(f"Missing closing {stack[-1][1]}")
    if not values:
        raise ListStreamParseError("Unexpected end of input")
    return ListStreamDocument(values[0], "")


def dumps(value: object) -> str:
    if isinstance(value, list):
        return "{" + ",".join(dumps(item) for item in value) + "}"
    return str(value)


def dumps_list_out_stream(value: object) -> str:
    """Serialize using the CRLF-oriented style used by platform ListOutStream.

    The platform writer keeps scalar-only lists compact, but starts nested list
    values on a new CRLF line. Ordinary form streams written as one compact line
    can pass loose container import checks and still fail when Configurator
    opens the form, so build-bin must use this stream style.
    """

    if not isinstance(value, list):
        return str(value)
    if not any(isinstance(item, list) for item in value):
        return "{" + ",".join(dumps_list_out_stream(item) for item in value) + "}"

    parts: list[str] = ["{"]
    for index, item in enumerate(value):
        if index:
            parts.append(",")
        if isinstance(item, list):
            parts.append("\r\n")
            parts.append(dumps_list_out_stream(item))
        else:
            parts.append(dumps_list_out_stream(item))
    if value and isinstance(value[-1], list):
        parts.append("\r\n")
    parts.append("}")
    return "".join(parts)


# Quoted strings escape quotes by doubling them. Base64 values include line breaks.
_TOKEN = re.compile(r'#base64:[^{}\[\],]*|"[^"]*(?:""[^"]*)*"|[{}\[\],]|[^\s"{}\[\],][^\s{}\[\],]*|"')


def _scan(text: str):
    for match in _TOKEN.finditer(text):
        value = match[0]
        if value == '"':
            raise ListStreamParseError("Unterminated string literal")
        yield value, match.start()


def tokenize(text: str) -> list[Token]:
    return [Token(value if value in "{}[]," else "atom", value, start, start + len(value))
            for value, start in _scan(text)]
