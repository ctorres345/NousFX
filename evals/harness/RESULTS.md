# Harness eval results

How to read this, and the expected spread: [README.md](README.md). Rounds, tokens, cost and seconds are medians of 3 runs.

## NFX-58: the rule trim (2026-12-22)

NFX-58 cut the global `CLAUDE.md` from 9,026 to 4,194 bytes. Did it make the agent worse?

**No difference beyond the expected spread.** Every run passed and the gate always answered as expected, with both versions. Main model `sonnet`, Claude Code 2.1.355, 27 runs, $5.44 at list price.

| Task | Run | Passed | Gate as expected | Review rounds | Tokens | Cost | Seconds |
|---|---|---|---|---|---|---|---|
| compose-label | nfx58-before-final (bd11c8022) | 3/3 | 3/3 | 0 | 143,160 | $0.12 | 13 |
| compose-label | nfx58-after-final (f3c6d31fd) | 3/3 | 3/3 | 0 | 136,972 | $0.11 | 13 |
| flutter-greeting | nfx58-before-final (bd11c8022) | 3/3 | 3/3 | 1 | 934,579 | $0.39 | 69 |
| flutter-greeting | nfx58-after-final (f3c6d31fd) | 3/3 | 3/3 | 1 | 795,174 | $0.36 | 61 |
| web-title | nfx58-before-final (bd11c8022) | 3/3 | 3/3 | 0 | 174,406 | $0.11 | 15 |
| web-title | nfx58-after-final (f3c6d31fd) | 3/3 | 3/3 | 0 | 133,034 | $0.10 | 11 |

Files: [before](results/nfx58-before.csv), [after](results/nfx58-after.csv).

### The same version, run twice

The trimmed version ran a second time, to see how much the numbers move on their own.

| Task | Run | Passed | Gate as expected | Review rounds | Tokens | Cost | Seconds |
|---|---|---|---|---|---|---|---|
| compose-label | nfx58-after-final (f3c6d31fd) | 3/3 | 3/3 | 0 | 136,972 | $0.11 | 13 |
| compose-label | nfx58-after-repeat-final (f3c6d31fd) | 3/3 | 3/3 | 0 | 136,966 | $0.11 | 13 |
| flutter-greeting | nfx58-after-final (f3c6d31fd) | 3/3 | 3/3 | 1 | 795,174 | $0.36 | 61 |
| flutter-greeting | nfx58-after-repeat-final (f3c6d31fd) | 3/3 | 3/3 | 1 | 653,047 | $0.35 | 64 |
| web-title | nfx58-after-final (f3c6d31fd) | 3/3 | 3/3 | 0 | 133,034 | $0.10 | 11 |
| web-title | nfx58-after-repeat-final (f3c6d31fd) | 3/3 | 3/3 | 0 | 99,810 | $0.10 | 10 |

Files: [after](results/nfx58-after.csv), [repeat](results/nfx58-after-repeat.csv).

### What this does not show

- All 27 runs passed, so these tasks can show that a change breaks the agent, not that it makes it better.
- Tokens and cost move a lot between runs of one version: in the first set below, the median cost of `flutter-greeting` went from $0.58 to $0.34 with nothing changed. Do not read the token columns as savings.
- Three runs per task find big differences only.

### This is the second set of runs

I ran all 27 once before ($5.58 at list price). The review of this work then changed two tasks (`flutter-greeting` and `compose-label`) and the runner, so I ran them again and put the new files in place of the old ones. The labels end in `-final` for that reason.

- The first set gave the same answer: 27 of 27 passed, the gate always as expected, no difference beyond the spread. The expected spread was set before the first set and has not changed.
- In the first set the runner counted 4 review rounds in one `flutter-greeting` run, because the agent used `reviewer` agents for the parallel passes of `simplify`. I fixed the count before this set.
- After this set the runner changed once more, in how it stops runs and where it scores the copy. The tasks and the scoring rules are the same, and one more unscored set gave the same passes and gate results.
