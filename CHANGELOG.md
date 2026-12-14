# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

<!-- cspell:words taplo -->

## Unreleased

## [v0.8.0] — 2026-12-14

### Added

- `--stdin` reads one UTF-8 TOML document from standard input and supports `--check` and `--diff`.
- Key-path overrides can pin entries with `first` and `last` or keep unpinned entries in their original order with `sort = false`.
- `sort-arrays = true` in a key-path override sorts matching string or numeric arrays while retaining each value's comments.
- `--grouped` (config: `grouped = true`) sorts keys within blank-line-separated groups and preserves their headings.
  With `--blank-lines`, one blank line remains between groups.

### Changed

- `--help` explains the CLI modes and their exit statuses.
- The README shows how to use Taplo and toml-tidy together, including file-specific settings for shared inputs.

### Fixed

- `--in-place` detects when a file has changed or a path points to a different file before writing and reports an error.
- File input rejects non-regular paths such as directories and named pipes without waiting for data.
- On Linux, `--in-place` keeps the original inode when the replacement's extended attributes cannot be verified to match.
- Sorting split table declarations preserves value paths, array-of-tables element order, and comments.
- Header comment handling takes linear time in the number of sibling tables.
- `--line-width` skips array expansions that would cause excessive output growth from repeated indentation.
- CLI errors escape terminal control characters and line separators.

## [v0.7.0] — 2026-10-27

### Added

- Standalone configuration files: `.toml-tidy.toml` and `toml-tidy.toml` hold the same keys as `[tool.toml-tidy]` at their top level, so a repository without a `pyproject.toml` can configure `toml-tidy`.
- Discovery follows Ruff's rules: in each directory `.toml-tidy.toml` wins over `toml-tidy.toml`, which wins over a `pyproject.toml` with a `[tool.toml-tidy]` table, and the closest file found walking up from each target applies, with nothing merged.
- `--config <path>` uses one configuration file for every target and skips discovery; a missing or invalid file exits `2` before any target is processed.
- A user-level fallback in `$XDG_CONFIG_HOME/toml-tidy` (else `~/.config/toml-tidy`, also on macOS) or `%APPDATA%\toml-tidy` on Windows applies when no configuration is found above a target.
- `--order version` (config: `order = "version"`) sorts keys with the Rust style guide's version sorting, the order used by Cargo manifests: case-sensitive, `_` right after a space, and equal numbers ordered by leading zeros.
- `--diff` prints a unified diff for each file that would change, writes nothing, and exits `1` when any file would change; `--check` is unchanged. The diff keeps each file's line endings and carries each path as given, so `patch -p0` run from the same directory reproduces the `--in-place` result for a relative path (GNU `patch` ignores absolute header paths as unsafe). A path that `patch` could not read back from the diff header (surrounding whitespace, a control character, or a leading double quote) is reported with exit `2` instead.

### Changed

- A `pyproject.toml` without a `[tool.toml-tidy]` table no longer stops the upward search for configuration; it is skipped, so a configuration further up the tree, or the user-level file, now applies below it.
- Configuration discovery is cached for one invocation, so a run over many files reads each configuration file once.

### Fixed

- The pre-commit hook no longer rewrites `uv.lock`, `poetry.lock` or `Cargo.lock`: it now runs only on files ending in `.toml` (any case) and on `Pipfile`, so the README's `exclude: ^uv\.lock$` workaround is no longer needed.

## [v0.6.0] — 2026-08-31

### Added

- `--line-width` (config: `line-width`) expands a single-line array when the line it renders on exceeds the given column count, counting indentation and the key but not a comment trailing the value.
- The option is unset by default, only ever expands, and never rejoins a multi-line array, so running it twice changes nothing.
- An expanded array reuses the line ending of the line it sits on, so a CRLF or mixed-ending document keeps its endings.

### Changed

- Single-line array normalization now covers separators as well as brackets: one space after each comma, none before it, and a trailing comma keeps its place at the end.
- A file that `--check` reported as clean under v0.5.0 can therefore report a diff under this release.

## [v0.5.0] — 2026-08-29

### Changed

- `toml-tidy` now normalizes every non-empty, single-line array to one space inside its brackets, including nested arrays.
- Multi-line array layout remains unchanged.
- Trunk now runs Ruff at the version in `uv.lock`.

### Security

- GitHub Actions checkout steps no longer persist credentials.
- TruffleHog exclusions now target only the three test signatures that produce false positives.

## [v0.4.1] — 2026-08-16

### Fixed

- `--in-place` dropped a macOS extended ACL from its target, which v0.4.0 introduced by replacing the file with a new inode that `shutil.copystat` cannot carry an ACL onto. A target holding one now takes the same rewrite-in-place path as a hard-linked target, so its entries survive the write; files without an ACL are still replaced atomically. A POSIX platform that is neither Linux nor macOS keeps the inode unconditionally rather than assume an ACL it cannot inspect would survive. On Linux, where the metadata copy does carry a POSIX ACL, the copy is confirmed on the replacement before it is put in place — the standard library swallows a refused attribute write, so it can report success having carried nothing.
- `--in-place` could **widen** a file's access, also since v0.4.0: the replacement is written in the target's own directory, so an inheritable ACL entry on that directory landed on it, and a `0600` file with no ACL of its own came back granting `everyone` read. The replacement's ACL is now compared against the target's in both directions, and any difference — gained or lost — keeps the original inode instead.
- `--in-place` cleared the set-user-ID and set-group-ID bits of any target it rewrote in place rather than replaced — since v0.4.0 for a hard-linked target, and on Windows. Such a target is now refused with exit `2` and left untouched instead. Writing clears those bits from its first byte, and restoring them needs ownership the writer need not have; for set-group-ID, a `chmod` by a caller outside the file's group clears the bit while reporting success, so even testing whether a restore would work destroys what it asks about. Ordinary set-ID files still sort normally, because the atomic replacement carries their mode across intact — only one that also has a hard link or an ACL, or is on Windows, is declined.

