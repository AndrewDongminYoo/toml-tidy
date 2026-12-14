# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## Project

CLI tool that sorts TOML keys within each table while preserving table hierarchy, comments, and source formatting via `tomlkit`.
Python 3.13, managed with `uv`, packaged with `uv_build`.

## Commands

```bash
uv sync --locked                       # install locked deps (dev group included)
uv run --no-sync pytest                 # run all tests with the synced deps
uv run --no-sync python -m unittest discover -s .trunk/configs/tests -v # test the secret reader
uv run --no-sync pytest tests/test_sorter.py -k <name> # run a single test
uv run ruff check src tests           # lint (select = ALL)
uv run ruff format --check src tests  # check formatting
uv run basedpyright                   # type check (typeCheckingMode = all)
trunk check --all --no-fix --jobs=2    # full local lint suite
uv run toml-tidy <file>  # run the CLI
```

`pytest` runs with `filterwarnings = ["error"]` — any warning fails the test.
The pre-push hook runs Trunk's changed-file checks.
Trunk's Ruff integration runs linting, so its result does not replace the separate `ruff format --check` gate used by CI.

## Architecture

Two modules under `src/toml_tidy/`:

- `cli.py` — Typer app, one command for file paths or one document from `--stdin`.
  File operands must resolve to regular files.
  Standard input is decoded as UTF-8 and uses the same check and diff modes as file input.
  Its configuration discovery starts in the current working directory.
  Exit codes: `0` sorted/clean, `1` `--check` or `--diff` found changes needed, `2` any error (TOML parse, encoding, filesystem, recursion, invalid config, a `--diff` path that `patch` could not read back from its header), reported as `{path}: {message}` on stderr with no traceback through `_report`, which writes every `_UNPRINTABLE` character (C0/C1 controls, U+2028/U+2029, surrogates) as its `repr` escape so one error stays one line. With multiple paths every file is processed and the worst code wins. `--in-place`, `--check` and `--diff` are mutually exclusive; `--in-place` writes only when sorting changes the content.
  `_require_unchanged_file` compares the source's device, inode, size, modification time, and POSIX metadata change time with the resolved target and checks again before replacement or truncation.
  Because `copystat` silently skips an attribute it cannot set, `_attributes_match` compares every extended attribute (name and value) of the replacement with the target before the rename and keeps the inode on any difference or read error; `_write_existing` refuses a file that may carry `security.capability`, which the kernel drops on write; `--diff` prints a unified diff of the raw source against exactly that output (line endings restored, `\ No newline at end of file` marked, each header name ended with a TAB) to stdout as bytes; a path that `patch` would not read back as exactly that name (`_patch_reads_back`: leading or trailing whitespace, a control character, or a leading `"`) is refused instead, because no header quoting works for both GNU and BSD `patch`. Per-file defaults come from the closest config file walking up from each target, following Ruff's discovery: `.toml-tidy.toml` > `toml-tidy.toml` > `pyproject.toml` per directory, a `pyproject.toml` counts only with a `[tool.toml-tidy]` table, nothing is merged, and the user-level `toml-tidy` config directory is the fallback (keys: `order`, `scope`, `first`, `blank-lines`, `grouped`, `line-width`, `overrides`). One `_Discovery` per invocation memoizes it: each directory is searched, each config file parsed, and the user directory probed at most once, and a memoized failure is raised again for every target that reaches it. `--config <path>` skips discovery and is validated once before any target. `--order`/`--scope`/`--blank-lines`/`--grouped`/`--line-width` flags override, `first` and `[[overrides]]` are config-only; `_split_key_pattern` turns an override `path` into one `fnmatch` pattern per dotted-key segment (a closed bare `[...]` class is one token), and `_unclosed_class` rejects a `[` that `fnmatch` would silently read as a literal. `line-width` must be a positive integer; `bool` is an `int` subclass in Python, so the parser rejects it explicitly.
- `sorter.py` — all sorting logic. `sort_toml(source, order, scope, first, *, blank_lines, grouped, line_width, overrides, array_overrides)` is the public entry point.
  `overrides` takes `Override` values and `array_overrides` takes `ArrayOverride` values.

### How sorting works (sorter.py)

