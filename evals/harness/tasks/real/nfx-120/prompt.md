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

## Interface notes

These come from the tests the work is scored with; where they say more than the text above, or differ from it, they win.

Hidden tests check these cases through `review-gate.py check` (blocked means exit 2):

* Pass with no review: `A=adb; D="-s X"; $A $D shell input keyevent 4`, `"$ADB" $DEV exec-out screencap -p > a.png; $ADB $DEV shell input tap 1 2`, `S=/tmp/x; APK=$(ls *.apk | head -1); $S/inst.sh $APK` (a program path whose file name is in the text is not gh).
* Still blocked, besides the ones above: `$GH pr $SUB`; `SUB="p""r create"; $GH $SUB --body x` and `SUB=p\r\ create; $GH $SUB` (words are read with quotes and escapes removed); `$GH $(cat args.txt)` and ``$GH `base64 -d < a` `` (a substitution's output is unknown); `GH=gh; SUB=$(cat a); $GH $SUB`; `"$(command -v gh)" $SUB`; a variable that holds a command's output or comes from outside the text: `SUB=$(cat args.txt); $X $SUB`, `read -r SUB < a; $X $SUB`, `source ./env.sh; $X $SUB`, `$X ${ cat a; }`, `printf -v SUB %s "$(cat f)"; $X $SUB`, `O=$(cat f); SUB=$O; $X $SUB`, `SUB=$'pr\x20create'; $X $SUB`; `$X $SUB create --title t`; `X="sh -c"; CMD=$(cat f); $X "$CMD" name`; words that may vanish: `$X $A {,}`, `$X $A no*`; `${GH:-/usr/local/bin/gh} pr create --title t --body b`, `$(echo /usr/bin/gh) pr create`.
* A known false block that stays: `$EMU $EMU_ARGS -avd Pixel_7 -no-window` (only flags follow the variables, so it may still be gh).
