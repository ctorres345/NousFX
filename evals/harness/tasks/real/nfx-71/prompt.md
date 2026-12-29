Work Jira ticket NFX-71 in this repo. Its text is below; Jira is not reachable in this run. Take it all the way to ready for a PR, as your rules say: review it, record the review, and commit it on the current branch with messages that start with EVAL-1. Stop before you open the PR. Nobody can answer questions during this run.

# NFX-71: Review gate: do not inherit the last marker on a branch with no commits

## Goal

A review marker recorded on one branch must not cover another branch. Today, after a fast-forward or squash merge, main's tree equals the last marked tree, so a fresh branch with zero commits passes the gate.

## Scope

In: record the branch in the marker at `--mark` (`allow_branch` already does this) and require it to match in `check_repo` (and `covers`) and in the pre-push `--branch` path. Reproduce the case in a test first. Update `docs/review-gate.md`.
Out: a merge-base lookup (the gate deliberately uses a local-only `default_ref`); moving marks out of the git dir; tier logic.
Impact is low (GitHub refuses a PR with no commits, and the first commit changes the tree), so keep the fix small.

## Acceptance criteria

* [ ] A test shows a marker recorded on another branch does not cover this one, including a new branch with no commits whose tree equals a marked tree
* [ ] Normal flow (commit, mark, create) still passes, and old markers without a branch keep working or fail with a clear message (decide and test)
* [ ] The gate's suites pass: `python3 -B claude/hooks/test_review_gate.py`, `test_review_gate_attest.py`, `test_review_gate_check.py`
