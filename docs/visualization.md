# Inspect an ordinary form offline

All examples run from the skill folder. Substitute Form.bin for the XML path to include legacy binary page guides and embedded images.

```text
python ordinary_forms.py preview examples/tabs/Form.xml -o work/plain.html
python ordinary_forms.py preview examples/tabs/Form.xml -o work/inspect.html --interactive --size 900x550
python ordinary_forms.py preview result.bin --before original.bin -o work/compare.html --size 1200x720
python ordinary_forms.py preview result.bin -o work/result.svg --size 1200x720
```

Plain HTML stays script-free. Interactive HTML includes a fixed script authorized by a content security policy. It requires a modern browser, works locally, and has no external dependencies. Treat exported files as private. They may contain form text, names, data paths, handler names, hidden controls and images.

## Inspect

- Enter width and height in form units, then press Enter. Alternatively drag the green corner. Design returns to the current form's original size. Reset restores the requested size. Fit toggles between fitting the canvas and 100% scale.
- Click a control or choose one from the selector. The side panel shows coordinates, selected properties, column summaries and event handlers. Hidden reveals hidden controls at reduced opacity. Names shows control identifiers.
- Anchors draws connections for the selected item on the active page. Cross-page targets can appear in the list without a line. Guides displays page guides when available. Splitters represent design geometry only.
- Overlaps highlights collisions on the same page. Click a finding to navigate. Intentional stacking and changes made by BSL at runtime may explain findings. The browser checks bounds and intersections. Run [lint](validation.md) separately for structural checks.

## Compare

The positional input is the new form. Pass the original to `--before` to enable two synchronized panes. Green marks additions, red marks removals and amber marks changes. The inspector compares names, types, page paths, geometry, bindings and displayed properties. Unique names are matched case-insensitively. Repeated names use their IDs as well. A rename can appear as removal plus addition. The comparison does not inspect module bodies, raw stream records or every control property.

## Accuracy and export

Python projects the requested snapshot. Intermediate sizes use an independent horizontal and vertical displacement estimate from the design size and a larger projection. Rounding, complex relationships and minimum sizes can cause differences. For a specific size rerun with `--size`. Neither mode models the complete 1C runtime, actual fonts, side tabs or custom controls.

CLI SVG is a standalone vector snapshot with the first page of each panel active and hidden controls omitted. Use **Export SVG** in the inspector to save the visible tabs, current size and active overlays of a single pane. The exported SVG has no script. This does not modify the source form.
