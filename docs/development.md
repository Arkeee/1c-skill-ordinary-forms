# Разработка и проверка изменений

[Устройство пакета](architecture.md) · [Заметки об исследовании](research-map.md) · [Проверка форм](validation.md)

В активном окружении Python 3.10+ из корня проекта выполните команды.

```powershell
python -m pip install -e ".[dev]"
python -m pytest -q
ordinary-forms build examples/tabs/Form.xml -o work/tabs.bin
ordinary-forms lint work/tabs.bin --size 1200x720
ordinary-forms build examples/authoring/Form.xml -o work/example.bin
git diff --check
```

## Вызов из Python

```python
from onec_ordinary_forms import build_form_bin, dump_form_bin, validate_form_xml

dump_form_bin("Form.bin", "work/Form.xml")
validate_form_xml("work/Form.xml")
build_form_bin("work/Form.xml", "work/result.bin", base_bin="Form.bin")
```

Эти функции сохраняют поведение прежних версий. Для автоматической сверки после сборки используйте `ordinary-forms build` или `build-bin --verify`. У `build_form_bin` нет параметра `verify`.

## Сравнение времени

Для отчёта 1.1 файлы отсортированы по убыванию размера и пути при равенстве. Использованы индексы 4, 50, 100, 250, 450, 750, 1200, 1750, 2000, 2350 от нуля. В каждой версии в отдельном процессе повторили три серии на этих же десяти файлах. Для каждого файла в новом временном каталоге измерили `time.perf_counter` до и после `dump_form_bin` и после `cli.build_bin` с `base`, `verify=True` и `allow_layout_loss=False`. Правки не вносились. Для каждой серии сложили времена десяти файлов, затем взяли медиану трёх сумм.

## Подготовка выпуска

Сверьте номер версии в `pyproject.toml`, `__init__.py` и выводе `ordinary-forms --version`. Проверьте установку из чистого архива, обе команды запуска и доступность XSD. Включайте только синтетические примеры и обезличенные результаты. Проверьте `git diff --cached --check` и состав архива до публикации.
