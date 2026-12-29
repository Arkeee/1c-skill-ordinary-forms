"""Run the source checkout directly with Python and lxml."""

from pathlib import Path
import sys

if __name__ == "__main__":
    sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
    from onec_ordinary_forms.cli import main

    main()
