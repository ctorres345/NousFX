Work Jira ticket NFX-120 in this repo. Its text is below; Jira is not reachable in this run. Take it all the way to ready for a PR, as your rules say: review it, record the review, and commit it on the current branch with messages that start with EVAL-1. Stop before you open the PR. Nobody can answer questions during this run.

# NFX-120: Gate misreads `$ADB $DEV ...` scripts as gh pr create

## Goal

Device and emulator scripts that run a program through variables (`A=.../adb; D="-s SERIAL"; $A $D shell ...`) run without the review gate blocking them. Today every UI ticket that drives adb this way hits a false block ("the gate cannot read this PR create's body"), found in the ANI-102 supervised run.

## Scope

In: `claude/hooks/pr_create_parser.py`, the unknown-program branch (`words[0].dynamic`). An expansion in the args of an unknown program counts as a possible `pr create` only when the command text also has the words `pr` and `create` or `new`. Tests in `claude/hooks/test_review_gate.py`.
Out: other parser limits listed in the module docstring; the raw-text fallback; branch-shape rules (NFX-118, NFX-119).

## Acceptance criteria

* [ ] `A=adb; D="-s X"; $A $D shell input keyevent 4` and `"$ADB" $DEV exec-out screencap -p > a.png` pass with no review recorded
* [ ] Still blocked: `$GH pr create`, `SUB="pr create"; $GH $SUB`, `$GH $SUB --title 'new pr'`, `gh pr $SUB`, `gh $ARGS`
* [ ] Test or command that proves it: `python3 -B -m unittest test_review_gate` (in `claude/hooks/`)
