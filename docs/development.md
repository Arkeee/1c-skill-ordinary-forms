# Development

[Architecture](architecture.md) · [Format research](research-map.md) · [Validation](validation.md)

Use Python 3.10 or later in a virtual environment. From the source checkout, install the development dependencies and test both examples.

```text
python -m pip install -e ".[dev]"
python -m pytest -q
ordinary-forms build examples/tabs/Form.xml -o work/tabs.bin
ordinary-forms lint work/tabs.bin --size 1200x720
ordinary-forms preview work/tabs.bin -o work/tabs.html --size 1200x720
ordinary-forms build examples/authoring/Form.xml -o work/example.bin
```

## Python API

```python
from onec_ordinary_forms import build_form_bin, dump_form_bin, validate_form_xml

dump_form_bin("Form.bin", "work/Form.xml")
validate_form_xml("work/Form.xml")
build_form_bin("work/Form.xml", "work/result.bin", base_bin="Form.bin")
```

The Python helper `build_form_bin` has no `verify` parameter. For explicit read-back verification use `ordinary-forms build` or `ordinary-forms build-bin --verify`.

## Reproduce the 1.1 alpha timing method

1. Sort files by descending size and break ties by path. Select zero-based ranks 4, 50, 100, 250, 450, 750, 1200, 1750, 2000 and 2350.
2. Run each package version in its own process. Repeat the same ten files three times. Use a fresh temporary directory for each file.
3. Record `time.perf_counter()` before and after `dump_form_bin`, then after `cli.build_bin` with the original as `base`, `verify=True` and `allow_layout_loss=False`. Make no edits.
4. Sum each stage and the complete cycle over ten files per run. Report the median of the three run totals separately for each metric.

## Release checks

Compare the versions in `pyproject.toml`, `__init__.py` and `ordinary-forms --version`. Install from a clean archive, check both CLI aliases and run `ordinary-forms schemas`. Check the archive contents and staged diff. Include only synthetic examples and anonymized results.

## Packaging from a Git checkout

Run `python tools/build_skill.py ../onec-ordinary-forms.zip` from the repository. The release includes the runner, package, schemas, docs, two examples and tests. The legacy research and platform validation scripts stay in the checkout. The release does not invoke them. Git attributes exclude maintenance tools and the Makefile from source archives and mark those files and sample BSL as outside the main language statistics.
