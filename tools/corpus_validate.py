#!/usr/bin/env python3
"""Measure no-op rebuild acceptance over an ordinary-form corpus.

The script samples ``Form.bin`` files, runs ``dump-bin`` -> ``build-bin`` and
then validates each rebuilt payload through 1C Designer
(``tools/platform_validate_windows.ps1``). It prints and optionally writes a
machine-readable report; no private artifact leaves the local corpus.

Example:

    python tools/corpus_validate.py \
        --corpus D:/corpus/exported \
        --source-root D:/work/epf-source \
        --epf-name MyProcessor \
        --form-name Форма \
        --platform "C:/Program Files (x86)/1cv8/8.3.27.2170/bin" \
        --limit 20 \
        --report work/corpus-report.txt
"""

from __future__ import annotations

import argparse
import random
import shutil
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path


def structure_signature(xml_path: Path) -> list[str]:
    """Return a comparable signature of named form objects and table columns.

    Style/profile elements (colors, fonts, page state) are intentionally
    excluded: the platform regenerates them and they are not editable objects.
    """

    from onec_ordinary_forms.ordinary_stream import control_type_from_xml_tag

    root = ET.parse(xml_path).getroot()
    signature: list[str] = []
    for element in root.iter():
        if element is root:
            continue
        name = element.get("name")
        if not name:
            continue
        if element.tag == "Page" or control_type_from_xml_tag(element.tag):
            signature.append(f"{element.tag}:{name}")
        if element.tag == "Table":
            for column in element.findall("./Columns/Column"):
                signature.append(f"Column:{name}/{column.get('name', '')}")
    return sorted(signature)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--corpus", required=True, help="Root directory scanned recursively for Form.bin")
    parser.add_argument("--source-root", required=True, help="EPF source tree used as the validation harness")
    parser.add_argument("--epf-name", required=True, help="Root metadata XML base name of the harness EPF")
    parser.add_argument("--form-name", default="Форма", help="Ordinary form folder name inside the harness EPF")
    parser.add_argument("--platform", default="", help="Directory with 1cv8.exe; omitted uses .v8-project.json")
    parser.add_argument("--limit", type=int, default=20, help="Number of forms to sample")
    parser.add_argument("--seed", type=int, default=20261128, help="Sampling seed for reproducibility")
    parser.add_argument("--min-size", type=int, default=5000, help="Skip forms smaller than this")
    parser.add_argument("--max-size", type=int, default=60000, help="Skip forms larger than this")
    parser.add_argument("--work-dir", default="", help="Scratch directory; defaults to a temp folder")
    parser.add_argument("--report", default="", help="Optional report path")
    parser.add_argument(
        "--surgical",
        action="store_true",
        help="Rebuild with --base: untouched platform records stay byte-identical",
    )
    return parser.parse_args()


def find_validator() -> Path:
    here = Path(__file__).resolve().parent
    candidate = here / "platform_validate_windows.ps1"
    if candidate.exists():
        return candidate
    raise SystemExit(f"platform_validate_windows.ps1 not found next to {__file__}")


def main() -> int:
    args = parse_args()
    repo_src = Path(__file__).resolve().parent.parent / "src"
    if str(repo_src) not in sys.path:
        sys.path.insert(0, str(repo_src))

    from onec_ordinary_forms import build_form_bin, dump_form_bin

    corpus = Path(args.corpus)
    candidates = [
        path
        for path in corpus.rglob("Form.bin")
        if args.min_size < path.stat().st_size < args.max_size
    ]
    if not candidates:
        raise SystemExit("no Form.bin candidates found")
    random.Random(args.seed).shuffle(candidates)
    sample = candidates[: args.limit]

    work_dir = Path(args.work_dir) if args.work_dir else Path.cwd() / "corpus-work"
    work_dir.mkdir(parents=True, exist_ok=True)

    validator = find_validator()
    shell = shutil.which("pwsh") or shutil.which("powershell") or "powershell.exe"

    lines = [f"sample={len(sample)} seed={args.seed}"]
    passed = 0
    for index, source in enumerate(sample):
        case = work_dir / f"case{index:03d}"
        case.mkdir(parents=True, exist_ok=True)
        xml_path = case / "Form.xml"
        bin_path = case / "Form.bin"
        try:
            dump_form_bin(source, xml_path)
        except Exception as exc:  # noqa: BLE001 - report any parser failure
            lines.append(f"DUMP_FAIL\t{source}\t{type(exc).__name__}: {exc}")
            continue
        try:
            build_form_bin(xml_path, bin_path, base_bin=source if args.surgical else None)
        except Exception as exc:  # noqa: BLE001 - report any writer failure
            lines.append(f"BUILD_FAIL\t{source}\t{type(exc).__name__}: {exc}")
            continue

        command = [
            shell,
            "-NoProfile",
            "-File",
            str(validator),
            "-SourceRoot",
            str(Path(args.source_root)),
            "-EpfName",
            args.epf_name,
            "-FormName",
            args.form_name,
            "-FormBin",
            str(bin_path),
            "-WorkDir",
            str(case / "validate"),
            "-Keep",
        ]
        if args.platform:
            command.extend(["-PlatformPath", args.platform])
        completed = subprocess.run(command, capture_output=True, text=True, encoding="utf-8")
        if completed.returncode != 0:
            error = ""
            for line in (completed.stdout or "").splitlines():
                if "Ошибка" in line:
                    error = line.strip()
                    break
            lines.append(f"VALIDATE_FAIL\t{source}\t{error}")
            continue

        dumped_bin = Path(args.epf_name).joinpath("Forms", args.form_name, "Ext", "Form.bin")
        dumped = case / "validate" / "dump" / dumped_bin
        if not dumped.exists():
            lines.append(f"DUMP_MISSING\t{source}\t{dumped}")
            continue
        roundtrip_xml = case / "roundtrip.xml"
        dump_form_bin(dumped, roundtrip_xml)
        original_signature = structure_signature(xml_path)
        roundtrip_signature = structure_signature(roundtrip_xml)
        if original_signature == roundtrip_signature:
            passed += 1
            lines.append(f"PASS\t{source}")
        else:
            missing = sorted(set(original_signature) - set(roundtrip_signature))
            added = sorted(set(roundtrip_signature) - set(original_signature))
            detail = f"missing={missing[:8]} added={added[:8]}"
            lines.append(f"FIDELITY_LOSS\t{source}\t{detail}")

    lines.insert(0, f"pass={passed}/{len(sample)}")
    text = "\n".join(lines)
    print(text)
    if args.report:
        report_path = Path(args.report)
        report_path.parent.mkdir(parents=True, exist_ok=True)
        report_path.write_text(text + "\n", encoding="utf-8")
    return 0 if passed == len(sample) else 1


if __name__ == "__main__":
    raise SystemExit(main())
