# Verified batch edits

Use one UTF-8 JSON array. Operations run in order on temporary copies. The command rereads each candidate and compares the parsed stream tree, module and trailing records. It checks the requested control or column before the next operation. An error reports the one-based operation number. Only the final candidate can replace the destination. Keep the source, operation file and destination separate.

```text
ordinary-forms build examples/tabs/Form.xml -o work/base.bin
ordinary-forms batch work/base.bin --ops changes.json -o work/result.bin
ordinary-forms lint work/result.bin --size 1200x720
ordinary-forms preview work/result.bin -o work/result.html --size 1200x720
```

Save this example as `changes.json`. The control names come from the supplied two-tab example.

```json
[
  {"op":"add","name":"Note","type":"LabelDecoration","panel":"Панель","page":"Подсказки","title":"Review prices","rect":[8,36,200,20]},
  {"op":"move","name":"Note","rect":[8,44,240,20]},
  {"op":"add-column","table":"Строки","name":"Cost","type":"N","index":1},
  {"op":"move-column","table":"Строки","name":"Cost","index":2},
  {"op":"set","value":"Строки.Cost.Width=35"}
]
```

## Operations

| op | Required | Optional |
|---|---|---|
| add | name, type, rect | panel, page, title, anchors, path |
| move | name, rect | page within the same panel |
| remove | name | |
| add-column | table, name | type, index, width, path, title |
| move-column | table, name, index | |
| remove-column | table, name | |
| set | value, in the same format as `edit --set` | |

- `rect` means [left, top, width, height] in parent units. New controls use `left top` anchors by default. See [positioning](authoring.md). Specify a page by name when the owner has multiple pages.
- Add a Button, CheckBox, LabelDecoration or GroupBox with an optional title. For InputField supply `path` referencing one existing primitive form attribute (S, N, D or B). Use a separate label. No attribute, handler or BSL is created implicitly.
- Adding or removing controls requires a recognized parent profile (18, 20, 21, 25 or 26). Moving a control requires supported version 8 geometry. Moving between tabs requires a simple page record. Sibling dependencies can block the operation. Removing a bound control, a control with children or an event, or a name found in the module is refused. The module check is conservative. External references and business logic still need review.
- Column indices are zero-based **display positions**. The writer preserves the physical sequence of surviving records and reuses the ordered set of display ranks, including gaps. Ambiguous target names and duplicate display ranks are rejected. Unrelated duplicate names do not block unique targets. Added columns default to type S, width 20, and their name as data path. Types S, N, B and D are supported. Data must already exist in the source.
- Use `brief Form.bin --find Name` to see control IDs. Use `#5` in place of a control or table name to disambiguate. Quote arguments starting with # in the shell. IDs belong to one file. The selected column name must identify exactly one column.

## Additional scalar edits

```text
ordinary-forms edit original.bin -o changed.bin --set "#5.SelectedValue=1"
ordinary-forms edit original.bin -o progress.bin --set Progress.ShowPercent=true --set Progress.MaximumValue=200
```

RadioButton uses one typed `SelectedValue` per control, for example `<SelectedValue type="N">2</SelectedValue>`. Keep the original kind. B accepts 0 or 1, N a number, S a string. Reference values and the separate Items property are outside this editor.

ProgressBar and TrackBar expose MinimumValue, MaximumValue, Step, BigStep and Orientation. ProgressBar also exposes ShowPercent and DisplayStyle. TrackBar supports MarkStep in profiles 4 and 5. Keep numeric codes from a known fixture. Use `edit` for several related properties, since every intermediate batch step must be valid.

## Column editing and placement

Column `ReadOnly` changes the read-only flag in the column style. It preserves the other style bits and the existing row layout. The XML dump exposes placement separately as `Location` (omitted for a new column, `1` for the next row). To correct a column already moved by an older editor, dump the original binary again, check the intended placement, and remove that column's `Location` element for a separate column. Set `ReadOnly` explicitly and build with the same binary as `--base`. Older XML dumps can conflate these properties.

[Palette evidence](palette.md) · [Verification limits](validation.md)
