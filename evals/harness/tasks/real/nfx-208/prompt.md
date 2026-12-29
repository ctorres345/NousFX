Work Jira ticket NFX-208 in this repo. Its text is below; Jira is not reachable in this run. Take it all the way to ready for a PR, as your rules say: review it, record the review, and commit it on the current branch with messages that start with EVAL-1. Stop before you open the PR. Nobody can answer questions during this run.

# NFX-208: prove.py lint: ticket-check refuses Proof: lines that prove.py cannot run

## Goal

A ticket's `Proof:` lines are in the form `prove.py` accepts before coding starts, so nobody rewrites them by hand at Record time and the proof that runs is the one the ticket author wrote.

Seen: a ticket had "Proof: the gate's test suite (...)" and "Proof: same", normalized by hand. Others use "Proof: same" and "Proof: manual, ..." (comma, not `manual:`), which `read_list` in `claude/skills/review-loop/scripts/prove.py` refuses.

## Scope

In: a `prove.py lint <file>` subcommand that reuses `read_list`'s parsing and prints each bad line with its line number; the `ticket-check` skill (`claude/skills/ticket-check/SKILL.md`) runs it on the ticket text and reports refused lines as gaps.
Out: rewriting existing tickets (triage does that); judging whether a proof can fail (the reviewer does that).

## Acceptance criteria

* [ ] `prove.py lint` exits non-zero and names the line for "Proof: same", "Proof: manual, x" and a prose proof; exits 0 for a backticked command and for `manual: <step>` with an optional `Backup:`. Proof: `python3 -B claude/skills/review-loop/scripts/test_prove.py`
* [ ] ticket-check's SKILL.md tells the agent to run `prove.py lint` and list refused lines as gaps. Proof: `grep -n "prove.py lint" claude/skills/ticket-check/SKILL.md`

## Failure modes

* `read_list` refuses a list with no command proof; a ticket whose proofs are all `manual:` is valid, so lint must not reuse that rule.
* A lint stricter than `prove.py run` would block valid tickets; both must share one parser.
* Adding a line to ticket-check's SKILL.md can hit a byte cap; check the cap before editing.

## Interface notes

These come from the tests the work is scored with; where they say more than the text above, or differ from it, they win.

Hidden tests check `prove.py lint FILE`: exit 2 when any line is refused, exit 0 otherwise; every refused line is printed on stdout as `line N: ...` (all of them, not only the first); a quoted `"Proof: same"` in prose is refused like `run` refuses it; lint and `run` agree on every line; lint never runs a proof or writes a stamp; it works outside a git repo; a missing file exits 2; non-ASCII ticket text still prints its lines on a pipe whose encoding is not UTF-8. In ticket-check's SKILL.md, the text under `## Step 2` names `prove.py lint` and the words `refused line`.
