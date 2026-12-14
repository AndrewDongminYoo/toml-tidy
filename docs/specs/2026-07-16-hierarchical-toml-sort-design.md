# Hierarchical TOML Sort Design

## Goal

Provide a command-line tool that alphabetically, naturally, or by Rust-style version order sorts keys inside each TOML table while preserving the document hierarchy, comments, and existing formatting as far as `tomlkit` permits.

## Scope

The tool accepts one or more TOML files and supports previewing required changes or rewriting each file in place.

It preserves parent-child table hierarchy while sorting sibling explicit table declarations at every level.

It sorts direct key-value entries that belong to the current table, including scalar, array, inline-table, and dotted key-values.

It recursively sorts explicit child tables.

Array-of-tables declarations sort by name among sibling table declarations.

It preserves array-of-tables element order and only recursively processes eligible nested tables inside each element.

## Command-Line Contract

`toml-tidy PATH` writes the sorted document to standard output.
The default output mode takes one path.
Multiple paths require `--check`, `--diff`, or `--in-place`.

`toml-tidy --stdin` reads one UTF-8 document and uses the same sort and formatting settings as a file input.
It accepts `--check` and `--diff`, with `<stdin>` as the diff header label.
File operands and `--in-place` are invalid with `--stdin`.
Implicit configuration discovery starts in the current working directory.

`toml-tidy PATH... --in-place` rewrites each path only when sorting changes it.

Every input operand must resolve to a regular file.
The CLI checks the resolved file type before opening it and verifies the opened descriptor before reading.
On POSIX it opens file operands in non-blocking mode, so replacing a path with a named pipe between checks does not stall the command.
Configuration reads use the same checks because an operand such as `pyproject.toml` can also be opened during discovery.

`toml-tidy PATH... --check` writes no file, returns zero when every path is already sorted, and returns one when sorting would change any of them.

With multiple paths the command processes every file and returns the worst exit code: two for any error, else one for any check difference, else zero.

`--order alpha` uses a case-insensitive lexical key order.

`--order natural` is the default and compares consecutive decimal digits numerically while otherwise using case-insensitive text.

`--order version` uses the Rust style guide's version sorting as rustfmt's `version_sort` implements it, except that each `_` sorts immediately after a space and before any other character as the guide states (rustfmt puts it first): case-sensitive code points, ASCII digit runs compared numerically, and more leading zeros first when everything else ties.

All order modes compare a key's parsed logical value, not its source spelling.

For example, `[plugins."omo-kit"]` and `[plugins.omo]` compare as `omo-kit` and `omo` while retaining their original quoted or bare syntax in output.

`--scope all` is the default and sorts both segment kinds; `--scope tables` sorts only sibling table declarations, and `--scope keys` sorts only direct key entries, each leaving the other segment kind in source order.

## Python API Contract

`toml_tidy.sorter.sort_toml` leaves argument-domain validation to its caller for every parameter:

| Parameter         | Caller-supplied domain                                                            |
| ----------------- | --------------------------------------------------------------------------------- |
| `source`          | A `str` containing TOML source; parser errors propagate.                          |
| `order`           | `OrderMode.NATURAL`, `OrderMode.ALPHA`, or `OrderMode.VERSION`.                   |
| `scope`           | `Scope.ALL`, `Scope.TABLES`, or `Scope.KEYS`.                                     |
| `first`           | A tuple of strings naming top-level entries to pin.                               |
| `blank_lines`     | A `bool`.                                                                         |
| `grouped`         | A `bool`.                                                                         |
| `line_width`      | `None` or a positive integer, excluding `bool`.                                   |
| `overrides`       | A tuple of `Override` values; the last match for a table wins.                    |
| `array_overrides` | A tuple of `ArrayOverride` values with a path pattern and a Boolean sort setting. |

The function performs no runtime argument validation and guarantees no particular behavior or exception for values outside these domains.
Type annotations and static checking help typed callers, but `int | None` cannot enforce positivity or exclude Python's `bool` subclass of `int`.
Callers must check those constraints themselves when accepting external input.
The CLI continues to validate its own flags and configuration; this library contract adds no runtime checks or new exception behavior.

## Configuration

Per-file defaults come from the closest configuration file found walking up from each target file's directory to the filesystem root, following Ruff's discovery rules.
In each directory `.toml-tidy.toml` wins over `toml-tidy.toml`, which wins over the `[tool.toml-tidy]` table of `pyproject.toml`; a dedicated file applies even when empty, and a `pyproject.toml` without the table is skipped.
The closest file is used alone, with no merging across files.
`--config <path>` replaces discovery for every target, and is validated once before any target is processed.
When the hierarchy holds no configuration file, the first existing file in the user-level `toml-tidy` directory applies (`$XDG_CONFIG_HOME` when absolute, else `~/.config`; on Windows `%APPDATA%`, else `~\AppData\Roaming`).
A user-level directory that cannot be located or searched counts as holding no file, so the defaults apply.

Supported keys are `order`, `scope`, `first`, `blank-lines`, `grouped`, `line-width`, and `overrides`; CLI flags override `order`, `scope`, `blank-lines`, `grouped`, and `line-width`, while `first` and `overrides` are configuration-only.

