# Verify a form

[Recorded results](../ROADMAP.md) · [XML authoring](authoring.md)

## One file

```text
ordinary-forms dump original/Form.bin -o work/Form.xml
ordinary-forms validate --xml work/Form.xml
ordinary-forms build work/Form.xml --base original/Form.bin -o result/Form.bin
ordinary-forms lint result/Form.bin --size 1200x720
ordinary-forms preview result/Form.bin -o result/form.html --size 1200x720
ordinary-forms brief result/Form.bin --find Строки
```

| Command | What to check |
|---|---|
| `validate` | Schema errors and their XML locations. A valid document can still contain properties the writer cannot encode. |
| `build` | The builder rereads a candidate before replacing the output. It checks selected properties, handlers, pictures and the module. With `--base`, it also guards existing bindings and default buttons. |
| `build` with new `anchors` | Check all four edges, offsets, reverse dependencies and page membership. |
| `lint` | Inspect each page for overlaps between visible controls, invalid sizes, out-of-bounds controls and duplicate IDs or column names. Group boxes and splitters are excluded from overlap checks. |
| `preview` | Open the local HTML file, inspect tabs and compare margins at different sizes. The rendering is approximate. |
| `brief` | Look up changed controls, column widths and data paths. Use another dump for a detailed comparison. |

`lint --size` adds a resize check. Review any unsupported bindings manually. A layout finding yields exit code 1. A note about skipped projections alone does not. Intentional overlaps and runtime visibility require judgment.

For inconsistent cross-page gaps or paired offsets, the preview can estimate motion from the measured gap or the stored ratio. Dashed outlines and hover text distinguish estimates (including affected descendants) from unresolved design positions. The linter and audit keep strict checks. Preview estimates never change XML or binary data.

### Guides and splitters

Use the **Guides** switch in a local preview to reveal dashed blue page guides. Their coordinates are local to the page. Right and bottom guides follow the change in owner size. Left, top and custom guides keep the recorded coordinate. Guide positions are estimates, not constraints on the controls. Splitters remain visible controls and use their own bindings. The linter notes thickness changes and unrecognized guide records. Drag behavior is not simulated.

Prefer Form.bin for this check. Legacy binary profiles can contain guides that the XML dump omits. An XML-only preview uses the available PageLayout entries.

### Limits and repair

Lint and preview check explicit positive MinWidth, MinHeight, MaxWidth and MaxHeight values in model XML. Zero gives no manual threshold. Automatic maxima are reported separately. An absent value or a raw DimensionBinding is not evidence of a numeric limit. The check never clamps the source rectangle. If an estimated rectangle collapses on resize, preview reports it and retains the design position.

Run `ordinary-forms repair-anchors Form.bin` to inspect missing reverse parent links. Add `-o fixed.bin` to create a verified copy. No file is written without eligible changes. Read the skipped count even if the command succeeds. Only profiles 25 and 26 with six decoded dependency groups are eligible. The tool can restore one missing reciprocal link for a simple parent edge, a parent pair with one surviving link, or a mixed pair with a self or sibling anchor. For mixed pairs both signed offsets must match the geometry and the second target must resolve within the same owner. Only the parent record is restored. It checks signed gaps, refuses conflicting targets and never deletes existing links. Other profiles and arbitrary sibling repairs are outside this command. A zero count alone does not establish that the form is healthy. Verify the copy in the target client.

## Local collection

Point the audit at the exported directory containing the `Form.bin` files.

```text
ordinary-forms audit FOLDER --jobs 8 --edit --size 1200x720
```

The audit recursively checks every `Form.bin` on temporary copies. It defaults to one worker. `--limit` caps error details on stderr, leaving the number of files unchanged. Keep stderr private because it can contain relative paths. Capture stdout for the JSON summary.

| Counter | Meaning |
|---|---|
| `files`, `unique` | Files discovered and distinct readable files by SHA-256. |
| `parsed` | Forms successfully dumped to XML and parsed. |
| `byte_matches` | Verified builds with the original that reproduce every byte. The builder may reuse unchanged source bytes. |
| `repacked` | Re-serialize the parsed stream tree, rebuild the two-stream container and compare the re-read tree, trailing text and module. |
| `previews` | With `--size`, generate an in-memory HTML preview of both sizes. |
| `layout_findings`, `layout_notes` | Forms with layout diagnostics or notes at the requested size. These do not count as file processing failures. |
| `visible`, `unprojected` | Visible placements across all pages and those the strict layout check could not project. |
| `attempted`, `edited` | With `--edit`, attempts and successes increasing the first `Column/Width` in the dumped XML by one. The audit checks that only the form stream changed and the exported XML matches the expected edit. |
| `no_width` | Forms reaching the edit stage without a `Column/Width` in the dump. A generated form can have a default width even if its authoring XML omitted the property. |
| `failed` | Files failing any stage. The command exits with code 1 if any fail. |

Report edit coverage as `edited` out of `attempted`, alongside `no_width` and `failed`. A successful edit tests one property on one column.

## Check in 1C

For a new external processor form, place the generated binary in `Forms/<name>/Ext` in a copy of the processor source. Build and export the processor with Designer in a separate test environment. Compare the exported form with the intended model. Check each control's page, attribute types, column order and parent bindings.

For a configuration object, use a matching configuration copy with the same types and references. A standalone processor may lack the context a document needs. After a successful import, check the exported properties. To confirm runtime behavior, open the form in the client, resize it and exercise the handlers.
