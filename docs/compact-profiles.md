# Compact table profiles

The same column property can occupy different records across forms. Compact wrappers can omit a data path or title and rely on internal references instead. Keep the original file, IDs, `SerializationProfile` and `ValueDescriptor`.

```text
ordinary-forms brief Form.bin --find Строки
ordinary-forms edit Form.bin -o result.bin --set Строки.Код.Width=24
```

Use the actual table and column names from `brief`. For properties outside the scope of `edit`, use [dump and build with the original](authoring.md). Rebuilding from scratch may change the profile. For an unfamiliar profile, [compare](validation.md) the columns and their editors after exporting the object again from Designer.

## Reading a known variant

One observed table view at `control[2][2][1]` has kind 15 and 28 entries. Slot 23 holds a count followed by column records. Each record contains an identifier and a wrapper. In `cli.py`, `unwrap_table_column` resolves direct and nested wrappers before `table_columns_from_item_data` reads the body.

| Zero-based index in a 39-entry column body of kind 16 | Value |
|---|---|
| 4, 5 | Width and order |
| 9 | Style |
| 25, 26 | Visibility and read-only flags |
| 27–29 | Column kind, check mode and output mode |
| 30 | Name |
| 37, 38 | Data path mode and editor ID |

Check the shape before interpreting positions in another variant. The wrapper kind and the first value in the column body describe different levels.
