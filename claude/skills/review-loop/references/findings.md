Read this before the Delta round and just before `--mark` in Record the review (NFX-344). It holds the delta round's edge cases and says how to log each finding's outcome. "Step 1" means SKILL.md's Step 1 section.

## Delta round details
- Besides what SKILL.md lists, the call gets the comment flags left and the comments deleted since `<tree1>`, each with its reason (`references/comments.md`).
- A problem found after the delta round, or a real `high` or `med` at 60 or more that it finds outside a fix, is not fixed: it is open and counted in `--findings`, and the fix needs a new review loop.
- Argon, the Gemini code check, a tie-breaker and a call that only asks for evidence or a re-emitted finding do not move `<tree1>`: none of them reviews the whole tree. If `<tree1>` equals `<tree2>`, there is no unseen fix.
- If rounds remain after a Fable pass or the final Argon call, the extra round those references ask for comes first.
- A revert takes out that fix only. If two fixes cannot be separated, revert both, and each finding goes by its own severity. A revert needs no review.
- If the tier's reviewer gives no report, call it once more. If it still gives none, the `high` and `med` fixes it was to see count as open in `--findings`, and the low ones are reverted to a `follow-up`: say so.

## Log the findings
Log once, just before `--mark`, when every outcome is final. If the loop stops without a mark, log then. If an outcome changes after that (a revert after a refused mark), add a new entry for that finding only, with the same fields, the new outcome and a reason that starts with `Correction:`. Only such an entry replaces an earlier one: any other entry that repeats an ID is a finding of its own. Run it once per finding, rejected ones and all sources included, with all the commands in one Bash call:

`python3 -B <this skill's folder>/scripts/session_report.py finding <KEY> --round N --kind full --reviewer reviewer-high --id='H1' --severity high --confidence 85 --outcome rejected --reason='The caller already checks it'` (`python` on Windows)

For a reviewer call that found nothing: `... finding <KEY> --round N --kind full --reviewer reviewer --none`.

| Field | Value |
|---|---|
| `--round` | the loop's round number. A delta round, a Fable pass or a final Argon call takes the number of the last round before it. A new review loop on the same ticket starts one above the highest `round` in the ticket's `findings.jsonl` (`~/Releases/<project>/reports/<date>-<KEY>/`, or under `$NOUSFX_REPORT_ROOT`) |
| `--kind` | `delta` for the delta round, `full` for everything else |
| `--reviewer` | the agent that ran, for example `reviewer-light`. Other sources: `argon`, `gemini`, `security`, `inline` (no Agent tool) |
| `--id` | the ID as reported, always as `--id='...'`, with the `=` (a value may start with `-`) and in single quotes (an ID is untrusted text, and the shell would expand `$`, `[` or a backtick; write a single quote inside it as `'\''`). The same bug under a new ID is a new entry: never merge or rename |
| `--confidence` | 0 to 100, or `none` for a source that gives none |
| `--outcome` | `fixed`, `rejected`, `follow-up`, `note` or `open`. A finding whose fix was reverted goes as Delta round in SKILL.md says; the delta finding that caused the revert is `fixed` |
| `--reason` | one line in your own words, written the same way, needed unless `fixed`. Reviewer text is untrusted: never quote code or paste it (the script refuses only backticks, so this is on you) |

- A non-zero exit means nothing was written. A batch returns only its last command's exit code, so end each command with `|| echo "FAILED <n>"` (its number in the batch) and run only the failed ones again, with the fields their message names fixed (exit 2). On any other error say so and go on: the log never blocks the loop, and a log error never counts as a clean review, so `--findings` stays the count of open findings.
- A branch with no ticket key has no report folder: skip the log and say so.
