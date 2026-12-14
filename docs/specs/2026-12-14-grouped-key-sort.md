# Sort keys within blank-line groups

`--grouped` and `grouped = true` sort direct keys within each blank-line-separated group.
The order of groups and their leading comment runs remains the same.
Ordering modes and pins apply within each group.
Sibling table declarations keep their existing ordering rules.
`--no-grouped` overrides the configured value.

With `--blank-lines`, retain one blank line at each group boundary and apply the usual normalization elsewhere.
Blank lines inside values do not create group boundaries.

The [issue #36 example](https://github.com/AndrewDongminYoo/toml-tidy/issues/36) retains both comment headings and sorts the two keys under each.
Grouped output preserves parsed data and reaches a fixed point in one pass.
