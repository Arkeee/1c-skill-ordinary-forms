# Generate ordinary forms

Use `generate` to build a new layout without coordinates, donor files or a running infobase. Choose a **new directory**. The command stages Form.xml and Form.bin together, validates the XML, reads back the binary and checks IDs, data links, type patterns, column order, anchors and geometry at the requested size and a larger size. It leaves existing directories alone.

## From a request

Translate the request into the [order example](../examples/generate/order.json) format. Preserve the requested order of fields, tables and columns. Keep data identifiers distinct from user-visible captions.

```text
ordinary-forms generate draft --spec examples/generate/order.json --width 760
ordinary-forms preview draft/Form.bin --interactive --size 960x640 -o order.html
```

- Required: a title and at least one field or table. Use unique identifiers, ignoring case. Strings abbreviate entries with just a name. Optional titles default to the name.
- Fields and columns accept S (string, default), N (number), D (date), B (boolean), or an explicit nonzero 1C reference **type** UUID. Use a known type from the same configuration. Boolean fields become checkboxes.
- Tables require nonempty columns. Each standalone table uses a ValueTable attribute. Each button has a name and optional title. Explicit buttons have no generated handlers.
- The top command bar uses the form as its source. Each table has its own auto-filled bar. Without explicit buttons, the bottom form bar provides Execute and the standard Close command. The generator writes the empty Designer-style Execute handler to `Form/Module.bsl` and embeds it in `Form.bin`. Execute has no application logic until you implement it. Keep the module beside the XML when rebuilding. Toolbar symbols in the preview are illustrative.

## Size and layout

With six or more fields the generator uses two columns if they fit. More than ten rows of fields are split across tabs. Tables stretch in both directions. Multiple tables have separate pages. Buttons align to the bottom right. The default margin is 12 form units with 8-unit gaps. Caption measurements are estimates. Specify `--width` or `--height` to override the initial size. A size below the calculated minimum fails with the required dimension.

## From metadata

Use the exported **object XML**, not a managed form or Configuration.xml. Preserve the export's folder structure so a reference such as CatalogRef.Customer can resolve to its GeneratedType/TypeId. Only referenced object definitions are opened. Substitute names from your own export.

```text
ordinary-forms generate entry --metadata Documents/Order.xml --fields Customer,Approved --section Goods:Product,Quantity
ordinary-forms generate items --metadata Catalogs/Product.xml --kind list --fields SKU,Price
ordinary-forms generate selection --metadata Catalogs/Product.xml --kind choice --fields SKU,Price
ordinary-forms generate rates --metadata InformationRegisters/Rates.xml --kind record
ordinary-forms generate bound --metadata Documents/Order.xml --bind --fields Customer --section Goods
```

- With no selection, include all applicable custom attributes, dimensions, resources and tabular sections. With `--fields`, include just those fields and the explicitly requested sections. Use `--fields -` for sections alone. Repeat `--section Name[:Column,Column]`. Preserve the exact names of the exported XML files.
- Default forms have local attributes. Object and record layouts show fields. A catalog group layout filters out item-only members. Lists and choice layouts use read-only local tables with multiple and single selection respectively. They do not retrieve records or return a choice automatically. Reports, processors and registers can supply layouts, without a native object binding.
- `--bind` is experimental for document objects and catalog items or groups. It uses the owner's Object TypeId, member UUIDs, section TypeIds and column UUIDs. Check these files in a matching Designer and client before deployment. This does not register a new metadata object, package an EPF or provide posting logic.
- Only a single supported type per member is accepted. Standard system attributes, type qualifiers, defined types, dynamic types and compound types are not fully modeled. Unsupported field types stop generation unless you explicitly add `--skip-unsupported`. Read and report every entry in omissions.json when present. Misspelled selections and unresolved reference files still fail.

Keep Form.xml for authoring. For later changes to the binary, make a fresh dump and follow [the existing form workflow](authoring.md).
