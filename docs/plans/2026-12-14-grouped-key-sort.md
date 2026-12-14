# Add grouped key sorting

1. Reproduce the dependency-group sort and check the new CLI flag, configuration, and combined blank-line behavior in the sorter and CLI tests.
2. Split only direct-key segments at their blank lines and leave leading group comments before the sorted entries.
   Reuse the boundary when normalizing blank lines.
3. Describe the flag and the interaction in `README.md`, synchronize the design and repository guidance, and prepare the change log entry for the next release.
4. Run the sorter and CLI tests, full suite, and static gates.
   Publish a dedicated pull request and verify the checked head before merging.
