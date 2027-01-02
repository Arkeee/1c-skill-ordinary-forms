"""Package the agent skill without local forms or research utilities."""

from __future__ import annotations

import argparse
from pathlib import Path
import tempfile
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


ROOT = Path(__file__).resolve().parents[1]
PACKAGE = "1c-skill-ordinary-forms"


def files():
    for name in ("SKILL.md", "LICENSE", "README.md", "ROADMAP.md", "ordinary_forms.py",
                 "pyproject.toml", "examples/generate/order.json", "examples/tabs/Form.xml", "examples/authoring/Form.xml",
                 "examples/authoring/Form/Module.bsl"):
        yield ROOT / name
    for pattern in ("docs/*.md", "src/onec_ordinary_forms/*.py",
                    "src/onec_ordinary_forms/schemas/*.xsd", "tests/test_*.py"):
        yield from sorted(ROOT.glob(pattern))


def build(output):
    if output.suffix.lower() != ".zip":
        raise ValueError("Expected a .zip output path")
    output.parent.mkdir(exist_ok=True, parents=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as work:
        candidate = Path(work) / "skill.zip"
        with ZipFile(candidate, "w") as archive:
            for path in files():
                if path.is_symlink() or not path.resolve().is_relative_to(ROOT):
                    raise ValueError(f"Unexpected source path {path.name}")
                entry = ZipInfo(f"{PACKAGE}/{path.relative_to(ROOT).as_posix()}")
                archive.writestr(entry, path.read_bytes(), compress_type=ZIP_DEFLATED)
        with ZipFile(candidate) as archive:
            if archive.testzip() is not None:
                raise ValueError("Archive verification failed")
            print(f"{len(archive.namelist())} files")
        candidate.replace(output)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    build(parser.parse_args().output)
