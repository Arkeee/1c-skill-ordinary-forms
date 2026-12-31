# How the package works

`cli.read_source` reads a [container](containers.md) once. Its `SourceForm` keeps the original bytes, module, parsed records, trailing text and XML model. Search, patching and verification reuse this representation.

| Module | Responsibility |
|---|---|
| `formbin.py` | Read and write container blocks and named streams. |
| `liststream.py` | Parse nested lists, quoted strings, numbers and embedded data. |
| `bracket.py`, `ordinary_model.py` | Index controls, form attributes and links. |
| `ordinary_stream.py` | Encode properties, tables and layout bindings. |
| `cli.py` | Export XML, patch the original tree and assemble a binary. |
| `blueprint.py`, `generate.py` | [Read a specification or metadata export and lay out a new form](generate.md). |
| `quick.py` | Search and apply a batch of property edits. |
| `layout.py` | Interpret positions, pages, parent anchors and chains between controls. |
| `preview.py`, `drawing.py`, `inspector.py` | Produce [plain or interactive HTML and SVG](visualization.md). |
| `audit.py` | Test every exported form on temporary copies and report aggregate counts. |
| `preservation.py` | Compare selected properties, existing bindings and default buttons. |

## How writes work

- `edit` requires a targeted patch. It rereads the candidate, checks the module, requested values and remaining XML, then replaces the output.
- `build --base` can reuse the original bytes when nothing changed. For supported edits it patches the original records. If patching is unavailable, the builder may regenerate records from XML. This can lose details in [compact profiles](compact-profiles.md). Extra streams or trailing records can prevent a rewrite.
- `build` without a base constructs records from the model. Use it for new forms.

The short `build` command writes a temporary candidate next to the destination and checks it before replacing the output. See [validation](validation.md) for what those checks cover and [development](development.md) for the Python API.
