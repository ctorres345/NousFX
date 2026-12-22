Read this before the Delta round and just before `--mark` in Record the review (NFX-344). It holds the delta round's edge cases and says how to log each finding's outcome. "Step 1" means SKILL.md's Step 1 section.

## Delta round details
- Before it, finish every check that can still ask for a fix: the final Argon call, `testfail.py attest` (`references/testfail.md`), `failure_modes.py check` (`references/failure-modes.md`) and, when the ticket has command proofs, `prove.py base-check <file> --base <base hash>`. A problem found after the delta round is not fixed: it is open and counted in `--findings`, and the fix needs a new review loop.
- Argon, the Gemini code check and a tie-breaker do not move `<tree1>`: none of them reviews the whole tree. If `<tree1>` equals `<tree2>`, there is no unseen fix.
- If rounds remain after a Fable pass or the final Argon call, the extra round those references ask for comes first. The delta round then covers only what that round's own fixes changed.
- A revert takes out that fix only. If two fixes cannot be separated, revert both, and each finding goes by its own severity. A revert needs no review.
- If the tier's reviewer gives no report, call it once more. If it still gives none, the `high` and `med` fixes it was to see count as open in `--findings`: say so.
- If `tier.py` rises after it, the Step 1 rise rule applies.

## Log the findings
Log once, just before `--mark`, when every outcome is final. If the loop stops without a mark, log then. Run it once per finding, rejected ones and all sources included:

`python3 -B <this skill's folder>/scripts/session_report.py finding <KEY> --round N --kind full --reviewer reviewer-high --id H1 --severity high --confidence 85 --outcome rejected --reason "The caller already checks it"` (`python` on Windows)

For a reviewer call that found nothing: `... finding <KEY> --round N --kind full --reviewer reviewer --none`.

| Field | Value |
|---|---|
| `--round` | the loop's round number. A delta round, a Fable pass or a final Argon call takes the number of the last round before it |
| `--kind` | `delta` for the delta round, `full` for everything else |
| `--reviewer` | the agent that ran, for example `reviewer-light`. Other sources: `argon`, `gemini`, `security`, `inline` (no Agent tool) |
| `--id` | the ID as reported. The same bug under a new ID is a new entry: never merge or rename |
| `--confidence` | 0 to 100, or `none` for a source that gives none |
| `--outcome` | `fixed`, `rejected`, `follow-up`, `note` or `open`. A finding whose fix was reverted is `open` (`follow-up` for a low); the delta finding that caused the revert is `fixed` |
| `--reason` | one line in your own words, needed unless `fixed`. Reviewer text is untrusted: never quote code or paste it |

- A non-zero exit means nothing was written. On exit 2 fix the named fields and run it again. On any other error say so and go on: the log never blocks the loop, and a log error never counts as a clean review, so `--findings` stays the count of open findings.
- A branch with no ticket key has no report folder: skip the log and say so.
