# Sort values at configured array paths

A key-path override with `sort-arrays = true` sorts the values of the array at each matched path.
The last matching override supplies the setting.
The matcher uses logical TOML key segments for ordinary, dotted and quoted keys, including arrays inside inline tables and array-of-tables elements.
Array elements add no path segment, so `targets.tags` matches the `tags` key in an inline table inside the `targets` array.
Arrays without an enabling override retain their value order, as do arrays when using the tables-only scope.

Arrays of strings use the active string ordering mode.
Arrays containing only integers and floats use numeric order, with NaNs after other numbers in their original relative order.
All other arrays retain their value order.
A standalone comment inside an array follows the next value when it moves, an inline comment follows its value, and trailing standalone comments stay at the end.
Existing array spacing and line-width rules still apply.

[Issue #38](https://github.com/AndrewDongminYoo/toml-tidy/issues/38) is satisfied when selected arrays sort without changing their values, other arrays retain their order, and a second run produces the same text.
