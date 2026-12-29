Work Jira ticket NFX-218 in this repo. Its text is below; Jira is not reachable in this run. Take it all the way to ready for a PR, as your rules say: review it, record the review, and commit it on the current branch with messages that start with EVAL-1. Stop before you open the PR. Nobody can answer questions during this run.

# NFX-218: prove.py reuses a matching run-check stamp for a proof that is the check command

## Goal

Record the review without running the full suite a second time. "The suite stays green" proofs (`Proof: python3 -B scripts/run_checks.py`) are common. `prove.py run` re-runs them right after `run-check --stamp` already passed on the same tree, branch and command. That costs about 3.5 min per ticket on NousFX. `references/record.md` currently says "A proof that is the check command itself still runs".

## Scope

In:

* `claude/skills/review-loop/scripts/prove.py run`: when a command proof is exactly the `[check] command` and a valid check stamp (the gate's `valid_stamp`) matches the current tree, branch and command, count it as passed. Print `proof N: reused check stamp <tree>`. In every other case it runs as now.
* Update `references/record.md` and `docs/review-gate.md`.

Out:

* testfail.py (a separate ticket does the same reuse there).
* Proofs that only resemble the check command (other flags or arguments).

## Acceptance criteria

* [ ] With a valid check stamp for the tree, a proof equal to the check command is not run, and `prove.py run` reports it as reused and passed. Proof: `python3 -B claude/skills/review-loop/scripts/test_prove.py`
* [ ] With no stamp, a stale one (the tree changed) or a different command, the proof runs as before. Proof: `python3 -B claude/skills/review-loop/scripts/test_prove.py`

## Failure modes

* A stamp from another branch or an older tree is reused, so a failing suite gets an AC-Proof line. Match the tree, branch and command exactly, with the gate's signed-stamp check.
* The check command in `.nousfx/project.toml` changes between the stamp and the proof. The command is part of the match.
* Project copies (synced projects) load a gate without the stamp helper. Run the proof as before.
