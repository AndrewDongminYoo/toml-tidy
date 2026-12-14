# toml-tidy

![Abstract TOML sorting transformation](.github/assets/readme-hero.png)

[![CI](https://github.com/AndrewDongminYoo/toml-tidy/actions/workflows/ci.yml/badge.svg?branch=main)](https://github.com/AndrewDongminYoo/toml-tidy/actions/workflows/ci.yml)
[![PyPI version](https://img.shields.io/pypi/v/toml-tidy)](https://pypi.org/project/toml-tidy/)
[![Supported Python versions](https://img.shields.io/pypi/pyversions/toml-tidy)](https://pypi.org/project/toml-tidy/)
[![MIT license](https://img.shields.io/pypi/l/toml-tidy)](LICENSE)
[![pre-commit integration](https://img.shields.io/badge/integration-pre--commit-FAB040?logo=precommit&logoColor=white)](#pre-commit)
[![Trunk integration](https://img.shields.io/badge/integration-Trunk-4F46E5)](#trunk)

Sort TOML keys while preserving table hierarchy and source formatting where `tomlkit` supports it.

## Install

Install from [PyPI](https://pypi.org/project/toml-tidy/):

```bash
pip install toml-tidy
```

Or as a standalone tool with `uv`:

```bash
uv tool install toml-tidy
```

Or run it once without installing:

```bash
uvx toml-tidy pyproject.toml
```

For development from a local checkout, use `uv tool install .`.

## Usage

```bash
toml-tidy pyproject.toml
toml-tidy pyproject.toml --check
toml-tidy pyproject.toml --diff
toml-tidy pyproject.toml --in-place --order natural
toml-tidy config/*.toml --in-place --scope tables
```

The command accepts one or more file paths and processes each one, so it works directly as a pre-commit or trunk formatter target.
Each path must name a regular file or a symlink to a regular file.
Other paths, including named pipes and directories, produce a file error with status `2`.

In the default mode, sorted TOML is written to standard output.
This mode takes one file path so separate documents never get concatenated.

`--check` writes nothing and exits with status `1` when any file requires sorting.

`--diff` also writes nothing: it prints a unified diff for each file that requires sorting, against exactly what `--in-place` would write, and exits with status `1` when any file requires sorting.
The diff keeps each file's own line endings, so `patch` applies it to the file it came from.
Each header carries the path as it was given on the command line, so pass relative paths and run `patch -p0` from the same directory: GNU `patch` ignores an absolute or `..` header path as unsafe.
A file that requires sorting but whose path `patch` would not read back as exactly that name (leading or trailing whitespace, a control character such as a TAB or line break, or a leading double quote) gets an error with status `2` instead of a diff.
`--diff` cannot be combined with `--in-place` or `--check`.

`--in-place` rewrites each file only when sorting changes it.
If it detects another edit before writing, it reports the affected path on standard error, skips the write, and exits with status `2`.

With multiple paths the worst exit code wins: `2` for any error, else `1` for any `--check` or `--diff` difference, else `0`; an error in one file does not stop the remaining files.

Use `--stdin` to sort one UTF-8 TOML document from standard input.

```bash
producer | toml-tidy --stdin
```

Sort and formatting flags and `--config` work with standard input.
`--stdin` accepts `--check` and `--diff` with the same exit statuses as file input.
Diff headers use the label `<stdin>`.
Combining `--stdin` with a file path or `--in-place` is a usage error.

`--scope` limits what gets sorted: `all` (default) sorts everything, `tables` sorts only sibling table declarations, and `keys` sorts only direct key-value entries.

`--grouped` sorts direct keys within blank-line-separated groups while keeping the groups and their headings in place.
`--no-grouped` overrides a configured `grouped = true`.

`--blank-lines` normalizes blank lines before table headers and at group boundaries when grouped sorting is enabled.

`--line-width` expands single-line arrays whose line would be wider than the given column count.

## Configuration

Defaults can be set in a `.toml-tidy.toml` or `toml-tidy.toml` file, with the keys at the top level, or under `[tool.toml-tidy]` in a `pyproject.toml`.
CLI flags always override the configuration.

```toml
# toml-tidy.toml
order = "natural"   # "alpha" | "version"
scope = "all"       # "tables" | "keys"
first = ["project", "build-system"]
blank-lines = false # true normalizes blank lines
grouped = false     # true sorts keys only within blank-line groups
line-width = 88     # omit to leave array layout alone
```

`first` pins top-level entries by name, in the listed order, ahead of their sorted siblings; it never applies inside nested tables, and it has no CLI flag.

`[[overrides]]` sets ordering rules for tables and arrays by key path.

```toml
# toml-tidy.toml
[[overrides]]
path = "package"              # Cargo.toml
first = ["name", "version"]
last = ["description"]

[[overrides]]
path = "tool.poetry.dependencies"
first = ["python"]

[[overrides]]
path = 'plugins."omo-kit"'
sort = false
```

In a `pyproject.toml` the same entries are written as `[[tool.toml-tidy.overrides]]`.

- `path` (required) is a dotted key, with quoted segments allowed, compared against each table's parsed key path, so `"omo-kit"` and `omo-kit` match the same table.
  Each segment is an `fnmatch` pattern: `*` matches within one segment only, a `[...]` class is part of one segment even when it holds a `.`, and `**` is rejected.
- `first` and `last` pin entries of the matched table, by the leading segment of their key, before and after the sorted rest, in the listed order.
- A name listed in both `first` and `last` is pinned first.
- `sort = false` keeps the matched table's unpinned entries in the order their keys first appear; `first` and `last` still apply, and its child tables still sort unless an override matches them too.
  Child tables declared above the table's own header, such as `[x.z]` before `[x]`, count as appearing after the entries under that header.
  Pieces of one child table, such as a repeated `[[bin]]` or a `[a.b]` declared apart from `[a.c]`, stay together in the order sorting gives them, because TOML parsers read separated pieces back in a different layout.
- Dotted keys such as `z.y = 1` sort by their full path with the keys of the table that holds them, so an override for that table orders them and a `path` that names only the dotted prefix (`z`) has no effect on them.
- Each element of an array of tables matches the array's path.
- When several overrides match one table, the last one wins as a whole; fields are never merged.
- Overrides never apply at the document root, where `first` does.
- `scope` still decides which segment kinds sort inside a matched table.
- An unknown key, a missing `path`, a value of the wrong type, a path that is not a dotted key, or a path segment with an unclosed `[` class is a configuration error.

Unknown keys are rejected so configuration typos cannot silently fall back to defaults.

Discovery follows [Ruff's rules](https://docs.astral.sh/ruff/configuration/#config-file-discovery):

- Each target file uses the closest configuration file found walking up from its directory to the filesystem root.
  With `--stdin`, discovery starts in the current working directory.
- In one directory, `.toml-tidy.toml` wins over `toml-tidy.toml`, which wins over `pyproject.toml`.
  A dedicated file applies even when it is empty.
- A `pyproject.toml` counts only when it contains a `[tool.toml-tidy]` table; one without the table is skipped and the walk continues upward, so a sub-package's `pyproject.toml` does not hide the root configuration.
- Settings are never merged: the closest file is used, and every file above it, or a `[tool.toml-tidy]` table beside a winning dedicated file, is ignored.
- `--config <path>` uses the given dedicated file or `pyproject.toml` for every target and skips discovery.
  A `pyproject.toml` without the table means the defaults.
  A missing or invalid `--config` file exits with status `2` before any target is processed.
- When the hierarchy holds no configuration file, the first existing file among `.toml-tidy.toml`, `toml-tidy.toml` and `pyproject.toml` in the user-level `toml-tidy` directory applies; if there is none, or that directory cannot be located or searched, the defaults apply.
  On Linux and macOS that directory is `$XDG_CONFIG_HOME/toml-tidy` when `XDG_CONFIG_HOME` is an absolute path, else `~/.config/toml-tidy`.
  On Windows it is `%APPDATA%\toml-tidy`, else `~\AppData\Roaming\toml-tidy`.

## pre-commit

```yaml
repos:
  - repo: https://github.com/AndrewDongminYoo/toml-tidy
    rev: v0.7.0 # pin the latest release; the hook ships from v0.2.0 onward
    hooks:
      - id: toml-tidy
```

The hook runs `toml-tidy --in-place`, and `args` are appended to it, so flags are set per repository without losing in-place rewriting:

```yaml
hooks:
  - id: toml-tidy
    args: [--blank-lines, --order, alpha]
```

From v0.7.0, the hook only runs on files ending in `.toml` and on `Pipfile`, so generated lockfiles such as `uv.lock`, `poetry.lock` and `Cargo.lock` are left alone without an `exclude`.

## Trunk

`toml-tidy` is available as an opt-in formatter through [Trunk](https://trunk.io/).

See the [official Trunk plugin definition](https://github.com/trunk-io/plugins/tree/main/linters/toml-tidy) for setup and runtime requirements.

<!-- cspell:words taplo -->

## Using Taplo alongside toml-tidy

Assign one formatter to each file when possible.
Taplo 0.10.0 can reverse toml-tidy's natural key order when `reorder_keys` is enabled.
Taplo can also fold an array that `toml-tidy --line-width` expanded if the array fits on one line at Taplo's width.
[Taplo formatter options](https://taplo.tamasfe.dev/configuration/formatter-options.html)

### Use a different formatter for each file

Put this in the repository root's `.taplo.toml` to leave `pyproject.toml` to toml-tidy.

```toml
exclude = ["**/pyproject.toml"]
```

Run these commands from the repository root.

```bash
toml-tidy --in-place pyproject.toml
taplo fmt
```

Taplo skips `pyproject.toml` and still formats other TOML files.
For example, it changes `port=8080` to `port = 8080` in `settings.toml`.

### Run both checks on the same file

Use this `.taplo.toml` when both tools must check `pyproject.toml`.
Remove any global exclusion for that file so the rule can apply.
The file-specific rule keeps Taplo from reordering keys or changing whether an array spans multiple lines.
It also matches the four-space indentation toml-tidy uses for expanded arrays.
[Taplo file-specific rules](https://taplo.tamasfe.dev/configuration/file.html#rules)

```toml
[[rule]]
include = ["**/pyproject.toml"]

[rule.formatting]
array_auto_collapse = false
array_auto_expand = false
indent_string = "    "
reorder_keys = false
```

To try the shared check, save the following as `pyproject.toml` in a scratch directory with this `.taplo.toml`.

```toml
[tool.example]
item10 = true
item2 = false
names = [ "alpha-example", "beta-example", "gamma-example" ]
```

Format the file once, then run both checks.
Both checks exit with status `0` for this example with Taplo 0.10.0 and a toml-tidy line width of 40.

```bash
toml-tidy --in-place --line-width 40 pyproject.toml
taplo fmt --check pyproject.toml
toml-tidy --check --line-width 40 pyproject.toml
```

## Ordering

`natural` is the default and compares digit runs numerically, so `item2` precedes `item10`.

`alpha` uses case-insensitive lexical order.

`version` follows the [Rust style guide's version sorting](https://doc.rust-lang.org/nightly/style-guide/index.html#sorting) as rustfmt implements it, the order used for Cargo manifests.
Unlike `natural`, it is case-sensitive, so `B` precedes `a`; each `_` sorts right after a space and before any other character, as the guide states rather than first as rustfmt does, so `item_a` precedes `item1`; only ASCII digits form numbers; and among equal numbers the one with more leading zeros comes first, so `v00` precedes `v0`.

All modes compare TOML's parsed logical key, not source quoting.

Dotted keys such as `b.a = 2` sort with their sibling direct keys by their parsed dotted path, segment by segment, so `a` precedes `b.a`, which precedes `b.z`.

For example, `[plugins.omo]` precedes `[plugins."omo-kit"]`, while the quoted spelling remains unchanged in output.

## Preservation

Direct keys and sibling explicit table declarations are sorted recursively within their parent table.

Array-of-tables declarations such as `[[items]]` sort by name among their sibling tables, while the element order inside each array of tables remains unchanged.
When split declarations form one array of tables, its headers use the shared parsed key's spelling.

Parent-child hierarchy remains unchanged.

Standalone comments move with the following key or table declaration.

Whitespace between entries remains after the preceding entry, and trailing whitespace remains at its table boundary, unless `--blank-lines` is enabled.

Inline comments and key quoting remain attached to their parsed `tomlkit` items.

Every non-empty single-line array uses one space after `[` and before `]`, and one space after each separating comma with none before it.
A trailing comma keeps its place at the end of the array.
Empty arrays keep their source layout.
Multi-line arrays keep their layout unless array value ordering is enabled for their path.

Keys inside inline tables are not reordered.

## Array value ordering

Set `sort-arrays = true` in an override to sort array values at matching key paths.
The last matching override determines whether an array is sorted.
Array element positions add no path segment, so `targets.tags` can match `tags` inside an inline table in the `targets` array.

```toml
[[overrides]]
path = "features.*"
sort-arrays = true

[[overrides]]
path = "project.classifiers"
sort-arrays = true
```

String arrays use the active `--order` mode.
Arrays containing integers and floats use numeric order, with NaNs last.
Other arrays keep their value order, including arrays of mixed strings and numbers, Boolean arrays, and arrays without an enabling override.
The normal spacing and line-width rules still apply.

Inside a multi-line array, standalone comments move with the following value and inline comments move with their value.
Comments after the last value stay at the end.
`--scope tables` leaves array value order unchanged.

## Line width

`--line-width` (config: `line-width = 88`) is unset by default and runs after key and table sorting.
It only ever expands an array onto several lines; it never joins a multi-line array back into one.

- An array is measured as the whole line it renders on, including indentation and the key, and is expanded when that line exceeds the given width.
- A comment trailing the array is not counted, because expanding the array moves the comment but cannot shorten it.
- Only an array that is the direct value of a key is measured, since only that array occupies a line of its own. Arrays nested inside another array or an inline table share their parent's line and are left alone.
- An array that already spans several lines is never measured or rejoined, so a second run changes nothing.
- An empty array is never expanded, because doing so cannot make its line shorter.
- An array stays on one line when expanding it would make it more than 16 times as long as the line it sits on, which only a deep indent over many very short values reaches; output therefore stays proportional to the input.
- An expanded array reuses the line ending of the line it sits on, so a CRLF or mixed-ending document keeps its endings.

## Blank lines

`--blank-lines` (config: `blank-lines = true`) is off by default and runs after key and table sorting.
It rewrites blank lines only, never comments or values:

- Exactly one blank line precedes every table and array-of-tables header, above the comment run attached to that header rather than between the comment and the header.
- With `--grouped`, exactly one blank line separates adjacent groups of keys.
- Other blank lines between keys, inside a comment run, and at the end of the file are removed.
- The document's first rendered line never gains a blank line above it.
- Blank lines inside multi-line string values belong to the value, not to the layout, and are untouched.

Given this input:

```toml
a = 1

b = 2
[x]
p = 1


[y]
q = 1
```

`toml-tidy --blank-lines` produces:

```toml
a = 1
b = 2

[x]
p = 1

[y]
q = 1
```

The result is stable, so `--check` reports a file once and reports it clean after `--in-place` fixes it.

Use `--grouped` to keep separate sets of keys in their original order, such as dependency groups headed by `# internal` and `# external`.
Each group's keys use the active ordering rules and its heading stays above the group.

## Development

Run the same quality gates enforced by CI before committing:

```bash
uv sync --locked
uv run --no-sync pytest
uv run --no-sync python -m unittest discover -s .trunk/configs/tests -v
uv run ruff check src tests
uv run ruff format --check src tests
uv run basedpyright
```

CI runs the test suite on Python 3.12 and 3.13 against `tomlkit` 0.15.0 and 0.15.1 because the sorter intentionally isolates a dependency on `tomlkit`'s private container representation.
The commands above test the locked dependency set; CI replaces `tomlkit` with each explicit matrix version before running the tests.
Run `trunk check --all --no-fix --jobs=2` for the full local tool suite; Trunk's Ruff integration runs linting, so the separate Ruff format check above remains required.
TruffleHog runs offline with `--no-verification --no-update`; its filesystem reader preserves decoded findings when their original values do not appear literally in a file.

## Releasing

A release is prepared on a `release/vX.Y.Z` branch: bump `project.version`, run `uv lock`, date the CHANGELOG section and add its compare link, and update the pre-commit `rev` above.

**Merge that pull request first, then tag the merge commit and push the tag.** Pushing the tag runs the tests, publishes to PyPI, and creates the GitHub Release from the tagged CHANGELOG section. A tag on any commit `main` has never pointed at is refused before anything is published — tagging a branch tip puts the artifact on PyPI before that branch's own review has landed on it, and the commit that was merged does not carry what the review added.
