"""Read and build 1C ordinary forms."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

__all__ = [
    "__version__",
    "build_form_bin",
    "dump_form_bin",
    "validate_form_xml",
]

__version__ = "1.1.0b2"


def dump_form_bin(form_bin: str | Path, out_xml: str | Path, metadata_json: str | Path | None = None) -> None:
    """Dump the XML and adjacent module and asset directory."""

    from onec_ordinary_forms.cli import dump_bin

    dump_bin(
        SimpleNamespace(
            bin=str(form_bin),
            out=str(out_xml),
            metadata_json=None if metadata_json is None else str(metadata_json),
        )
    )


def build_form_bin(
    xml: str | Path,
    out_bin: str | Path,
    asset_root: str | Path | None = None,
    base_bin: str | Path | None = None,
) -> None:
    """Build Form.bin from XML. Pass the original as base_bin for existing forms."""

    from onec_ordinary_forms.cli import build_bin

    build_bin(
        SimpleNamespace(
            xml=str(xml),
            out_bin=str(out_bin),
            asset_root=None if asset_root is None else str(asset_root),
            base=None if base_bin is None else str(base_bin),
        )
    )


def validate_form_xml(xml: str | Path, schema: str | Path | None = None) -> None:
    """Validate the XML against the form schema."""

    from onec_ordinary_forms.cli import validate_xml_file

    validate_xml_file(Path(xml), Path(schema) if schema is not None else None)
