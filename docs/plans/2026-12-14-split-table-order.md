# Repair split-table sorting

1. Add the four split declarations to `tests/test_sorter.py` and reproduce the data and idempotence failures.
2. Correct the merge in `src/toml_tidy/sorter.py` within the existing table-sort path.
   Verify logical paths, element order, and the second formatting pass with `uv run --no-sync pytest tests/test_sorter.py`.
3. Compare successful outputs with the baseline on split-table inputs.
   Run the full test suite, Ruff lint and formatting, and basedpyright before pushing.
4. Verify CI and hosted review on the PR head before merging.
