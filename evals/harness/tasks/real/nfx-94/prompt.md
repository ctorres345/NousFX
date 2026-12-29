Work Jira ticket NFX-94 in this repo. Its text is below; Jira is not reachable in this run. Take it all the way to ready for a PR, as your rules say: review it, record the review, and commit it on the current branch with messages that start with EVAL-1. Stop before you open the PR. Nobody can answer questions during this run.

# NFX-94: CI tier check fails closed when tier.py cannot read the diff

## Goal

In CI, a `tier.py` result that could not read the diff fails the tier check instead of skipping it. Today `verify-tier` warns and passes (NFX-70), so a huge or slow diff that makes git time out (GIT_TIMEOUT 60s) can claim `Review-Tier: 0` and pass. That is the Tier 3 case.

## Scope

In:

* `verify-tier` fails (exit 2) when every reason is a `Tier 2: could not ...` fallback (no measured tier), with a message that says tier.py could not measure the diff and to re-run the job or fix the cause.
* Keep today's behavior when only `[review] risk_paths` failed: compare against the measured tier.
* Tests for the fail, and for the risk_paths case still passing a real Tier 0.
* Update `docs/review-gate.md` (CI tier check section; it now says the fallback warns and skips).

Out: owner-only overrides (separate ticket); changes to `tier.py` or the local `--mark` gate.

## Acceptance criteria

* [ ] A tier.json whose only reason is `Tier 2: could not read the diff (...)` fails `verify-tier` with a message naming the cause
* [ ] A body with no Review-Tier line still passes (known hole unchanged)
* [ ] The risk_paths-only error still compares against the measured tier
* [ ] `python3 -B claude/hooks/test_review_gate_ci_tier.py` passes
