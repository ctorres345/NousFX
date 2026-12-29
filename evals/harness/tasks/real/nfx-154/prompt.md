Work Jira ticket NFX-154 in this repo. Its text is below; Jira is not reachable in this run. Take it all the way to ready for a PR, as your rules say: review it, record the review, and commit it on the current branch with messages that start with EVAL-1. Stop before you open the PR. Nobody can answer questions during this run.

# NFX-154: review-loop: settle the Via check at tier time, and stop tier.py flagging ViewModels as UI

## Goal

The Via decision (run or skip) happens before the review, not as a surprise block at `gh pr create`.

## Scope

In: `tier.py` `is_ui`: a Kotlin file under `ui/` counts as UI only if its added lines contain `@Composable` or its name has a UI ending; `*ViewModel.kt` alone is not UI. `review-loop` Step 1: when `ui` is true, settle Via once (run `/via check`, or ask the user to skip) before round 1.
Out: the Via check itself; the gate's Via rule.

## Acceptance criteria

* [ ] A diff touching only `ui/ask/AskViewModel.kt` gives `"ui": false`. Proof: `python3 -B -m unittest -k viewmodel claude/skills/review-loop/scripts/test_tier.py`
* [ ] A `ui/` file with an added `@Composable` stays `"ui": true`. Proof: `python3 -B -m unittest -k composable claude/skills/review-loop/scripts/test_tier.py`
* [ ] review-loop Step 1 tells the agent to settle Via when `ui` is true. Proof: `grep -n "/via check" claude/skills/review-loop/SKILL.md`

## Evidence

ANI-181 changed only `ui/ask/AskViewModel.kt` (no composables). tier.py said `"ui": true`; the gate blocked `gh pr create` and needed a user skip plus a `via-skip` label.