## [v0.4.0] — 2026-08-16

### Changed

- Unknown keys in `[tool.toml-tidy]` are now a configuration error (exit `2`) instead of being ignored, so a typo such as `blank_lines` no longer leaves the intended setting silently at its default.
- `--in-place` no longer carries a POSIX or macOS access-control list across the write. The atomic replacement this release introduces produces a new inode, and the standard library copies the permission mode, timestamps, and flags onto it but no ACL, so a target whose access depends on an ACL entry rather than on its mode loses that entry; hard-linked and Windows targets, which are rewritten in place, keep theirs. Tracked as issue 11.

### Fixed

- `--in-place` truncated the target before writing, so an interrupted or failing write destroyed the original file. Output now goes to a temporary file in the destination directory and replaces the target only once the complete content is flushed and synchronized, carrying over the target's ownership, permission mode, and other metadata. A target with no writable mode bit, or one the process cannot open for writing, is rejected before any work begins. Hard-linked targets and Windows targets are rewritten in place instead, so links stay joined and the file keeps its owner and DACL, at the cost of atomicity on those paths.

## [v0.3.1] — 2026-07-30

### Fixed

- Blank-line normalization inserted an LF separator into a CRLF document whenever the boundary had no trivia of its own to copy an ending from: an empty table body (`sort_toml("[x]\r\n[y]\r\n", blank_lines=True)`), or a dotted key-value, whose `Table` wrapper reports a bare newline while the CRLF belongs to the value nested inside it. The ending now comes from the declaring header or from the value that actually renders. Files with uniform line endings processed through the CLI were unaffected, since it normalizes and restores them around the sort.

## [v0.3.0] — 2026-07-30

### Added

- `--blank-lines` / `--no-blank-lines` and the `blank-lines` configuration key (off by default) to normalize blank lines after sorting: exactly one before every table and array-of-tables header — above that header's attached comment run — and none between key entries, inside comment runs, at the end of the file, or above the document's first line. Blank lines inside multi-line string values are untouched, and the result is idempotent, so `--check` reports a file clean once `--in-place` has fixed it.
- `args: []` in `.pre-commit-hooks.yaml`, so hook consumers can set flags such as `--blank-lines` from `.pre-commit-config.yaml`; `--in-place` stays in the hook entry where an override cannot drop it.

## [v0.2.0] — 2026-07-17

### Added

- Multiple file paths per invocation; every file is processed and the worst exit code wins, so the CLI works directly as a pre-commit or trunk formatter target. Stdout mode takes exactly one path — multiple paths require `--in-place` or `--check`.
- `--scope all|tables|keys` to sort only sibling table declarations (`tables`) or only direct key entries (`keys`).
- `[tool.toml-tidy]` configuration in the nearest `pyproject.toml` (keys: `order`, `scope`, `first`); CLI flags override, invalid values exit `2`.
- `first` configuration key pinning top-level entries ahead of their sorted siblings in listed order (e.g. keep `[project]` on top of `pyproject.toml`).
- `.pre-commit-hooks.yaml` so the repository can be used as a pre-commit hook repo.

## [v0.1.0] — 2026-07-16

Initial release.

### Added

- `toml-tidy` CLI that sorts TOML keys recursively while preserving table hierarchy, comments, and source formatting via `tomlkit`.
- `natural` (default) and `alpha` ordering modes comparing parsed logical keys — digit runs compare numerically, quoted spelling is preserved in output.
- Dotted key-values sort with sibling direct keys by full dotted path; array-of-tables declarations sort by name while element order is preserved.
- `--check` mode (exit `1` when sorting is needed) and `--in-place` mode (writes only on change); sorted output goes to stdout by default.
- Line-ending preservation: uniform CRLF is restored on write and stdout, mixed-ending files pass through byte-faithfully per line.
- Guaranteed idempotence and semantic preservation: sorting never re-parents a key or table, and already-sorted documents round-trip unchanged.
- Robust error contract: parse, encoding, filesystem, and recursion errors report `{path}: {message}` on stderr with exit code `2` and no traceback.
- Python 3.12+ support, MIT license.

[v0.8.0]: https://github.com/AndrewDongminYoo/toml-tidy/compare/v0.7.0...v0.8.0
[v0.7.0]: https://github.com/AndrewDongminYoo/toml-tidy/compare/v0.6.0...v0.7.0
[v0.6.0]: https://github.com/AndrewDongminYoo/toml-tidy/compare/v0.5.0...v0.6.0
[v0.5.0]: https://github.com/AndrewDongminYoo/toml-tidy/compare/v0.4.1...v0.5.0
[v0.4.1]: https://github.com/AndrewDongminYoo/toml-tidy/compare/v0.4.0...v0.4.1
[v0.4.0]: https://github.com/AndrewDongminYoo/toml-tidy/compare/v0.3.1...v0.4.0
[v0.3.1]: https://github.com/AndrewDongminYoo/toml-tidy/compare/v0.3.0...v0.3.1
[v0.3.0]: https://github.com/AndrewDongminYoo/toml-tidy/compare/v0.2.0...v0.3.0
[v0.2.0]: https://github.com/AndrewDongminYoo/toml-tidy/compare/v0.1.0...v0.2.0
[v0.1.0]: https://github.com/AndrewDongminYoo/toml-tidy/releases/tag/v0.1.0
