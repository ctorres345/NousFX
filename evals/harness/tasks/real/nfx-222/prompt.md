Work Jira ticket NFX-222 in this repo. Its text is below; Jira is not reachable in this run. Take it all the way to ready for a PR, as your rules say: review it, record the review, and commit it on the current branch with messages that start with EVAL-1. Stop before you open the PR. Nobody can answer questions during this run.

# NFX-222: testfail.py names the added helper when the restored run dies on its import

## Goal

When tests import a Python file the diff adds, `testfail.py run` restores the tree to the base, where that file does not exist. The tests then die on import, and the verdict is `build`, which proves nothing. Afterward, testfail tells the two cases apart and says what to do:

* **Added test helper** (no non-test file mentions it): `build` stays, and the output names the file and the fix (list it in `[check] tests` of `.nousfx/project.toml`).
* **Added production module** (a non-test file mentions it): the verdict is `yes`, naming the module. The test cannot run without the change.

Every `build` output also names the failing suites, so the cause stays visible after the clone is removed.

## Scope

In: `claude/skills/review-loop/scripts/testfail.py`, `test_testfail.py`, and `references/testfail.md` (the `yes` and `build` rows).

* Read the restored run's log for Python `ModuleNotFoundError: No module named 'X'` and `ImportError: cannot import name ... from 'X'`. Match X to a `.py` file the diff adds, by module name (`a.b` matches `.../a/b.py` or `.../a/b/__init__.py`). Ignore a module the passing run's log also names. With no match, change nothing (never guess).
* An added file counts as a helper when no tracked or untracked non-test file other than itself mentions its module name as a word. Otherwise it is production.
* `yes` lists `failing: import <path>` for each matched production module, in addition to named tests.
* `build` keeps its verdict line. It lists the matched helpers with the `[check] tests` hint, and each failing suite or test module the log names (`FAIL <path> (Ns)` from run_checks-style runners, unittest's `_FailedTest`, pytest `ERROR collecting`). This is best-effort: if none is found, it prints nothing extra.
* The stamp stores these extra lines, so `attest` prints the same output.

Out: treating a helper as a test file automatically; other languages; `cannot import name` from a file that exists at base but changed; the verdict line format (the parity test and PR bodies parse it).

## Acceptance criteria

* [ ] A restored run that dies importing an added helper that only tests mention gives `build`, naming the file and the `[check] tests` fix. Proof: `python3 -B claude/skills/review-loop/scripts/test_testfail.py`
* [ ] A restored run that dies importing an added module a non-test file mentions gives `yes` with `failing: import <path>`. Proof: same
* [ ] Any other `build` prints today's lines, plus the failing suites when the log names them. An import error with no added-file match changes nothing. Proof: same
* [ ] `attest` prints the same extra lines as `run`. Proof: same

## Failure modes

* The import error names a module, not a path: match by module name, and with no match print today's output.
* An import error the passing run also printed is noise: ignore it.
* A helper that a doc or other non-test file mentions counts as production (`yes`). The rule is stated in references/testfail.md.

## Interface notes

These come from the tests the work is scored with; where they say more than the text above, or differ from it, they win.

Hidden tests check the output of `testfail.py run` and `attest` (identical for both):

* A matched helper: verdict `build`, with `added helper <path>` and the `[check] tests` hint.
* A matched production module: verdict `yes`, with a line `  failing: import <path>`, and no `[check] tests` hint.
* Each failing suite on its own line `  suite: <name>`: `test_newmod.py` from a `FAIL test_newmod.py (Ns)` runner line, `test_other` from unittest's `_FailedTest`.
* Packages: `from pkg import core` (with `pkg/core.py` added) matches `pkg/core.py`; a submodule only its own package's `__init__.py` imports is production (`failing: import pkg/internal.py`), not a helper; a helper package stays a helper when a doc uses its submodule's name as a plain word (`added helper testkit/config.py`).
* A pytest-style prefixed `E   ModuleNotFoundError: ...` line is matched too.
