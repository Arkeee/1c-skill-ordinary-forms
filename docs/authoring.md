# Create and edit ordinary forms

[Overview](../README.md) · [Tabbed example](../examples/tabs/Form.xml) · [Commands and module](../examples/authoring/Form.xml)

## Edit an existing form

Use a fresh output directory for each dump. Keep the original file and work on a copy.

```text
ordinary-forms brief original/Form.bin --find Code --limit 5
ordinary-forms dump original/Form.bin -o work/Form.xml
```

Edit the relevant XML nodes or `work/Form/Module.bsl`. Leave IDs, serialization profiles, resource files and unrelated fields intact. With `--base`, a missing module file retains the original module. An empty module file clears it.

```text
ordinary-forms build work/Form.xml --base original/Form.bin -o result/Form.bin
ordinary-forms dump result/Form.bin -o check/Form.xml
ordinary-forms preview result/Form.bin -o result/form.html --size 1200x720
```

Compare the edited sections in both XML files. When moving a control, move both edges along the affected axis. If present, `right` and `bottom` must agree with the position and size. Preserve `Bindings`, both `From` and `To`, parent dependency groups and referenced IDs. Targets include `parent`, `element`, `self` and `none`.

A changed binding or missing default button can block a build. Inspect the differences first. Only for a deliberate layout change, use `ordinary-forms build-bin --xml work/Form.xml --base original/Form.bin --out-bin result/Form.bin --verify --allow-layout-loss`. This relaxes preservation checks. Recheck the object in a test configuration.

## Create a form

```text
ordinary-forms new draft --title "Price list" --columns Code,Product,Price
ordinary-forms brief draft/Form.xml --find Product
```

Edit `draft/Form.xml`. Add an optional module at `draft/Form/Module.bsl`. The resulting `Form.bin` contains the form and module. The owning object's metadata stays separate.

The root `<Form version="0.1">` uses the XML model version, independent of the package version. Set `Title`, `Width`, `Height`, optional `Events` and `Attributes`, then `Pages/Page`. Give each control a unique name and an explicit position. New controls can receive IDs automatically.

```text
ordinary-forms validate --xml draft/Form.xml
ordinary-forms lint draft/Form.xml --size 1200x720
ordinary-forms build draft/Form.xml -o result/new.bin
ordinary-forms lint result/new.bin --size 1200x720
```

## Position and resize controls

```xml
<Position left="12" top="38" width="576" height="310" anchors="left right top bottom"/>
```

Coordinates use form units relative to the parent. In a 600 × 360 window this table leaves 12 units at the right and bottom. At 1200 × 720 it grows to 1176 × 670. Reserve space below the table for any buttons.

| Goal | `anchors` |
|---|---|
| Keep a control at the top left | `left top` |
| Stretch a heading horizontally | `left right top` |
| Keep a fixed-size button at the bottom right | `right bottom` |
| Stretch a bottom status line horizontally | `left right bottom` |
| Stretch a panel or table on both axes | `left right top bottom` |

A single anchor on an axis preserves the size. Opposite anchors preserve both margins. Anchor nested controls to their own panel. For standard horizontal tabs the package subtracts 2 units from the panel width and 20 from its height. For other styles use explicit bindings from a verified example. Each `Pages/Page` defines a page.

Use `anchors` only for new layouts without a serialization profile. Do not mix it with `Bindings`, `layoutTail` or `--base`.

## Data and columns

Set `Table/DataPath` to the form attribute name. For example, the [tabbed form](../examples/tabs/Form.xml) uses this attribute.

```xml
<Attribute name="Данные">
  <Type><Pattern><PatternItem code="ValueTable"/></Pattern></Type>
</Attribute>
```

Define columns under `Table/Columns`. The `new` command creates string columns. For a numeric price, change the type and check that the module supplies matching values.

```xml
<Column name="Price">
  <Title><Item lang="ru">Цена за единицу</Item></Title>
  <DataPath>Price</DataPath>
  <Width>18</Width>
  <Type><Pattern><PatternItem code="N"/></Pattern></Type>
</Column>
```

- Type codes `S`, `N`, `B` and `D` denote string, number, boolean and date. A reference requires `code="#"` and a known type `uuid`. Preserve existing `dataLinkKind`, `dataLinkSlot` and `dataLinkUuid`.
- `saveValue="true"` belongs to the form attribute. `Column/Width` controls the column width. `Position@width` controls the entire widget. A width of `3e1` means 30.
- Swap the `order` attributes to reorder two exported columns. Give new columns unique names, paths and types. Avoid copying another column's UUID or editor descriptor.
- A boolean column can use `<EditorControl>CheckBox</EditorControl>`. See the [editor example](../examples/authoring/Form.xml).
- Preserve `ValueDescriptor` for styling and width edits. For an input editor, the optional flags `ChoiceButton`, `ChoiceListButton` and `ClearButton` follow that descriptor and precede `Events`. Use `true` or `false`. Check events and selection settings after changing editors.
- XML order matters. Run `ordinary-forms schemas` and find `TableColumnType` in the ordinary form schema.

## Colors, events and default buttons

Set a custom text color with `<TextColor>#164D78</TextColor>`. Omit the background color to keep the system default.

For an event, use the procedure name as the text in `<Event name="ПриОткрытии">ПриОткрытии</Event>`. Command actions use `<Action handler="КнопкаВыполнитьНажатие"/>`. Match handlers to actual module procedures. Mark at most one default push button with `<DefaultButton>true</DefaultButton>`.
