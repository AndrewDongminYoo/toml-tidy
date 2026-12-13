# Guard in-place writes against concurrent edits

[Issue #69](https://github.com/AndrewDongminYoo/toml-tidy/issues/69) defines the required behavior.
The existing [CLI design](../specs/2026-07-16-hierarchical-toml-sort-design.md) describes file identity checks and both write paths.

1. Add regression tests in `tests/test_cli.py` for a same-file edit during sorting and just before replacement or truncation.
   Require exit status 2, a path-specific diagnostic, and preservation of the newer contents.
   Verify that rerunning `--in-place` on sorted input does not write to it.
2. Extend the existing file identity checks in `src/toml_tidy/cli.py` to detect a changed size or modification timestamp, plus changed metadata time on POSIX.
   Keep the final checks next to replacement and truncation.
3. Document the refusal and the remaining check-to-write race in the usage and design documentation.
   Run the CLI regressions, the full test suite, Ruff, basedpyright, and the repository's Trunk checks.
   Verify the Linux metadata cases in the PR test matrix.