The sorter mutates `tomlkit`'s parsed `Container.body` directly (a list of `(Key | None, Item)` tuples), because tomlkit's public mapping API preserves insertion order and offers no reorder operation. This private-representation dependency is deliberately isolated to this one module and pinned via the `tomlkit>=0.15.0,<0.16` range — regression tests guard it.

Key invariants (documented in `docs/specs/2026-07-16-hierarchical-toml-sort-design.md`):

- Sorting happens per **segment**: a run of direct keys, or a run of sibling explicit `Table`/`AoT` declarations. Segments never mix — a table run and a key run are sorted independently. An `AoT` (array of tables) sorts by name among its sibling tables like any other segment member; only the order of elements **within** an AoT is preserved.
- `grouped` further splits direct-key segments at blank lines, keeping each group's leading comment run in place.
  Both sorting and blank-line normalization read the same group boundaries from the parsed trivia.
- Sort keys compare the **parsed logical key** (`Key.key`), not source spelling — `[plugins."omo-kit"]` compares as `omo-kit` but keeps its quotes in output.
- `natural` order (default) compares digit runs numerically (`item2` < `item10`); `alpha` is case-insensitive lexical. All modes append the raw key as a tiebreaker. `version` (`_version_key`) ports rustfmt's `version_sort` from the Rust style guide's "Sorting" section as a tuple key: case-sensitive code points, each `_` and each space its own chunk with `_` ranked right after the space (the guide's rule; rustfmt puts `_` lowest, which differs only for quoted keys holding a space), ASCII-only digit runs, text against a number decided by the text's first character, and leading-zero counts appended after every chunk under the lowest tag, so more zeros sort first only when all chunks tie.
- Standalone comments attach to the **following** key/table and move with it; whitespace stays after the **preceding** entry; trailing whitespace stays at the segment boundary. This attachment/hoisting logic spans `_sort_segments`, `_sort_segment`, `_hoist_header_comments`, `_pop_trailing_comment_run`, and `_restore_comment_attachment`.
- A dotted key-value (e.g. `a.b = 1`) parses as a `Table` entry but sorts together with direct keys in the same key segment, compared by its full dotted path; explicit `[a.b]` headers stay in the table segment.
- Recursion descends into `Table` values and each `AoT` element, but inline-table keys are never reordered.
- When explicit table pieces are split across the source, the fold keeps them outside dotted key wrappers and attaches late children to the preceding array-of-tables element.
  For a document affected by those merge rules, `sort_toml` retains the previous render when it preserves the parsed data and is already a fixed point.
- `Scope` limits which segment kinds sort: `tables` passes key segments through untouched, `keys` passes table segments through; skipped segments bypass `_sort_segment` entirely (no merge, no comment hoisting), preserving tomlkit's own parse round-trip form. That form is the fidelity floor, not raw source bytes — tomlkit itself coalesces split AoT declarations (`[[a]] … [b] … [[a]]`) at parse time.
- `first` pins top-level entries (matched on the leading segment of the parsed key path) ahead of sorted siblings in listed order; recursion passes an empty `first` so it never applies inside nested tables.
- `overrides` resolve per container in `_sort_container`, which carries the container's logical key path (AoT elements take the AoT's path). The last override whose segments all `fnmatchcase` a same-length path wins as a whole; the root path `()` never matches and keeps the top-level `first`. A match swaps in its own `first`/`last` pins for that container only (`first` wins for a name in both). `sort = false` does not bypass `_sort_segment`: it puts the first-appearance index of the entry's leading segment ahead of `_path_sort_key`, so pieces of one child table stay adjacent in sorted order (tomlkit reparses separated or reordered pieces into a different shape) while merging and comment hoisting run unchanged. The root passes `Override((), first)`, which gives the pre-override sort key, so output without overrides is byte-identical. A dotted key-value is ordered by its holder's key segment before its wrapper `Table` is visited, so an override path naming only the dotted prefix does not reorder it.
- `blank_lines` (opt-in, off by default) runs `_normalize_blank_lines` between the sort and the map rebuild — it adds and deletes body entries, so it must precede `_restore_maps`. It rewrites `Whitespace` entries only: exactly one blank line before each table/AoT header (above that header's attached comment run), one at each enabled group boundary, and none inside comment runs, at EOF, or above the document's first rendered line. Every boundary has exactly one owner, or it doubles: a separator before a header belongs to the body holding it only when the preceding entry there is a key, otherwise to the preceding declaration's deepest body tail (`followed`), which is where tomlkit parses it. `separate_first` is the only boundary a body's first entry can own — the header this container renders directly above it — so a super table (no header of its own) and the document root (nothing above line 1) both pass `separate_first=False`. Blank lines inside multi-line strings are part of the value, never trivia, so a regex over the dumped output would corrupt them.
- `_normalize_array_spacing` rewrites every non-empty single-line array's whitespace run: one edge space each side, `", "` for each separator, and a trailing comma kept at the end. The run is rebuilt rather than edited because the commas live inside `Whitespace` items, not between them. Single-line is what makes this safe against comments: a `#` runs to end of line, so a comment inside an array always forces the closing bracket onto another line, and the `"\n" in as_string()` guard therefore excludes every array that could hold one.
- `_sort_configured_arrays` runs after split-table compatibility checks and matches array values by their logical key path.
  A matching `sort-arrays = true` rule enables ordering for an array of strings or numbers.
  When a value moves, its preceding standalone comments and inline comment move with it, while commas follow the new positions.
  The sorted array updates its backing value list and the grouped rendering items together.
- `line_width` (opt-in, unset by default) runs `_expand_wide_arrays` after spacing normalization, so the measured width is the width the normalized array actually renders at. It expands through `_expand_array`, which builds the whitespace run by hand rather than calling `array.multiline(True)`: tomlkit's multiline renderer hard-codes `\n`, so that call splices bare LF into a CRLF document, and the CLI's mixed-ending path hands such a document straight through. The line ending comes from the array's own trivia, never an enclosing wrapper — a dotted key-value's wrapper carries a bare newline while the value carries the CRLF. There is no collapse direction, because `tomlkit`'s `multiline(False)` renders the stored items verbatim rather than rejoining them, and hand-stripping the newlines would splice array comments into the value line. Expansion-only is also what makes the pass idempotent: an expanded array contains newlines and is skipped on the next run.
- Width is `indent + prefix + key + sep + array`, excluding a trailing comment (expanding moves a comment but cannot shorten it). A dotted key-value parses as a `Table` wrapper rendering no header, so `a.b = [...]` arrives as key `b` one level down; `prefix` carries the leading segments or the measurement runs short by exactly those columns. The indent sits on the innermost item even for a dotted key. Empty arrays are skipped — expanding one cannot shorten its line. `_expanded_length` predicts `_expand_array`'s text before mutating, and an array whose expansion would exceed `_MAX_EXPANSION_RATIO` (16) times its measured line stays single-line, which keeps output linear in the input; the test depends only on the array, so it is idempotent.
- After the whole tree is sorted, `_sort_document` runs a separate `_restore_maps` pass that rebuilds each container's key-to-index map; the reorder mutates `body` directly and bypasses tomlkit's own map bookkeeping, so lookups like `document["a"]` would otherwise resolve stale indexes.

## Conventions

- Ruff runs with `select = ["ALL"]` and a short ignore list in `pyproject.toml`; docstrings follow Google convention. Tests get relaxed per-file ignores.
- basedpyright runs in `all` mode — new code must be fully typed (uses PEP 695 `type` aliases, `StrEnum`, `match` statements).
- Design/plan docs live in `docs/specs/` and `docs/plans/`; behavior changes should stay consistent with the spec or update it.

## Offline scanner resource boundary

Run `python3 -B .trunk/configs/tests/test_trufflehog_to_sarif.py` for the 17 command-line reader regressions.
Source context is limited to 1 MiB plus a sentinel byte per read and at most eight cached files.
Oversized, unreadable, binary or decoded-only findings retain file-level diagnostics instead of disappearing.
Native Trunk paths and Unicode code-point columns are preserved.
The large-source and multi-file regressions measure traced Python allocations on ASCII fixtures; they do not establish a universal process RSS or I/O timeout bound.
Malformed scanner input fails the gate, and candidate credentials are never verified with a provider.
