# Add opt-in ordering for array values

1. Add regressions for a configured path, arrays that retain their order, numeric values, and comments that move with their values.
   Reproduce the missing behavior with the sorter and CLI tests.
2. Extend the existing override parser and key-path matcher to opt in arrays.
   Select configured arrays after arranging tables and preserve their per-value comment trivia during sorting.
3. Exercise both supported CI parser versions, the locked versions, LF and CRLF, all ordering modes, and a second pass over the formatted output.
4. Align user and contributor documentation, then run the full suite and static checks before publishing and merging the PR.