`first` lists top-level entry names that are pinned ahead of their sorted siblings in the listed order, matched against the leading segment of the parsed key path, and never applies inside nested tables.

When a segment kind is excluded by `scope`, `first` cannot move entries of that kind because the segment is not reordered at all.

`overrides` is an array of tables with the keys `path` (required string), `first` and `last` (lists of strings), `sort` (boolean, default true), and `sort-arrays` (boolean, default false).
`path` is a dotted key whose quoted segments decode as TOML strings; each segment is an `fnmatch` pattern matched with `fnmatchcase` against the parsed logical key path of a table, so `*` never crosses a segment and `**` is rejected.
In a bare segment a closed `[...]` class is one token, so a `.` inside it does not split the path.
Each element of an array of tables matches the array's own path, and no override matches the document root.
When several overrides match one table, the last matching entry wins as a whole and its fields are never merged with another entry.
The same matching and precedence apply to array paths when the last matching override enables `sort-arrays`.
Array ordering runs after the table round-trip comparison so an intentional change to value order cannot affect the split-table compatibility decision.
In a matched table, `first` and `last` pin entries by the leading segment of their key path before and after the sorted rest, in both key and table segments, and never apply in child tables.
A name in both `first` and `last` is pinned first.
`sort = false` replaces the sort key of the matched table's unpinned entries with the position where their leading key segment first appears in the parsed body; `first` and `last` still apply, and child tables still sort under their own rules.
The parsed body is the one the parent's sibling-table merge leaves.
A piece declared above the table's own header, such as `[x.z]` before `[x]`, keeps its prior placement when that placement preserves parsed data and produces a fixed point.
When that placement would change array-of-tables element order, the earlier declarations precede the later ones in the merged body.
Entries that share a leading segment are pieces of one child table, so they stay adjacent and keep the order sorting gives them, because tomlkit reads separated or reordered pieces back in a different layout.
The segment still goes through `_sort_segment`, so sibling-table merging and comment hoisting run exactly as for a sorted table, and with no override the output is byte-identical to a run without this feature.
Dotted keys sort by their full path in the key segment of the table that holds them, so only an override that matches that table orders them; a `path` naming only the dotted prefix has no effect on them.
An unknown override key, a missing or non-string `path`, a path that is not a dotted key, a segment with a `[` that opens no closed class (which `fnmatch` would silently read as a literal), `first` or `last` that is not a list of strings, or a non-boolean `sort` is a configuration error.

An unreadable configuration file or an invalid configuration value reports `{config path}: {message}` on stderr and exits with code two.

Unknown keys in a configuration file are invalid and report the same configuration error rather than being silently ignored.

## Representation Strategy

The implementation parses source with `tomlkit` and serializes the same document object after reordering its parsed container body.

Each sortable key is moved together with its `tomlkit` key and item objects so quoted spelling, inline comments, and item-level trivia remain attached.

Every non-empty single-line array uses one space after `[` and before `]`, one space after each separating comma, and none before it.
A trailing comma retains its place at the end of the array.
This rule applies recursively to nested arrays.
Empty and multi-line arrays retain their source layout.

The opt-in `line-width` setting expands a single-line array when the line it renders on, including indentation and the key, exceeds the configured column count.
A comment trailing the array is excluded from that measurement, because expanding the array relocates the comment without shortening it.
Only an array that is the direct value of a key is measured, since only that array occupies a line of its own; arrays nested inside another array or an inline table share their parent's line.
Expansion never runs in reverse, and an array already spanning several lines is never measured, so a second run over expanded output changes nothing.
An empty array is never expanded because doing so cannot shorten its line.
An array also stays on one line when its expanded text would exceed 16 times the length of the line it occupies: every value gains the array's indent, so a deep indent over many short values would otherwise multiply the output, and the bound keeps output linear in the input.
The decision depends only on the array itself, so a second run makes the same choice.

An expanded array is laid out in the line ending of the line it occupies, taken from the array's own trivia, so a CRLF or mixed-ending document retains its endings.

Standalone comments are assigned to the following sortable key and move with that key, while blank lines between entries remain after the preceding entry.

Comments directly before a table declaration move with that declaration when sibling tables are reordered.

Blank lines at the end of a key or table segment stay at that segment boundary.

The opt-in `grouped` setting splits direct-key segments at blank lines and leaves a group's leading trivia ahead of its sorted entries.
Sorting and pinning apply within each group.
The opt-in `blank-lines` setting normalizes table separators and retains one blank line at each enabled group boundary.
The sorter and normalizer identify group boundaries from the same inter-key trivia.

The implementation uses the parsed container body because `tomlkit`'s public mapping mutation API preserves insertion positions instead of exposing an ordering operation.

This dependency on a private representation is isolated in one module and protected by regression tests against the pinned `tomlkit` version range.

## Error Handling

Invalid TOML reports the parser error with the input path and leaves the file unchanged.

In-place output rejects targets without a writable mode bit or effective write access, then normally writes to a temporary file in the destination directory, synchronizes the complete output, and atomically replaces the resolved target; failures before replacement leave the original file unchanged.

