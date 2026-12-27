"""Сравнивает привязки и флаги кнопок по умолчанию между базовой и пересобранной формой.

Использование:
    python tools/check_form_regressions.py <base Form.bin> <rebuilt Form.bin>

Код возврата 1, если после пересборки потеряны/изменены привязки элементов или
флаг «Кнопка по умолчанию» у кнопок. Это защита от повторной сборки формы из
устаревшего авторского XML, в котором нет Bindings/DefaultButton.
"""

from __future__ import annotations

import sys
from pathlib import Path

from onec_ordinary_forms.preservation import find_preservation_regressions


def main(base_path: Path, rebuilt_path: Path) -> int:
    problems = find_preservation_regressions(base_path, rebuilt_path)
    if problems:
        print("Обнаружена регрессия формы:")
        for problem in problems:
            print("  -", problem)
        return 1

    print("OK: привязки и флаги кнопок по умолчанию сохранены.")
    return 0


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print("Использование: python tools/check_form_regressions.py <base Form.bin> <rebuilt Form.bin>")
        raise SystemExit(2)
    raise SystemExit(main(Path(sys.argv[1]), Path(sys.argv[2])))
