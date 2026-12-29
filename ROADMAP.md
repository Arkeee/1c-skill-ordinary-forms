# 1.1.0 beta 1 · audit

[Quick start](README.md) · [Verification workflow](docs/validation.md) · [Tests](tests/test_preview.py)

## Scope and evidence

Tested on Windows with Python 3.12 and lxml 6.1.3. The local UPP export contained 10,170 distinct Form.bin files (984,184,416 bytes), 11,047 tables, 89,323 columns and 8,915 panels. No private forms, modules, paths or per-object logs are distributed.

| Check | Baseline 2052fc8 | Beta |
|---|---:|---:|
| Parsed XML dumps | 10,170 / 10,170 | 10,170 / 10,170 |
| Verified unchanged build, identical bytes | 10,158 / 10,170 | 10,170 / 10,170 |
| Independent stream serialization, container rebuild and reparse | — | 10,170 / 10,170 |
| First explicit column width increased by one via XML | 6,458 / 6,468 | 6,476 / 6,476 |
| First available column edited with the quick editor | — | 6,476 / 6,476 |
| HTML generated at design size and 1200 × 720 | — | 10,170 / 10,170 |
| Files failing the dump, build or XML edit workflow | 22 | 0 |

An unchanged build with `--base` can return the original file. The independent stream check re-encodes the parsed tree, rebuilds the container, compares the re-read tree and trailing text, and checks the module bytes. It does not reconstruct the entire form from public XML alone.

The XML edit check compares the entire dumped model to the expected edit and compares module bytes. The separate quick-editor run used the first available width rounded down plus one, as `edit` accepts positive integers. The two edit runs overlap. In the final collection, 3,694 forms had no eligible column. No other edit is implied by these counts.

## Findings and fixes

- Ten unchanged forms were rewritten. Line breaks in wrapped ActiveX base64 were normalized inconsistently by XML processing. The reader now stores compact base64.
- Two dumps failed schema validation. A font name occupied a slot also used for numeric height. The reader keeps the quoted atom and exposes dimensions only for numeric values.
- Ten edits changed unrelated XML. Rebuilding the control hierarchy could substitute another column with the same name or change panel or page data. Scalar column patches now use table IDs and the original column positions, preserving the rest of the stream. Fractional widths are kept. Ambiguous names still fail in `edit`.
- The old resize check skipped controls unless every edge was anchored directly to the parent. The preview and linter now share per-edge projection, including partial parent anchors, fixed spans, sibling chains, parent midpoint anchors and proportional pairs between opposite parent edges.

## Layout coverage

At 1200 × 720, the tool counted 143,215 visible control placements across the pages. Of these, 17,844 retained their design rectangle due to unresolved links or unsupported constraints. The earlier projection in this development run left 33,653 such placements. The reduction came from handling parent midpoint and proportional anchors. This measures the number of projections attempted, not their accuracy in the client.

The linter found at least one issue in 3,324 forms and emitted notes for 1,504 forms. These sets can overlap. Cross-panel targets, uncommon compound bindings and anchors on other pages may require manual checks. The renderer does not predict runtime changes in the content of an unresolved parent panel.

Layout diagnostics are review prompts. Some forms intentionally overlay controls, change visibility at runtime or rely on unsupported bindings. The preview is a schematic view, with generic representations for specialized controls. It never loads an ActiveX object or executes embedded HTML or BSL.

## Comparison

The [Infostart article](https://infostart.ru/1c/tools/2838728/) describes reverse dependencies, guides, lint and browser previews. The public [form-ordinary source](https://github.com/dreamadv81/form-ordinary/tree/bcb5f3039378c9aadf010006153c0bbd0e044eb8/form-ordinary) was inspected for layout, anchor, validation and rendering workflows. This implementation uses the existing XML model and its own HTML renderer. It does not include third-party source files or the commercial package.

## Remaining work

1. Confirm final edited configuration forms in a matching Designer and thick client. No configuration import or client session was run for this beta. A previous alpha report recorded two synthetic EPF round trips in Designer 8.3.27.2170.
2. Compare the remaining complex links, guides, splitter constraints, resize limits and custom widgets against actual client behavior before enabling automatic repairs.
3. Extend the writer for unsupported properties such as radio button items and nonstandard compact profiles only with matching fixtures. Keep existing unsupported-write checks in place.

## Reproduce

```text
python -m pytest -q
python ordinary_forms.py audit EXPORT --jobs 9 --edit --size 1200x720
```

The automated suite passed 182 tests and 12 subtests. The audit command runs the XML edit check. The separate quick-editor count came from a local batch using the same `edit` function as the CLI. HTML structure and tab associations were tested programmatically. Browser screenshots and pixel-level parity were not verified.
