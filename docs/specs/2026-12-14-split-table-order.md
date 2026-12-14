# Preserve split TOML declarations

Sorting a TOML document can fold pieces of a table that appear in several places in the source.
The fold must preserve the path of every value and the source order of array-of-tables elements.
An explicit child header and a dotted key-value can share a path prefix without belonging to the same rendering context.
A child of an array-of-tables element belongs to the last element declared before the child.

The four inputs in [issue #50](https://github.com/AndrewDongminYoo/toml-tidy/issues/50) must retain their `tomllib` data and produce the same text on a second formatting pass.
Existing round-tripping inputs retain their output.
The change operates after parsing and retains the supported parser's input requirements.
