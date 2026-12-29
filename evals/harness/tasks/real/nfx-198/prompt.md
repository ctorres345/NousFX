Work Jira ticket NFX-198 in this repo. Its text is below; Jira is not reachable in this run. Take it all the way to ready for a PR, as your rules say: review it, record the review, and commit it on the current branch with messages that start with EVAL-1. Stop before you open the PR. Nobody can answer questions during this run.

# NFX-198: Review gate can attest a stale tree after a same-size edit right after a commit

## Goal

The tree the review gate stamps is always the tree on disk. NFX-190 fixed the same flaw in `testfail.py` but left the gate.

## Scope

In: `review-gate.py` `worktree_tree` hashes the working tree from a fresh temporary index seeded from HEAD (no stat data), as `testfail.py` does since NFX-190, instead of copying the real index. A test edits a tracked file to the same size right after a commit and checks the stamped tree changes.
Out: the shared stamp runner and `[check]` reader.

## Acceptance criteria

* [ ] A same-size edit right after a commit changes the tree `worktree_tree` returns. Proof: `python3 -B claude/hooks/test_review_gate.py`
* [ ] Tracked files that match `.gitignore` still count. Proof: same

## Failure modes

* The fresh index is slower on big repos: measure on NousFX; it runs once per stamp.
* A stale stamp already recorded: it simply stops matching after the fix; the loop re-marks.

## Interface notes

These come from the tests the work is scored with; where they say more than the text above, or differ from it, they win.

Hidden tests call `worktree_tree(path)` and `head_tree(repo)` of `review-gate.py` and require, besides the two criteria: files hidden by `--skip-worktree` or `--assume-unchanged` stay out (the tree equals HEAD's); a file force-added (`git add -f`) and staged counts before its commit; a new untracked ignored file stays out; the tree is the same from a subfolder of the repo; a branch with no commit yet hashes its files.
