# Reject non-regular input paths

[Issue #70](https://github.com/AndrewDongminYoo/toml-tidy/issues/70) defines the CLI behavior.
The [CLI design](../specs/2026-07-16-hierarchical-toml-sort-design.md) defines batch error handling and symlink support.

1. Use timed CLI subprocess tests in `tests/test_cli.py` to demonstrate that a named pipe can stall each mode.
   Cover a symlink to a pipe and verify that a batch proceeds after the rejected input.
2. Reject non-regular operands in `src/toml_tidy/cli.py`.
   On systems with non-blocking file opens, use one before checking the opened descriptor so a path changed to a pipe during opening is also refused promptly.
   Apply the same checks when the operand is read during configuration discovery.
3. Describe the regular-file input restriction in the README and CLI design.
   Run the CLI tests, full suite, Ruff, basedpyright, Trunk, and the PR CI matrix.
