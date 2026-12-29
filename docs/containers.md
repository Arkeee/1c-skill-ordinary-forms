# Form.bin containers

Ordinary forms store named streams in a block container with a table of contents. The `form` stream describes the form and `module` holds its source text. For routine XML or BSL edits use [dump and build](authoring.md).

## Inspect raw streams

```text
ordinary-forms unpack-bin --bin Form.bin --out-dir parts
ordinary-forms pack-bin --parts-dir parts --out-bin copy.bin
```

Keep these files together in a fresh directory.

| File | Contents |
|---|---|
| `parts/Form.xml` | Raw `form` stream in list syntax. Only `dump` produces editable model XML. |
| `parts/Module.bsl` | Raw module bytes, possibly empty. |
| `parts/Form.bin.container.json` | Container metadata including stream timestamps and table padding. |

The reader checks block boundaries, payload lengths and cyclic references. The writer rejects a double UTF-8 BOM in either stream. Packing builds the two standard streams and skips the model checks of `build`. Additional streams and a nonstandard block layout may be lost. For exact preservation of an unchanged file, use `build --base` and compare the bytes.

External processors, reports and configurations have additional packaging layers. Check each embedded form [separately](validation.md).