When hard links, directory permissions, or ownership prevent a safe replacement but the existing file is writable, in-place output rewrites the existing inode so linked or group-writable files remain consistent and retain their metadata.

On Windows, in-place output rewrites the existing file so its owner and DACL remain attached; this platform-specific path is not atomic.

On platforms that expose file ownership, atomic replacement preserves the target's user and group ownership and uses the standard library to copy its permission mode and other supported metadata.

A target carrying an access-control list the replacement cannot reproduce joins hard-linked targets on the rewrite-in-place path, so access granted or denied by an ACL rather than by the permission mode survives the write. On macOS that means any extended ACL: the standard library's metadata copy does not carry one and offers no way to read one, so the check is bound to the platform's own `acl_get_file`. A lookup that fails for any reason other than the file having no ACL counts as carrying one, since a check that could not run is not an answer. On Linux the same metadata copy carries extended attributes across, so the write normally stays atomic — but every extended attribute of the replacement, by name and value, is compared against the target's before it is put in place, and any difference keeps the inode instead. That covers a POSIX ACL, a security label, an integrity or capability attribute, and a filesystem-specific one alike; a filesystem without extended attributes counts as having none. Both directions matter: the standard library swallows a refused attribute write, so it can report success having carried nothing, and the temporary file is created in the target's own directory, so an inheritable entry there lands on a replacement whose target had none — handing the file an access rule it never carried. A comparison that cannot read an attribute counts as a difference unless the error says the attribute is absent, on the same reasoning that governs the macOS lookup. Where no attribute API exists at all, only macOS may still replace, and only after its own lookup finds the replacement free of an ACL. Any other POSIX platform keeps the inode unconditionally, trading atomicity it cannot confirm is safe for metadata it would otherwise drop.

A set-user-ID or set-group-ID target is refused on the rewrite-in-place path rather than rewritten. Writing clears those bits from its first byte, and putting them back is not reliably available: it needs ownership the writer need not have, and for set-group-ID a `chmod` by a caller outside the file's group clears the bit while reporting success, so even asking whether a restore would work destroys what it asks about. The replacement path is unaffected — `shutil.copystat` carries the mode across intact — so an ordinary set-ID file is still sorted in place; only one that also carries a hard link or an ACL, whose attributes the replacement could not reproduce, or that sits on Windows, is declined.

A target that may carry Linux file capabilities (`security.capability`, or an attribute list that cannot be read) is refused on the rewrite-in-place path for the same reason: the kernel drops file capabilities on the first write. On the atomic path a caller allowed to set them carries them across and the file is sorted; otherwise the replacement lacks them, the comparison sends the file to the rewrite-in-place path, and it is refused there.

In-place output records the open source's device, inode, size, and modification time before reading.
On POSIX it also records the metadata change time, which can reveal edits even when the modification time was restored.
A duplicate of the source descriptor stays open until the write ends so the inode number cannot be reused meanwhile.
The resolved target is compared against the recorded state before preparing the write.
The comparison runs again immediately before replacing the target, using `lstat` to check the directory entry itself, or immediately before truncating the opened descriptor.
A mismatch exits with status `2` and leaves the file untouched.
Detection depends on the filesystem reporting a change before the final comparison.
An edit after that comparison can still race with the write.

`--in-place` and `--check` are mutually exclusive.

A missing or unreadable path (including a directory) reports `{path}: {message}` with exit code two and does not stop the remaining paths.

Every error is one stderr line: C0 and C1 control characters (TAB, line breaks, ESC, DEL), U+2028, U+2029, and the surrogates an undecodable filename byte arrives as are printed as their Python `repr` escapes (`\t`, `\x1b`, ` `, `\udcff`) wherever they occur in the path or the message.
Other characters, including format characters such as U+200D used in emoji sequences, are printed as they are.

## Tests

Unit tests cover alpha, natural, and version ordering (including the Rust style guide's example list), case-insensitive tie behavior, recursive nested-table handling, parsed ordering for quoted and dotted keys including table headers, comments, inline comments, blank lines, arrays of tables, scope-limited sorting, and `first` pinning.

CLI tests cover standard output, check-mode exit codes, in-place rewriting, invalid TOML without mutation, multi-path aggregation, and configuration file discovery and resolution including precedence, `--config`, the user-level fallback, CLI override, and invalid values.

Array spacing and `line-width` expansion are additionally checked by a permutation sweep over block shapes, option combinations, and line endings, asserting idempotence, unchanged parsed data, and the spacing and width properties against the dumped text rather than the measuring code.
The sweep derives widths from each fixture's own rendered line lengths so every array line becomes a boundary case; fixed widths alone left an off-by-one in the measurement undetected.

The test fixtures assert exact serialized output for preservation-sensitive cases and parse the output again to confirm valid TOML.

## Non-Goals

The first release does not reorder array elements or keys inside inline tables.

It does not join a multi-line array back onto one line, and it does not normalize whitespace inside inline tables.

It does not claim byte-for-byte preservation for every TOML construct beyond the covered `tomlkit` behavior.
