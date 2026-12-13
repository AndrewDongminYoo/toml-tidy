# Accept TOML from standard input

[Issue #71](https://github.com/AndrewDongminYoo/toml-tidy/issues/71) defines the requested input mode.
Follow the existing [CLI modes and configuration design](../specs/2026-07-16-hierarchical-toml-sort-design.md).

1. Add CLI regressions for piped UTF-8 input, invalid input, config discovery, explicit config, mode conflicts, and check and diff output.
2. Add `--stdin` as an alternative to file operands.
   Resolve settings from the current directory and use the same sorting, line endings, and non-writing modes as file inputs.
   Reject file operands and in-place writes in this mode.
3. Document the pipe invocation, config precedence, and diff header label.
   Run the CLI and full tests, Ruff, basedpyright, Trunk, and the PR CI matrix.
