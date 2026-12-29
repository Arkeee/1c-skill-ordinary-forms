# Investigate an unknown property

1. Start with two copies of a small synthetic form. Change a single property in Designer.
2. Compare the XML models from `dump`. If needed, inspect the [raw streams](containers.md) in separate directories.
3. Reverse the change. Check which records changed in the parent and sibling controls.
4. Add a minimal anonymized fixture and test both reading and writing. [Verify](validation.md) the result after importing and exporting it on the target platform.

## Anchor checks

A control can link each edge to its parent. The parent records reverse dependencies grouped by direction. Even empty groups have a count. Dropping one shifts the remaining groups. Check both directions, the offsets and each child's page after a round trip through Designer.

## Public references

- [Infostart article](https://infostart.ru/1c/tools/2838728/) on anchors and layout checks.
- [form-ordinary](https://github.com/dreamadv81/form-ordinary) for comparison of workflows and limitations.
- [Upstream onec-ordinary-forms](https://github.com/mussolene/onec-ordinary-forms) for the original implementation.

Keep the method, anonymized tests and aggregate results. Exclude customer forms, databases, logs and license data.
