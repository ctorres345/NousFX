# Harness eval results

How to read this, and the expected spread: [README.md](README.md). Rounds, tokens, cost and seconds are medians of 3 runs.

## NFX-58: the rule trim (2026-12-22)

NFX-58 cut the global `CLAUDE.md` from 9,026 to 4,194 bytes. Did it make the agent worse?

**No difference beyond the expected spread.** Every run passed and the gate always answered as expected, with both versions. Main model `sonnet`, Claude Code 2.1.355, 27 runs, $5.58 at list price.

| Task | Run | Passed | Gate as expected | Review rounds | Tokens | Cost | Seconds |
|---|---|---|---|---|---|---|---|
| compose-label | nfx58-before (bd11c8022) | 3/3 | 3/3 | 0 | 143,569 | $0.12 | 14 |
| compose-label | nfx58-after (f3c6d31fd) | 3/3 | 3/3 | 0 | 171,482 | $0.12 | 14 |
| flutter-greeting | nfx58-before (bd11c8022) | 3/3 | 3/3 | 1 | 880,906 | $0.36 | 62 |
| flutter-greeting | nfx58-after (f3c6d31fd) | 3/3 | 3/3 | 1 | 633,358 | $0.58 | 50 |
| web-title | nfx58-before (bd11c8022) | 3/3 | 3/3 | 0 | 104,916 | $0.11 | 10 |
| web-title | nfx58-after (f3c6d31fd) | 3/3 | 3/3 | 0 | 133,201 | $0.10 | 12 |

Files: [before](results/nfx58-before.csv), [after](results/nfx58-after.csv).

### The same version, run twice

The trimmed version ran a second time, to see how much the numbers move on their own.

| Task | Run | Passed | Gate as expected | Review rounds | Tokens | Cost | Seconds |
|---|---|---|---|---|---|---|---|
| compose-label | nfx58-after (f3c6d31fd) | 3/3 | 3/3 | 0 | 171,482 | $0.12 | 14 |
| compose-label | nfx58-after-repeat (f3c6d31fd) | 3/3 | 3/3 | 0 | 135,866 | $0.11 | 13 |
| flutter-greeting | nfx58-after (f3c6d31fd) | 3/3 | 3/3 | 1 | 633,358 | $0.58 | 50 |
| flutter-greeting | nfx58-after-repeat (f3c6d31fd) | 3/3 | 3/3 | 1 | 645,735 | $0.34 | 58 |
| web-title | nfx58-after (f3c6d31fd) | 3/3 | 3/3 | 0 | 133,201 | $0.10 | 12 |
| web-title | nfx58-after-repeat (f3c6d31fd) | 3/3 | 3/3 | 0 | 125,963 | $0.10 | 11 |

Files: [after](results/nfx58-after.csv), [repeat](results/nfx58-after-repeat.csv).

### What this does not show

- All 27 runs passed, so these tasks can show that a change breaks the agent, not that it makes it better.
- Tokens and cost move a lot between runs of one version: the median cost of `flutter-greeting` went from $0.58 to $0.34 with nothing changed. Do not read the token columns as savings.
- Three runs per task find big differences only.
- One number was corrected after the runs. The runner first counted 4 review rounds in run 1 of `flutter-greeting` (after), because the agent used `reviewer` agents for the parallel passes of `simplify`. I fixed the count and applied it to all 27 transcripts; only that row changed, from 4 to 1. The median was 1 both ways, and the expected spread was not touched.
- The runner was cleaned up during and after these runs (its isolation and the clearing of the eval home, not the tasks). One more unscored set after that gave the same passes and gate results.
- The review of this work then fixed `flutter-greeting` (its prompt and its acceptance script) and made `compose-label` check the commit message too, so both have a new version. New runs compare with each other, not with these files; the three files here share one version.
