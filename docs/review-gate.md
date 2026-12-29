# Review gate for every tool

My review gate asks one question: was this code reviewed before a PR opens? Each tool asks it in its own way.

```
Claude Code hook ──┐
pre-push hook   ───┼──► review-gate.py (evaluate) ──► exit 0 allow / exit 2 block
CI on the PR    ───┘
```

## The plain entry

```
python3 -B claude/hooks/review-gate.py check --cwd DIR --command "gh pr create"
```

- Exit 0 allows. Exit 2 blocks, with the reason on stderr.
- It judges the repo in `DIR`: branch named `<prefix>/<KEY>`, and a review mark for this exact code.
- The prefix is `[branch] prefix` in `~/.config/nousfx/local.toml`, the file sync reads (home from the passwd record, `USERPROFILE` on Windows; sync's `--state-home` does not move it). With a prefix, only `<prefix>/<KEY>` passes. With none (no file, unreadable, invalid, or Python < 3.11 without `tomllib`: cloud, CI, a fresh install), any `[a-z0-9-]+/<KEY>` passes. A broken config never blocks (NFX-119). The exact-prefix check is advisory: `local.toml` is a plain file that sync does not deny to Claude's file tools, and CI checks only the shape.
- Bad input blocks. A missing option, a missing folder or a folder that is not a git repo all exit 2.
- `--allow-non-repo` is for agy. A folder that is not a repo is then judged by the command alone, so `cd <repo> && gh pr create` is still checked in that repo. It only covers git's own "not a git repository" answer: a missing git, a missing folder and a pushed commit (`--tree`) still block.
- `--tool` names the parser: `Bash` (default), `PowerShell`, or an MCP tool name holding `create_pull_request`, as the Claude hook passes them.
- The Claude hook parses its JSON payload and then calls the same `evaluate()` function. Behavior of the hook does not change.
- `--budget SECONDS` bounds every git call the run makes (an adapter passes the time it has left).

### Fail-closed hook (NFX-102)

A PreToolUse hook that times out or exits 0 lets the call through, so the gate never passes by being slow or confused.

- **Budget.** Sync writes one budget into every gate hook: `--budget 55` in the command, `timeout` 60 (the home hook, project-setup's `assets/settings.json` and agy's `hooks.json`). Every git call gets `min(30 s, time left)`. Out of time blocks with "gate timed out; retry or review at Tier 3". A hook config with no `--budget` uses 25 s, under the old 30 s timeout. A huge repo that needs longer blocks, it never passes.
- **One tree per run.** `evaluate()` hashes each folder's working tree and HEAD once, however many checks need them.
- **Payload.** A payload it cannot read (bad JSON, not an object, a non-string `command` or `cwd`) blocks, unless `tool_name` names a tool that cannot open a PR (anything but `Bash`, `PowerShell` and a create-PR MCP tool).
- **API creates.** `gh api`, `curl` and `wget` to a PR collection (`repos/<owner>/<repo>/pulls` or `repositories/<id>/pulls`, after dot segments; a curl glob counts) block when they may create. Fail closed: any method but GET or HEAD (`-X`, `--method`, `--request`, set at run time too), or any data (`-f`, `-F`, `--field`, `--raw-field`, `--input`; curl `-d`, `--data*`, `--json`, `--form`, `-T`; wget `--post-*`, `--body-*`). Only `gh api` with an explicit `--method GET` may send fields (a query); gh's value flags are skipped exactly, so a `-XGET` inside another flag's value does not count. curl reads with data (`-G -d`) block: use `gh api --method GET`. Any of them holding `createPullRequest` (a GraphQL create) blocks too, as does an API create in code the parser cannot read (`eval`, a pipe into a shell, `$CURL ...`). Abbreviated long flags (`--meth=POST`, `--js`) count. The gate cannot read such a body, so these block even after a review, and in any folder (the call names its repo). A GET passes, including `gh api --method GET` with `-f` fields; a gh GET written with `-f` fields and no method is read as a create, and the message names `--method GET`.
- Known limits (as in the parser header): `gh alias`, `python -c` and SDK calls, other HTTP clients (`Invoke-RestMethod`, httpie, and `curl` where PowerShell 5.1 aliases it to `Invoke-WebRequest`), an API URL or GraphQL query built at run time or read from a file (`-F query=@q.graphql`, `--input`), shell functions and `ssh`.
- Marks stay per worktree, in the git dir, keyed by tree hash and branch name. They do not move.
- The working tree's hash comes from a temporary index holding the real index's entries without stat data, so every file is hashed again (NFX-198: a same-size edit right after a commit no longer keeps the old blob). Tracked means what the real index says, as before, and edits hidden by skip-worktree or assume-unchanged stay out. Each hash reads every file and runs its clean filters (LFS, git-crypt): about 70 ms on this repo, twice the old copy; a repo with many large LFS files may need a larger `--budget`.
- A mark also names the branch it was recorded on, and covers only that branch. After a fast-forward or squash merge, main's tree equals the last marked tree, so without this a new branch with no commits would pass. A branch renamed after the mark needs the review loop again: the gate cannot tell a rename from a new branch cut from merged main, so it offers no re-mark shortcut. `--mark` refuses on a detached HEAD, and a create from a detached HEAD blocks. `attest` applies the same branch rule. The rule is local and by name only: a branch recreated under the marked name still matches, and the CI attestation (`Review-Gate: <tree>`) stays tree-only. An old mark with no branch blocks with a message to re-run the review loop.

### Marker hash (NFX-155)

```
python3 ~/.claude/hooks/review-gate.py marker
```

- Prints the sha256 of the marker (`git rev-parse --git-path claude-review-ok`, so per worktree) or `absent`. Exit 2 outside a git repo or when the marker cannot be read.
- Read-only: it never writes, touches or removes the marker, so it cannot invalidate a recorded review.
- The implementer agent's caller compares it before and after a run. Sync allows this exact command (`docs/sync.md`).

## The check command

A mark now means the tests passed, not only that a reviewer was satisfied. `--mark --findings N` runs the project's check command itself.

```
--mark --findings N ──► read [check] command ──► run it ──► tree unchanged? ──► write the mark (+ command, exit 0)
                         from the default branch   │ fail, timeout, missing, edits files
                                                   └──► refuse, and remove any older mark
```

- Config: `.nousfx/project.toml` in the repo.
  ```toml
  [check]
  command = "python3 -B scripts/run_checks.py"
  timeout = 1800   # seconds, optional
  ```
- The gate never adds `--fail-fast` to `scripts/run_checks.py`, so a stamp or mark always means a full pass.
- The gate takes a machine-wide suite slot before it starts the command, so `timeout` counts the run, not the wait ("Suite slots" below).
- The command runs through the shell at the repo top level, with `GIT_DIR`, `GIT_WORK_TREE`, `GIT_INDEX_FILE` and `GIT_COMMON_DIR` removed and `PYTHONDONTWRITEBYTECODE=1`. Its output goes to `claude-review-check.log` in the git dir. A refusal prints the last 40 lines and the path.
- Where it is read from: `origin/HEAD`, else `origin/main`, else `origin/master` (one rule, `git_refs.py`, shared with `tier.py`; locally `origin/HEAD` is trusted as `git remote set-head origin -a` set it, and CI is the control, so the rule is not limited to main/master and `develop`/`trunk` repos work). A branch cannot edit its own check to `true`. When that branch has the file, it wins, even if the file has no usable `[check]` (then the mark is refused). Only when the default branch has no `.nousfx/project.toml` at all (the PR that adds it), or no default branch can be found, does the mark use the working-tree file, and it says so. That local fallback is a convenience; CI never uses it. The anchor is the local remote-tracking state (`origin/HEAD` counts only when it points at another `refs/remotes/origin/` ref, and nothing is fetched), so a stale clone or a shell user can still steer the local mark. CI is the real check.
- A refused mark deletes the older one, so a stale good mark cannot carry a failing run through.
- The check must not edit files. If the tree hash changes while it runs, the mark is refused.
- No check configured: the mark is refused with the lines to add. An approved `--mark --skip "<reason>"` still works locally and runs no check; CI still runs it.
- The mark stores `{command, exit, source}`. `check`, `attest` and the pre-push hook treat a clean mark with no passing `check` result as no review. An old mark from before this change blocks, so re-run the review loop.
- The agent still reports only the findings count. It cannot report a pass the gate did not see.
- `sync --project` prints a note when the repo has no check command. It never invents one; the `project-setup` skill proposes one for the stack and asks.

### Pass stamp (NFX-97)

The review loop's last test run and `--mark` used to run the same suite twice. Now the last run goes through the gate and leaves a stamp that `--mark` trusts.

```
run-check --stamp ──► trusted check (as --mark) ──► pass, tree unchanged? ──► write signed stamp
                                                    │ fail, timeout, edits files, detached
                                                    └──► refuse, remove any stamp
--mark --findings N ──► stamp MAC valid and tree, branch, command, source match? ──► yes: no run
                                                                                 └─► no: run the check
```

- `review-gate.py run-check --stamp` reads the check like `--mark` (default branch first), streams its output, and writes `claude-review-check-pass` in the git dir: `{tree, branch, command, source, timeout, exit, time, mac}`.
- The MAC is HMAC-SHA256 over the other fields, with a random key in `claude-review-stamp-key` in the git dir (mode 0600, created on first use). A stamp written by hand or by a test does not verify. The key is read before the run, and both the stamp run and `--mark` remove any stamp the check command wrote, so a failing check cannot leave one for the next mark.
- In a review round with no fixes, `run-check --stamp` is the only full suite run. A round with fixes runs the suite once after the last fix, and the delta round and the post-Argon fix add none (NFX-138).
- review-loop waits for `run-check --stamp` to exit before `--mark`; a mark that starts first finds no stamp and runs the check.
- `--mark` deletes the stamp when it reaches the check, used or not, so one stamp serves one mark. A mark refused before that (a bad `--tier`) leaves it for the next try.
- Any changed, added or removed file that git does not ignore changes the tree, so the stamp no longer matches and `--mark` runs the check. So do another branch, a changed command or timeout on the default branch, or a different source.
- Limit: the key is readable by the same user, so this stops a stray write, not a deliberate forger. The mark itself is a plain file, and CI runs the check on every PR anyway.

### Delta round and findings log (NFX-344)

No review ends with a fix that no reviewer has seen.

```
loop ends ──► Fable pass, fix-now lows, final Argon call ──► unseen fix? ── no ──► stamp and mark
                                                                 └─ yes ──► testfail.py delta: a check fix has a failing test?
                                                                             │ no: add the test, or revert the fix
                                                                             └─► one delta round on the fix diff
                                                                                  └─ bad fix: revert it
```

- The delta round runs for any unseen fix, whatever its severity: also one from the last round at the cap. It is one round, outside the cap, over the diff from the last tree a reviewer saw to the final tree.
- A serious problem in the fix for a `high` or `med` reverts that fix, and the finding stays open in `--findings`, so the gate blocks the PR. A reverted low becomes a `follow-up`.
- Before the reviewer call, `testfail.py delta --tree1 <tree1>` compares the working tree with the last reviewed tree (NFX-242). A fix to a check (a hook, a gate, a refuse or keep rule) needs a test that fails on that tree, and one of the nearest case it must still refuse or keep, which the script cannot check. A production change with no changed test file is `no` at once, where `run` says `n/a`; docs, tests and comments alone are `n/a`. It prints a `Delta-Tests:` line, writes no stamp, and refuses with exit 2 when a half, or the wait for a suite slot, passes the `[check] timeout`. The gate does not read it.
- After it only reverts are allowed. A fix that then fails `run-check --stamp` is reverted, not repaired.
- Just before `--mark`, `session_report.py finding` appends each finding's outcome, and each round that found nothing, to `findings.jsonl` in the ticket's report folder. It is a record for later decisions about rounds: the gate does not read it, and a log error changes nothing in the mark. `session_report.py findings-table <KEY>` prints it as the `## Review findings` table for the PR body, so a retro needs no transcript (NFX-202).

### Proof stamp and the AC-Proof line (NFX-105)

`claude/skills/review-loop/scripts/prove.py` runs a ticket's `Proof:` lines and stamps them, so a `/goal` condition can name one line instead of trusting a sentence.

```
prove.py run LIST ──► every `Proof:` line parses? ──► run each proof in order (stop at the first fail)
                       │ no: refuse                     │ fail, timeout, edits files, detached HEAD: refuse, no stamp
                       │                                │ proof == [check] command and check stamp matches: reused, not run
                       └─► all pass: write signed claude-proof-pass
prove.py attest LIST ──► stamp MAC, kind, tree, branch and proof hash match? ──► AC-Proof: n/n [guard:g ]manual:m <tree> <sha>
prove.py lint LIST ──► same parser, runs nothing ──► "line N: why" for each refused line (exit 2), else exit 0
prove.py base-check LIST --base HASH ──► each command proof in a clone at HASH ──► "proof N (line L): passes on the base" refused unless guard: (exit 2)
```

- `--jira KEY` replaces LIST in all four commands (NFX-284, macOS only). `jira_ticket.py` reads the description with the read-only token in the keychain (`docs/RUNBOOK.md`, Jira token for `--jira`), writes it as Markdown and passes on the "Acceptance criteria" section, heading included, so `line N` counts from the heading. A failed fetch, or a ticket without exactly one such section, exits 2. The proofs come from whoever can edit the ticket, so `lint --jira` lists them and prints `--expect HASH`; `run` and `base-check` refuse a `--jira` call without it or with proofs that changed since. `run` and `attest` each fetch: a proof edited in between changes `list_sha`, and `attest` refuses.
- LIST is any Markdown file holding the ticket's acceptance criteria. `Proof: \`command\`` is run at the repo top level (default 600 s each, `--timeout`). `Proof: manual: <step>` is listed and never run or counted. `Proof: manual: <step> Backup: <proof>` is the same, and `attest` lists the backup under the step; an empty or repeated `Backup:` is refused. Any other `Proof:` line is refused, so a typo cannot drop a criterion. A list with no command proof is refused.
- `Proof: guard: \`command\`` marks a no-regression check (NFX-213, NFX-299). It runs and counts in `n/n` like a command proof, and `attest` adds `guard:g`, how many of the `n` are guards, and lists each as `guard:`. A list with no guard prints the line without `guard:`, as before NFX-299, so older lines and conditions still match. The marker is part of `<sha>`: turning a proof into a guard changes it. review-loop's reviewer does not judge whether a guard can fail, but a ticket whose only command proofs are guards is a `med`: nothing proves the change.
- The stamp is `{kind: "proof", tree, branch, list_sha, passed, total, manual, exit, time, mac}` in the git dir. It reuses the pass stamp's helpers and key (`name=` picks the file), and the `kind` field keeps the two stamps from standing in for each other. `list_sha` is the SHA-256 of the normalized, ordered proofs, not of the file: reworded criteria keep it, a changed, added, removed or reordered proof does not. The list is read once, so the hash and the run use the same bytes.
- A command proof that is exactly the trusted `[check]` command (after the parser strips it) is not run again when a valid `run-check --stamp` stamp matches the tree, branch and check (NFX-218). The match is `--mark`'s: the gate's `trusted_check`, `stamp_fields` (tree, branch, command, source, timeout) and `valid_stamp`, read once before any proof runs. `run` prints `proof N: reused check stamp <tree>` and counts the proof as passed; the proof stamp and the `AC-Proof:` line look the same as for a run. The check stamp is left for `--mark`. A reused proof was bound by the `[check]` timeout of the stamp run, not by `--timeout`. No stamp, a stale or forged one, another branch, a different command (other flags or arguments too), a check the default branch changed, or a gate without those helpers: the proof runs as before. testfail.py uses it to skip its with-change run on a `no` (NFX-209).
- A proof that fails, times out, edits any file git does not ignore, or runs on a detached HEAD writes no stamp and removes an older one. The key is read before the run and the stamp is removed after it, as in the pass stamp, because a proof is branch code.
- `attest` never runs anything. It prints the line plus each command and each manual step, so review-loop can compare them with the ticket's criteria. Change the tree, the branch or a proof and `attest` refuses until `run` is repeated.
- `lint` (NFX-208) is for tickets before coding: ticket-check runs it on the acceptance criteria. It shares `run`'s parser, lists every refused line instead of the first, needs no repo and writes nothing. A list with only manual proofs passes, since that rule is about running the list, not a line.
- The gate hook does not read this stamp, and `review-gate.py attest` is unchanged. Put the `AC-Proof:` line in the PR body; `/goal` can compare its count and `<sha>`.
- What it proves: each command proof exited 0 on this exact tree and branch, with no file edited, for this exact list of proofs; a reused proof exited 0 in the check stamp's run on that same tree and branch.
- What it does not prove: that a proof is a good one. The proofs come from the list the branch author supplies, CI does not re-run them, and the key is same-user readable, so a deliberate forger is not stopped (a `setsid` child can also outlive the process-group kill). A proof weakened to `true` changes the hash, and review-loop compares each proof with its criterion. Manual proofs are not run: the line shows `manual:m` so the goal can require 0.

#### `/goal` condition template (NFX-106)

Paste this as the end of a `/goal`, with N set to the turns you will allow (for example 40). The evaluator reads only the transcript, so each part is something the transcript shows:

```text
Done when the PR body or the last prove.py output shows "AC-Proof: n/n manual:0 <tree> <sha>" with n/n complete and <sha> matching the ticket's proofs,
python3 -B scripts/run_checks.py passes,
and review-loop ran "--mark --findings 0" and its output says "review recorded for tree" without "(skipped:",
at most N turns.
```

- When the ticket has guards, write `AC-Proof: n/n guard:g manual:0 <tree> <sha>` in the condition, with their number.
- `run_checks.py` is this repo's check command; in another repo, name that project's check command instead.
- "review recorded with 0 open" is the `--mark` call with `--findings 0` that prints `review recorded for tree <tree>`; a refused mark prints an error instead, and a `--skip` adds `(skipped: ...)`, so neither counts.
- `manual:0` means the goal fails while a manual proof is left, so a hands-off run needs command proofs only.
- Every finding then has a disposition (`fix-now`, `follow-up` or `note`, see the review-loop skill); the PR body carries the follow-up drafts and the notes.

### Test-fail stamp and the Tests-Fail-Without line (NFX-190)

`claude/skills/review-loop/scripts/testfail.py` shows whether the tests in a diff fail without the change, so a reviewer no longer guesses.

```
testfail.py run ──► diff vs base: test files and production files (docs and lockfiles are neither)
                     │ no test file or no production file: n/a
                     │ comment_check.py verify: only comments, no file left to the suite: n/a (comments only), no run (NFX-251)
                     └─► temporary clone outside the repo (git clone --shared, ignored files not copied)
                          ├─ run [check] with the change ── fails ──► baseline-fail
                          │   (with a run-check --stamp stamp for tree, branch and check, NFX-209: runs only
                          │    after the restored run fails; a restored pass is `no` after one run)
                          └─ restore every changed non-test file to base, docs too (added ones deleted), run [check] again
                              passes ──► no   fails, names a new test ──► yes   fails, names none ──► build
                              (a name the passing run also printed does not count)
testfail.py attest ──► stamp MAC, tree, branch, base, check and config match? ──► Tests-Fail-Without: <verdict> <tree> base:<hash> [(comments only)]
```

- Exit 0 for `yes` and `n/a`, 1 for `no`, `build` and `baseline-fail`, 2 for a refusal (timeout, detached HEAD, no `[check]` command, a tree that changed during the run, an unreadable base); `attest` exits like the run it attests. `build` is never proof: a build or import error does not show a test fails. A timeout is a refusal with the same `[check] timeout` as `--mark`, never a pass.
- The check command is the gate's own: the default branch's `.nousfx/project.toml` when it has one. Two optional keys in `[check]` are read from the same copy: `tests = ["glob", ...]` (default in review-loop `references/testfail.md`: `test_*`, `*_test.*`, a `tests/` folder and the Gradle layout) and `failure_pattern = "regex"` (group 1 names a failing test; the default covers unittest, pytest, go, cargo, Gradle and Flutter). The gate ignores them.
- A third optional key, `setup = "npm ci"` (NFX-296), is read from the same copy and is also ignored by the gate and CI. `testfail.py` runs it in the clone before the check, because the clone has no gitignored file, so it never links or copies the project's own `node_modules` or `.venv`. It fails or times out: exit 2. Variables and `PATH` entries that point into the project or an active virtualenv or conda environment are dropped for those runs. Details: review-loop `references/testfail.md`.
- The real working tree and index are not written: trees are hashed from a temporary index seeded from HEAD without stat data (so every file is hashed again and tracked files that match `.gitignore` stay in), git runs with `GIT_OPTIONAL_LOCKS=0`, literal pathspecs and no inherited `GIT_DIR`, and a run that finds the tree changed refuses. The clone runs no git hooks (`core.hooksPath` points at an empty folder) and is removed in `finally`.
- The stamp (`claude-testfail-pass` in the git dir, `kind: "testfail"`) is signed with the pass stamp's key and binds tree, branch, base, command, source, timeout, config and verdict. The gate hook does not read it. Put the `Tests-Fail-Without:` line in the PR body next to `AC-Proof:`.
- A valid `run-check --stamp` stamp for this tree, branch and check (NFX-209), matched as `--mark` matches it (`stamp_fields`, `valid_stamp`) and left for `--mark`, puts the restored run first. When it passes, the verdict is `no` after one run, and `run` (and `attest`, from the stamp) prints `  with change: run-check --stamp pass for this tree; not run again`. When it fails, the with-change run still runs in the clone after it (the clone is cleaned and reset to the tree first), and the line reads `run in the clone after the restored run failed (a run-check stamp stands in only for a no)`: the stamp's pass was in the working tree and kept no log, and that run is both the clone's `baseline-fail` check (gitignored setup the clone lacks) and the passing log the names are filtered against. No stamp, a stale or forged one, another branch or another command: both runs in the old order, and the line reads `run in the clone`.
- Limits: it proves the tests failed without the production files on this tree, not that they are good tests. A pure refactor passes legitimately (`no` is waivable with a stated reason). The check runs twice, so a slow suite doubles, except a `no` with a matching check stamp. The stamp key is same-user readable, like the other stamps.

### Comment check (NFX-196)

`claude/skills/review-loop/scripts/comment_check.py <base>` lists the comments a diff adds (Python, shell, Kotlin, Dart, TypeScript, JavaScript; never Markdown), one `file:line kind text` line each, and a count per kind. The gate does not read it and it exits 0 whenever it ran. In Step 0 the author fixes each flag or keeps it with a reason, before round 1, and the reviewer judges only the flags left, each with that reason, plus any that later rounds add (NFX-310). The reviewer turns a real flag into a `med` finding at confidence 60 (`references/comments.md`, NFX-233), which the loop must fix (with the change the finding names) or reject with a reason naming the keep-list item or the external cause, or saying why the named fix cannot be made, so an unfixed one counts as open in `--findings`. The keep list is one structure, `KEEP` in the script, which the `delete-comments` skill's two modes share (NFX-228: `--all PATH` inventories every comment, `verify BASE` exits 2 when more than comments changed); `--keep-list` prints it. Only added lines count, and a comment the same diff removes elsewhere (a move, a rename, a re-indent) is not new.

### Where prove.py and testfail.py load the gate (NFX-214, NFX-316)

Both scripts sign their stamps with the gate's helpers, so they load the gate `--mark` runs, never one the branch under review can edit. Reader first, as Via does (NFX-207); the first file that exists wins:

```
1. <home>/.claude/hooks/review-gate.py                          the installed gate (home from the passwd record, not $HOME)
2. <home>/.gemini/config/plugins/nousfx/hooks/review-gate.py    the agy plugin's gate, hash-checked against hooks.json
3. <git-dir>/nousfx-gate/current/hooks/review-gate.py           the default branch's copy the cloud hook extracts
4. NousFX checkout only: claude/hooks/review-gate.py next to the skills folder (abspath, then realpath)
none: refuse (exit 2), naming paths 1, 2 and 3
```

- A project copy (`.claude/skills/review-loop/scripts`, from the sync) has no step 4. Its sibling `.claude/hooks/review-gate.py` and any `.gemini/...` copy in the repo are repo files, so a branch could edit them to stamp its own `AC-Proof:` and `Tests-Fail-Without:` lines. The refusal says so and names the trusted paths.
- Step 2 exists for machines synced with `--tools agy` only (no `~/.claude`). Before `exec_module()`, both scripts verify the SHA-256 of `review-gate.py` (`--expect` entry 2, 0-based index 1) and `pr_create_parser.py` (entry 3, index 2, imported at load time by `review-gate.py`) against `<home>/.gemini/config/plugins/nousfx/hooks.json` (accepting 3 or more `--expect` entries). A mismatch or missing/malformed `hooks.json` refuses with exit 2 without falling back to step 3 or 4, and names the sync command. (`git_refs.py` is not hashed in `hooks.json` yet, as in `nousfx_agy.py`.)
- How a script knows it is in a NousFX checkout: the folder holding `skills/` and `hooks/` is named `claude` (the source layout) for both the path it was run by and its real path. A project copy and the installed copy are run from a `.claude` folder, which the branch cannot rename. A committed link from `.claude/skills/review-loop` into a `claude/` tree still runs from `.claude`, so it refuses too.
- Step 3 runs `git rev-parse --absolute-git-dir` in the repo with every `GIT_*` variable dropped (a committed `.claude/settings.json` `env` block could set `GIT_DIR` to a fake git dir in the repo) and with `safe.bareRepository=explicit` (a committed folder shaped like a bare repo is not a git dir). `--show-toplevel` fails inside any git dir, so that check holds on git older than 2.38 too. Outside a repo, step 3 is skipped.
- A gate that exists but cannot load, fails hash verification, or lacks a name the script needs, refuses with exit 2 (both scripts' refusal code; testfail's exit 1 is a verdict). The next step is never tried. "Too old" says to re-run the sync for the installed or agy gate, and to merge the gate change first for the cloud copy (main's gate predates the script).
- `prove.py lint` loads no gate.
- Limits: in a NousFX checkout with no installed or agy gate, step 4 is the branch's own gate (NousFX has no cloud hook). In a project the scripts themselves (`prove.py`, `testfail.py`, `tier.py`, `suite_slot.py`) are repo files a branch can edit; this closes "honest script, tampered gate", not "tampered script". `tier.py` loads `git_refs.py` from `../../../hooks` of its real path, which is `.claude/hooks` in a project; testfail does not reach that today (it calls `tier.merge_base` without a base ref), but a call to `tier.default_ref` or `tier.branch_ref` would. `python3 -B` without `-I` leaves PYTHONPATH from an `env` block open, as in NFX-207, and so does PATH (a committed `git` or `python3` earlier on it answers for the real one). On Windows the home is `USERPROFILE`, which that block can set too (there is no passwd record); an empty or relative home skips steps 1 and 2. A repo cloned at the home folder supplies its own `<home>/.claude/hooks` or `<home>/.gemini/...` as steps 1–2 (follow-up).

### Suite slots (NFX-217)

Parallel sessions on one machine share N slots for full suites, so a stamp or a test-fail verdict is not decided by machine load. `claude/skills/review-loop/scripts/suite_slot.py` holds them.

```
gate run_check (--mark, run-check) ──────────┐
run_checks.py (run by hand) ──────────────────┤
testfail.py run (after the clone, both runs) ─┴─► a slot free? ── yes ──► run, release on exit (kill -9 too)
                                                    │ no
                                                    └─► "waiting for a suite slot (k of N busy)" on stderr, then wait
```

- N = max(1, CPUs // 4): 3 on a 12-CPU Mac. `NOUSFX_SUITE_SLOTS=<n>` overrides it; a bad value falls back with a note.
- One lock file per slot in `~/Library/Caches/nousfx/suite-slots` (macOS) or `$XDG_CACHE_HOME`/`~/.cache` (Linux), with the home folder from the user record, not `$HOME`, so a suite that moves `HOME` shares the same slots; `NOUSFX_SUITE_SLOT_DIR` overrides it. A slot is an exclusive `flock`, which the kernel drops when the holder exits in any way, so a killed run never leaves a slot behind. The file holds the holder's PID.
- One slot per process tree: the holder exports `NOUSFX_SUITE_SLOT_HELD=<pid>:<file>`. The check the gate or testfail.py starts (usually `run_checks.py`), and a suite that runs `run_checks.py`, see a live holder there and take no second slot, so nothing waits on its own parent.
- No limit, with a one-line note, on Windows (no `flock`), when the folder cannot be made, or when a project copy of testfail.py has no `suite_slot.py` next to it (re-run the sync).
- A stuck wait means a live run holds every slot (only `testfail.py delta` gives up on its own): `cat` the slot files for the PIDs, and stop that run if it hangs. Never delete a slot file or the folder: the holder keeps running on the removed file, so one more suite gets in (a waiter re-makes the folder and carries on).
- The `[check] timeout` starts after the slot is held: the gate's `run_check` takes it before it starts the command, and testfail.py before its first run. The gate loads `suite_slot.py` from `../skills/review-loop/scripts` next to it; CI and the cloud copy have none, so they run with no limit and a note.

### In CI

- `review-gate.py run-check --ref origin/<base>` reads the command from the base branch and runs it in the PR checkout. The workflow takes the gate from the base branch too, so a PR cannot change the command or the script that reads it.
- It runs after `verify-attestation`, always. A skip attestation waives the review, not the tests, so a failing test fails the job even with `skipped:` in the PR body. A local `--mark --skip` still runs no check.
- A failing test fails `review-gate / check` even when the PR body holds a valid `Review-Gate:` line. The command's output goes to the job log. The step also requires the gate's `Check passed.` line, so a base gate that only contains the word `run-check` cannot pass the job by falling through.
- A check command can write a mark itself, since it is branch code. A refused mark deletes the marker again, so nothing it wrote survives.
- If the base branch has no `run-check` or no `[check]` command, the job fails with a clear message. The PR that introduces them is merged by hand, as with attestations.
- The repo's workflow must install whatever the command needs. NousFX needs only Python.

### Limits

- The tests and any script the command calls come from the PR, including `scripts/run_checks.py` here. A branch can change a test or the runner. A human review is what stops that; this only stops it being skipped silently. The runner fails when it finds no suites.
- A timeout kills the command's whole process group (POSIX). On Windows only the shell is killed.
- `.github/workflows/review-gate.yml` also comes from the PR. Require a review on `.github/` (CODEOWNERS) if that matters.
- The check needs Python 3.11 or later (`tomllib`).

## agy adapter

```
agy run_command ──► hooks.json ──► agy_gate.py ──► review-gate.py check --tool T --allow-non-repo ──► deny / silence
```

- `harness/agy/agy_gate.py` is a PreToolUse hook on `run_command` and the file tools. Sync writes it with `hooks.json` and its own copy of the gate into the nousfx plugin folder, so it needs nothing from `~/.claude`.
- It reads `toolCall.args.CommandLine`, every folder in `workspacePaths` and any folder-like argument (`Cwd`, `WorkingDirectory` ...), and asks the plain `check` entry once per folder. The one call I saw had no folder argument, so I check every folder I can find.
- The matcher is `run_command|.*create_pull_request`, plus a second group on `read_file|view_file|write_file|edit_file` for the deny list (NFX-318, `docs/sync.md`, "agy gets the same list"). A file call never reaches the gate.
- It also adds agy's top-level `cwd` (the folder agy started in, NFX-313 item 7) as one more folder to check. `cd sub && gh pr create` still sends the outer `cwd`, so the gate's own `cd` parsing stays. A `cwd` that is not a string is a deny; one that is not an existing folder is a deny only when the command could open a PR.
- A shell command that runs `review-gate.py` with a waiver flag (`--skip`, `--tier-override`, `--allow-branch`, `--via-skip`) gets `force_ask` once the gate has nothing to block, so agy asks the user even after "always allow" (NFX-313 item 5). Headless `agy -p` denies a `force_ask` by itself. `--dangerously-skip-permissions` skips `force_ask`, so the hook walks its parent processes with `ps` up to the one named `agy`: when a process on the way carries that flag, or no `agy` is found (Windows, no `ps`, an agy started as `node cli.js`), the waiver is a deny with "run it in your own terminal". For the plugin's own gate the flags are read from the parsed command, so quoting (`--sk'ip'`) cannot hide one. For any other copy (Claude's) it is best effort like Claude's `ask` rules: the text, as written or unquoted, is matched, so `python3 -c`, a copy of the script or a variable gets past it. The process walk is not proven against a live agy yet: if waivers are always denied there, agy's process tree needs recording.
- A create-PR tool is checked in each folder like a PR create command, with its `body` (or `Body`) argument passed as `check --body-file` (NFX-85). I have not seen how agy names an MCP tool or its arguments, so that part is untested.
- On Windows it tries both the bash and the PowerShell parser (`--tool Bash`, `--tool PowerShell`) and blocks if either finds a create.
- To block, it prints `{"decision":"deny","reason":...}` with the gate's own message. To allow, it prints nothing, so agy's normal permission prompt still applies. An explicit `allow` might skip that prompt.
- It runs the gate with no `GIT_*` variable in the hook's own environment, so an inherited `GIT_DIR` cannot hide the repo. A workspace root that no longer exists is skipped; with none left, it denies. Only whole argument names count as a folder (`Cwd`, `WorkDir`, `Folder`, `Path` ...), so `IsDirect` is ignored. A folder argument that does not exist is a deny only when the command could open a PR.
- A PR create that sets `GIT_DIR` or `GIT_WORK_TREE` inside the command (`GIT_DIR=... gh pr create`, `env GIT_DIR=...`, `export GIT_DIR=...`) is blocked, in the Claude hook too: gh would resolve another repo than the one the gate checked.
- Integrity: sync writes the sha256 of `agy_gate.py`, `review-gate.py`, `pr_create_parser.py` and `deny-list.json` into the hook command in `hooks.json` (scripts that read these hashes use only entries 2 and 3, so the fourth is compatible). The adapter denies when a file does not match, denies a shell command that names the plugin folder (`plugins/nousfx`), and denies a write or edit file tool there. That raises the bar for a model that edits the gate to disarm it. It is not a lock: the plugin folder is writable by the same user, an edited adapter can skip the check, and `hooks.json` (which agy guards) is the only anchor. Every sync run re-tests the installed hook.
- On Windows both parsers run, so a bash `cd "C:\repo" && gh pr create` can be blocked by the PowerShell pass; the reason starts with `[PowerShell parser]`.
- It fails closed: bad JSON, a missing field, no usable workspace, a missing or crashing gate, an overall time limit (the `--budget` in `hooks.json`, 55 s under its 60 s timeout; 25 s when an old `hooks.json` has none) all deny. Each gate run gets what is left, less a second, as its own `--budget`.
- I ran it against the real `agy` in a temp repo: `gh pr create` came back as `tool call denied by pre-tool hook: Blocked: no review recorded ...` (`docs/agy-capabilities.md`).
- Known limits, same as the Claude hook: `gh alias`, SDK calls, `cmd /c` and `gh -R owner/repo pr create` from a folder that is not a repo are not recognized. An MCP create-PR tool called from a folder that is not a repo is blocked. Opening a PR from a UI or another tool is not seen. CI is the gate for those.
- OpenCode has no adapter yet (NFX-50). Until it does, CI is the only gate there.

## Commit key check (NFX-86)

A commit made on the wrong branch is caught where it happens. In the NFX-10 session a commit `NFX-10: ...` landed on `cesar/NFX-83` after another session switched the shared checkout, and nothing noticed.

The rule: the branch is `<prefix>/<KEY>`, and the subject starts with `KEY:` or `KEY, KEY:` that holds the branch's key.

| Commit | Local | CI |
|---|---|---|
| Subject keys include the branch key (`NFX-86: x`, `NFX-85, NFX-86: x`) | pass | pass |
| Subject names only other keys, or has no key at the start | warn | fail |
| Merge commit | skipped | skipped (`--no-merges`) |
| Subject git writes itself (`Merge `, `Revert "`, `fixup! `, `squash! `, `amend! `) | skipped | a merge is skipped; the others are not judged by the rule |
| Detached HEAD, or a branch with no key | skipped (the branch rule covers it) | the branch step fails first |

- **Git hook.** `claude/githooks/commit-msg` warns on stderr and always exits 0. Install it with `cp claude/githooks/commit-msg .git/hooks/commit-msg && chmod +x .git/hooks/commit-msg` (or put it beside `pre-push` in the folder `core.hooksPath` points at). It skips a merge, rebase, cherry-pick or revert in progress. `git commit --no-verify` skips it. Sync does not install it yet.
- **Claude hook.** The same gate hook reads a literal `git commit -m "..."` subject (also `-am`, `--message=`, and a `$(cat <<'EOF' ...)` heredoc) and adds a warning to the tool call. It never blocks. It stays silent when the subject is not literal (`-F`, an editor, a variable), when the command holds a `cd`, `git -C` or `--git-dir`. A call that also creates a PR is gated first; the warning is added only when the gate allows it.
- **CI.** The step after the branch check copies the base branch's `review-gate.py` and runs `check-commits "$HEAD_REF" --base <merge-base>`. It prints one line per bad commit and fails the job. The `branch-exception` label (OWNER or MEMBER author) skips it, like the branch step. A base gate without `check-commits` (the PR that adds it) gives a warning and no check.
- The check reads subjects only. It does not stop a rewritten history or a key typed to match, so it catches the slip, not a person who means it.

## Pre-push hook: advisory

- Template: `claude/githooks/pre-push`. Install it with `cp claude/githooks/pre-push .git/hooks/pre-push && chmod +x .git/hooks/pre-push`, or link it from `.git/hooks`. Point `core.hooksPath` at the folder only when `.git/hooks` holds no other hooks: it switches them off (graphify's `post-checkout` and `post-commit`, for example).
- The gate script runs from outside the repo: `<home>/.claude/hooks/review-gate.py`, with `pr_create_parser.py` and `git_refs.py` (the default-branch rule, shared with `tier.py`; without it `--mark` refuses) beside it. The sync (`python3 -B scripts/nousfx_sync.py --tools claude`) puts all three there from this repo's `claude/hooks/`; by hand, copy all three. `<home>` comes from the passwd record, not `$HOME`. A copy inside the repo is code under review, and a branch could edit it to pass.
- Repo copies (`.claude/hooks/`, from `project-setup`) are only a fallback for cloud sessions, which have no `~/.claude`; the project's Claude hook (project-setup's `assets/settings.json`) uses one only when `$HOME/.claude/hooks/review-gate.py` is missing (it checks `$HOME`, not the passwd home). Locally the gate is always `~/.claude/hooks/review-gate.py`, for this hook, for review-loop's `--mark` and for the gate `prove.py` and `testfail.py` load (they never load the repo copy; see "Where prove.py and testfail.py load the gate"). In the cloud the hook never runs the branch's copy (NFX-107): it reads the gate, the parser and `tier.py` from the default branch with `git show` into `<git-dir>/nousfx-gate/<key>/` (the key names main's hooks folder, so a new main makes a new folder and a running hook never loses its files; `current` points at the latest) and runs that with `python3 -I -B --repo-copy <the repo copy>`. That gate blocks a PR create (`gh pr create` or a create-PR tool) with "the gate copy differs from main" when the repo's gate or parser is not byte for byte main's; other commands still run. The default branch is `origin/HEAD` when it is `main`, `master`, `develop` or `trunk`, else `origin/main` (other names: not covered). Nothing is fetched: when that ref is missing the hook blocks what looks like a PR create (`gh pr create` or `new`, `hub pull-request`, `glab mr create`, a `gh api …/pulls` call, a create-PR tool) with "fetch origin first" and passes everything else. A branch that deletes the copy is still checked, because the gate comes from main. Quotes and backslashes are stripped before that match, so `gh pr cre''ate` is caught; any command with the words `gh` and `pr` (or `createPullRequest`, `pulls`, `pull-request`) is blocked while origin is missing. Limits: main's copy must already hold `--repo-copy` (an older one ignores it and only runs isolated), the PR that first adds the copy is blocked in the cloud when main has none ("no review gate copy to compare with"; open it locally), a branch that commits an edit and restores main's bytes in the working tree only passes this check (CI still judges it), and a branch can still edit `.claude/settings.json` or rewrite the local `refs/remotes/origin/*` refs the compare reads (nothing is fetched or verified against the remote). The extracted gate sits in the git dir, which any command in the session can write; it is reused without re-checking its bytes. The hook is advisory; the protected `main` and CI's base-branch gate are the real check. `nousfx_sync.py --project` refreshes a stale copy (`--check` reports it as drift) and never adds one.
- `REVIEW_GATE_DIR` overrides that folder. It is for tests and for my own shell. The hook refuses it, and blocks the push, when the folder is inside any git work tree (or git cannot say), because code in a work tree is code under review.
- It fails closed. A missing gate script, missing `python3` or any git error blocks the push.
- It reads the ref list git sends on stdin. Deletes, tag pushes and pushes of the default branch (`main`, `master`, or `origin/HEAD`) pass. Any other branch push is judged on the tree of the pushed commit (`local_sha`), not the checked-out branch. That tree needs a valid review mark recorded on the pushed branch name, and that name must be `<prefix>/<KEY>`. The mark holds the local branch name, so a push to a remote branch with another name (`git push origin ana/A:ana/B`) blocks; push under the same name. A sha that is not a commit blocks. It calls `review-gate.py check ... --tree TREE --branch NAME`.
- Screenshots branches are retired (NFX-236): PR shots go to monthly `evidence-YYYY-MM` releases (`docs/pr-evidence.md`). The `check-shots` command (NFX-143) is gone, so a push of a legacy `-shots` branch is judged like any other branch and blocks without a review mark.
- It is advisory. `git push --no-verify` skips it, and nothing on the client can stop that. I never treat it as the only control.

## CI: the real gate for tools without hooks

- Workflow: `.github/workflows/review-gate.yml`. It runs on open, push, reopen, description edit and label changes.
- Its first step runs the base branch's `review-gate.py check-branch "$GITHUB_HEAD_REF"`: the shape `<prefix>/<KEY>` with any lowercase prefix, since CI does not know whose prefix it is (NFX-119). A bad name fails the job with the expected form. A base gate without `check-branch` (the PR that adds it) gives a warning and no check.
- The `branch-exception` PR label skips that step only when the PR author's `author_association` is OWNER or MEMBER, like a tier override. It checks the author, not who added the label: anyone with triage rights can label an OWNER's PR. No ask rule covers adding it (`gh pr edit --add-label`), so for an agent using my token the rule that it is my call is prose only. Adding the label re-runs the job. Bot and fork branches (`dependabot/...`, a contributor's own name) fail the step and the label cannot help them; an allowance comes when one is needed. Agents never add it; it is the user's call, like `--allow-branch`. The repo owner creates the label once: `gh label create branch-exception`.
- A second step, after the branch check, runs `check-commits` on the PR's commit subjects (see Commit key check, NFX-86).
- `project-setup` does not install this workflow in other repos, so there is no second copy to update.
- It takes `review-gate.py` and `pr_create_parser.py` from the base branch (`git show origin/<base>:...`), never from the PR. A PR cannot edit the gate to approve itself.
- The PR body reaches the job through an env var and a file. It is never interpolated into a shell command.
- The job passes only when the PR description or the last commit message holds a `Review-Gate: <tree hash>` line whose hash equals the tree of the PR head commit.
- A skip attestation passes only with the `review-skip` label (NFX-110), and the log shows `skipped: <reason>`.
- **Skip label (NFX-110).** For a `skipped:` line the attestation step also needs the `review-skip` PR label, applied last by the repo owner or an org member. It lists the PR's events (`gh api --paginate repos/<repo>/issues/<n>/events`, which is why the workflow has `issues: read`), takes the last `labeled` event for `review-skip`, and fails when that actor is a bot, is neither the repo owner nor an org member (`gh api orgs/<owner>/members/<login>`), or when the events cannot be read. The PR author's `author_association` does not count: it says who opened the PR, not who labeled it. Adding or removing the label re-runs the job. On a personal-account repo only the owner passes; the org-member call may need a token that can read members, and when it fails the step fails closed. The check reads who applied the label, not whether a person meant it: an agent that runs `gh pr edit --add-label review-skip` with my token shows up as me and passes, and no ask rule covers that command, so "agents never add the label" is prose only here, like the `branch-exception` label above. The label is tied to the last push (NFX-147): a push needs the label applied again (remove it and add it again: adding a label that is already on the PR creates no event), and the label's last event must be a `labeled` one that is strictly newer than that push. GitHub keeps no server time for a normal push, and a committer date can be forged, so the push time is the earliest review-gate run for the head SHA and PR (a run starts on every push) that is not older than the last `head_ref_force_pushed` event; no such run fails the check. The check reads the runs with `actions: read`. Any push counts, even one with the same tree. A label applied before the first run of a new PR, or on a push that starts no run (`[skip ci]`), fails until I apply it again. A page I loaded before a push can still be clicked after it: the label then passes only if its time is later than the run's, so I look at the new diff first. CI also cannot tell a hand-written `Review-Gate: <tree>` line without `skipped:` from a real review (the known hole above); this check covers skip lines that `attest` wrote. The label is my call, like `--allow-branch`. I create it once: `gh label create review-skip`. A real review needs no label.
- Making it required is a manual step in GitHub: Settings, Branches, branch protection, require the `review-gate / check` status.
- First PR that introduces the gate: the base branch has no gate (or none with `verify-attestation`). The job fails with a clear message, it does not pass. I merge that one by hand as the owner.

### CI tier check (NFX-70)

After the attestation and before the check command, the job recomputes the review tier, so a PR opened past the local gate (`--no-verify`, another tool) cannot claim a lower tier than its diff earns.

```
base tier.py --base <merge-base> ──► tier.json ──┐
                                                  ├──► base review-gate.py verify-tier ──► pass / fail
PR body (env var, file) ──► Review-Tier: lines ───┘
```

- It takes `tier.py` from the base branch (`claude/skills/review-loop/scripts/tier.py`), with the gate, so a PR that edits `tier.py` is still checked with the old copy. A change to the tier rules takes effect after it merges.
- `tier.py` runs on the diff from the merge base only, with no labels: Jira labels can only raise a tier, and CI does not read Jira. So CI's tier is usually at or below the review loop's. It can be higher in two cases: the base branch's `tier.py` differs from the copy `--mark` ran (main made it stricter, or the installed copy is stale), or the PR targets an older branch (the local mark diffs from the merge base with `origin/HEAD`, CI from the merge base with the PR's base; run `tier.py --base-ref <that branch>` locally to match CI). The fix is the same: merge the base, review again at the CI tier, attest again.
- `verify-tier --tier-json FILE --text-file FILE [--author-association A]` reads each `Review-Tier:` line that starts a line in the PR body. It fails when one is below the computed tier and names the computed tier and its reasons. An equal or higher tier passes. A line it cannot read (`Review-Tier: two`, `4`) fails, even inside a code block, so a PR body that quotes the format must not start a line with it. Only the PR body is read: a `Review-Tier:` line in the last commit message is not checked.
- No `Review-Tier:` line passes, as today. **Known hole:** a PR body that drops the line is not checked. `--mark` without `--tier` still makes such a body, so the check cannot require it yet.
- CI checks out a clean commit, so it never counts untracked files; the local gate does. Same tree, same tier.
- When `tier.py` cannot read the diff, or cannot read `[review] risk_paths`, it says Tier 2 with a `Tier 2: could not ...` reason. That Tier 2 is a floor, not a measurement. When the diff was read (only `risk_paths` failed), CI compares against the tier the diff measured. When the diff was not read, the check fails closed (NFX-94) unless every line claims Tier 3: a diff too big or slow to read (git times out after 60 s) is the Tier 3 case. Re-run the job first; if it fails again, fix the cause or review at Tier 3. No override is honored then, not even an owner's: there is no computed tier to check it against.
- `tier.py` reads `risk_paths` from the default branch (`origin/HEAD`, else `origin/main`, else `origin/master`); CI passes `--base-ref <the PR base>` (NFX-108), so it reads `origin/<base>` and a stacked PR agrees with the gate. A missing or invalid `--base-ref` branch is Tier 2 with the reason, never a fall back to `origin/HEAD`. If the branch has no `.nousfx/project.toml`, it falls back to the PR's own copy, which a PR could edit (not the case here: main has the file). A base whose `tier.py` predates `--base-ref` runs as before, with a CI warning. `tier.py` loads `git_refs.py` from its own folder, else `../../../hooks`; missing is Tier 2.
- A base branch whose gate has no `verify-tier`, or no `tier.py`, fails the step. I merge the PR that introduces it by hand.
- A comment-only diff is Tier 1 at most (NFX-252). CI copies the base's `comment_check.py` next to `tier.py`; when `comment_check.py verify <merge-base>` exits 0 with `0 other changed files left to the suite` as its last line, `tier.py` caps the tier at 1 and sets `ui` false, so a gate or review-loop file whose comments were cleaned needs no Tier 3 review and no Via record. The capped reasons read `Tier 1: comments only (verify OK)`, then the old ones prefixed `was ` (verify-tier reads any `Tier N:` reason as a measurement). No cap when `comment_check.py` is missing (a base from before NFX-252), crashes, takes over 10 s, prints anything else, or leaves a file it cannot check (a doc, JSON, an untracked file), or the diff deletes a file (verify skips a deleted file it cannot type), or the diff is over 1000 lines (a cleanup PR stays under ~800, so the gate does not spend the time); a `fable-review` label still gives Tier 3 locally. Separately, a keyword on a whole-line comment (`#`, `//`, `/*`, and ` *` in languages without pointers) no longer raises the tier; `security` still reads those lines. The trade-off: a change `verify` misses gets a light review. Cesar accepted it for gate files too (2026-11-22). A project with its own copy of this workflow (PawlyPaint) must add the same `comment_check.py` line, or its CI computes the old tier and `ui` and fails a PR the local gate capped.

**Override decision.** CI honors an attested `override: computed N, <reason>` suffix when its `N` is at least the tier CI computes and the PR author is the repo owner or an org member (`author_association` `OWNER` or `MEMBER`, NFX-95), and prints `Override honored (self-asserted, not verified)` with the reason in the log. An override naming a lower `N` than CI computes fails: the diff grew after the approval, or the line was edited. Why honor it at all: the override exists for a lower tier the user approved, and the `Review-Gate:` line itself is already self-asserted. Rejecting it would make a legitimate override unmergeable without bypassing the whole check. What it buys: lowering a tier now takes a visible, explicit claim in the PR body, not a silent number.

**Who can override (NFX-95).** The workflow passes `github.event.pull_request.author_association` as `verify-tier --author-association`. Anyone who opens a PR can write an override line, so only `OWNER` and `MEMBER` count; `COLLABORATOR`, `CONTRIBUTOR`, `NONE` and the rest fail a below-tier line that carries one, and so does a missing or empty value. `MEMBER` is any member of the org that owns the repo, read-only ones included; on a personal-account repo like this one only `OWNER` applies. An org member with private membership may arrive as `CONTRIBUTOR` and fail; make the membership public. A line at or above the computed tier needs no override and passes for anyone. This narrows overrides only: any author can still drop the line (the known hole) or write a higher tier than the review ran, since both are self-asserted. Requiring the line from non-members would not help (they could write `Review-Tier: 3`) and would fail their skip attestations, which carry no tier. A base gate older than NFX-95 ignores the flag; the workflow prints a warning then. It is the PR author's association, not the editor's: someone else editing the body of an owner's PR keeps the owner's. The workflow file comes from the PR, so a PR that edits it can change what it passes; the CODEOWNERS caveat above applies.

## Via check (NFX-20)

A PR whose diff touches UI cannot be opened until `/via check` has passed on the code, or I have skipped it with a reason. The gate asks the same question CI asks, before the PR exists.

```
gh pr create ─► tier.py "ui"? ──no──► allowed (the review rules above still apply)
                    │ yes
                    ├─ unreadable, fallback, error, timeout ──► blocked (unknown counts as UI)
                    ├─ via-check-skip covers this code ───────► allowed, body gets `Via-Check: <tree> skipped: <reason>`
                    └─ via-check-ok covers this code,
                       findings_open is the integer 0 ───────► allowed, body gets `Via-Check: <tree>`
```

- **UI detection** is `tier.py`'s `ui` flag, by path (folder and file names, `.xcassets`, layout XML). One case reads the file (NFX-154): a `.kt` file whose only UI folder is `ui` and whose name has no UI ending (`ui/ask/AskViewModel.kt`) is UI only if the file or its changed lines contain `@Composable`. A diff `comment_check.py verify` proves comment-only is never UI (NFX-252, see the CI tier check). `fallback()` now returns `"fallback": true`; a fallback result, a failing or slow `tier.py`, a missing one, or output without a boolean `ui` all block with the error named. A repo with no `origin/main` (no base to diff against) blocks too.
- **The pass** is `<git dir>/via-check-ok`, written by `via_run.py pass`. It counts when its `tree` is the current working tree or HEAD's tree (the same `covers` rule as the review mark) and `findings_open` is exactly the integer `0`. Any later change makes it stale. A clean HEAD with a pass for HEAD stays valid when I add an untracked file or edit one without committing, because the PR carries HEAD only (CI compares `HEAD^{tree}`). A pass recorded on uncommitted code goes stale on the next edit.
- **Uncommitted code.** The PR carries HEAD only, so a pass or skip recorded on uncommitted code does not open the create and `attest` prints no line for it: commit the checked code, or run `/via check` again on it.
- **No base to diff against.** When `tier.py` cannot classify the diff, the create blocks, but a `--via-skip` that covers this code still opens it. That is the way out for a repo with no `origin/main`; it is my call, never an unattended run's.
- **`pending_human > 0`** passes with a note listing `pending_ids`: an unattended run routed those findings to a person, and `findings_open` is still 0.
- **The skip** is `review-gate.py --via-skip "<reason>"`. It writes `<git dir>/via-check-skip` (its own file, so a later `pass` does not erase it) with the tree, branch and reason. It refuses an empty or flag-like reason, a secret-shaped one (the same pattern as `via_run.py`, pinned by a test) and `VIA_UNATTENDED=1`. It is stale on any other tree or branch. It is the user's call: the ask rules prompt me for it, like `--skip`, and `via-check-ok` and `via-check-skip` are on the deny list.
- **`attest`** prints `Via-Check: <HEAD tree>` or `Via-Check: <HEAD tree> skipped: <reason>` after the review lines for a UI diff, and exits 2 without a valid pass or skip. The local gate also blocks the create when the body has no such line, so the PR is not opened only to fail in CI.
- **CI** runs `verify-via --tier-json tier.json --text-file ... --tree HEAD^{tree}` at the end of the attestation step, with the base branch's gate and the `tier.json` it already computed. No UI passes; a UI diff needs the `Via-Check:` line for HEAD's tree. A skip line names the tree (`Via-Check: <tree> skipped: <reason>`), so the line has to be written again for new code (anyone who can edit the body can retype the line, so this only keeps the line honest; the label itself is tied to the push, see the skip label above). It passes only with the `via-skip` label, last applied by the repo owner or an org member and after the last push: a push needs the label applied again (the same check as `review-skip`). When the body and the last commit message hold both a skip line and a plain `Via-Check: <tree>` line for the tree, the skip wins and CI asks for the label (NFX-145); paste only the `attest` output, so a stale skip line does not demand a label next to a real pass. The last commit message counts too: a skip line there for HEAD's tree (for example one written before `/via check` passed on the same code) asks for the label until the message is amended or the label is added. A skip line for an earlier tree is stale and ignored. A `tier.json` marked `fallback` fails: CI cannot tell whether the PR touches UI, so re-run the job.
- **Bootstrap.** A base branch whose gate has no `verify-via` fails the step. I merge the PR that introduces it by hand.
- **Limits.** The same as the review mark: the pass file is a claim in the git dir, not a proof, and the skip reason is self-asserted. A `Via-Check:` line can be typed into a body by anyone who can edit it; the label check is what keeps a skip visible. UI detection is by path, so a Kotlin file outside a UI folder with a non-UI name is not UI to the gate, nor is a `.kt` file under `ui/` with no `@Composable` (a modifier extension, for example). `CI reads the first line `verify-via` prints and compares it exactly, so a skip reason that quotes another outcome cannot skip the label check. Locally, `tier.py` classifies the working tree against the base, not HEAD, so a UI file reverted only in the working tree can slip past the local check; CI still catches it. `gh pr create --base X` still diffs against `origin/HEAD` locally, as the tier check does.

## PR body check (NFX-85)

The local gate now asks the CI question too, before the PR opens: does the PR body hold a `Review-Gate:` line for HEAD's tree?

```
gh pr create ──► review check (mark, branch, findings, tests) ──► body check ──► allow
                                                                   │ no line, stale hash, unreadable body
                                                                   └──► block, print the attest lines to paste
```

- It runs after the review check, for every create in the command, in the folder that create runs in. Outside a repo there is nothing to judge, as before.
- Where it reads the body: `--body`, `-b`, `--body=`, `-bTEXT`, `--body-file`, `-F`, `--body-file=` (relative to the create's folder), and the `body` field of a create-PR MCP tool. A body file wins over `--body`, as in gh; among flags of one kind the last wins. The value of another flag (`--title '-bx'`) is skipped. The plain `check` entry takes `--body-file F` for an MCP tool's body; the agy adapter writes the tool's `body` (or `Body`) argument there.
- The line must name HEAD's tree, and the review mark must be for that tree. A mark on uncommitted changes does not cover HEAD: commit them, then attest.
- A heredoc inside `--body "$(cat <<'EOF' ... EOF)"` works: the gate reads the literal text, and the hash is literal. Any other body built at run time (`--body "$BODY"`, `-F "$F"`, `$ARGS`) blocks unless its literal text already holds the line.
- It blocks: no body, `--fill` (and `-f`, `--fill-first`, `--fill-verbose`) without a body, `--web`, `--editor` or `--recover` (even with a body: it can change after the hook runs), `--body-file -` (stdin), a missing body file, shell code the parser cannot read next to any create (`eval "$X"`, `bash -c "$X"`, a pipe into a shell), since it may hide another create, an argument built at run time outside a flag's value (`--body '<line>' $EXTRA`), a body file that is not a regular file, a line inside a sentence, and a line whose hash is not HEAD's tree. CI also accepts the line in the last commit message; the local gate reads only the body, so `--fill` is not enough here.
- The block message prints the exact lines for HEAD. An untracked body file in the repo does not hide them: the PR only needs HEAD reviewed, so the message adds that `attest` itself wants a clean tree. When there are no lines for HEAD, it prints why instead (for example, "commit or clean first").
- CRLF line ends count as line ends. An unknown program next to a readable create (`"$EDITOR" notes.txt; gh pr create -b ...`) gets the review check, and only the readable create's body is judged.
- `attest` now needs a clean tree: the working tree must equal HEAD (CI compares `HEAD^{tree}` only), and the mark must be for that tree. Otherwise it exits 2 with "commit or clean first" and the HEAD tree. Untracked files that `.gitignore` does not cover count.
- The pre-push hook is unchanged: a push has no PR body.
- Clustered shorthands are read as gh reads them (`-db TEXT` is `-d -b TEXT`); a cluster with a letter the parser does not know blocks. A body file the same command also names (`cat > b.md <<EOF ... gh pr create -F b.md`) blocks, because the hook reads it before the command runs: write it in a separate call. An unknown program (`$R`) counts as explained only one for one by readable creates.
- Not read, so blocked: `--body-file - <<EOF` (stdin). Not seen: an unquoted `$T` that splits into more flags.
- Limits: the hash is HEAD's tree at the time of the create. A push gh makes afterwards, or a create that names another head branch (`--head`, an MCP tool's `head`), is not compared. CI is still the real check.
- Hermes (unattended runs) gets this only if it runs the Claude PreToolUse hook or the plain `check` entry before it opens a PR; git hooks alone never see a PR body. I have not confirmed which one hermes uses.

## Attestation: how CI knows a review happened

Review marks live in the git dir and are never committed, so CI cannot see them. Instead:

```
review-loop ──► mark ──► review-gate.py attest ──► "Review-Gate: <tree>" ──► PR body
                                                                              │
CI: git rev-parse HEAD^{tree} == hash in the line? ◄──────────────────────────┘
```

1. Finish the code and run the review loop. It records the mark.
2. Commit everything, then run `python3 -B claude/hooks/review-gate.py attest`. It prints the `Review-Gate:` line (plus a `Review-Tier:` line when the mark has a tier) and exits 0 only when the working tree equals HEAD and a clean mark (or a recorded skip) covers it. Otherwise it exits 2 and prints nothing on stdout.
3. Paste the lines into the PR body, each on its own line. The local gate blocks `gh pr create` without them (PR body check above). For CI, a commit trailer on the last commit works too.
4. Any later change to the tree (a new commit, an amended file) changes the hash. Run the review again, run `attest` again, edit the body. The one exception is updating the PR from its base (below).

**Updating a PR from its base (NFX-302).** `gh pr update-branch` or `git merge origin/main` changes the tree without changing what the PR does. After that, `attest` carries the mark to the new tree with no new review, but only when all of these hold:

```
--mark: records base (ref) and base_mb (its merge base with HEAD), fixed at review time
reviewed commit C ──► merge of base ──► … ──► HEAD
attest: every first-parent commit after C is a two-parent merge
        ├─ second parent is on the recorded base; base_mb is still under the base, C and the new merge base
        ├─ merge tree == `git merge-tree --write-tree p1 p2` (clean: no conflict resolution, no edit of its own)
        ├─ hash of the base_mb..C diff == hash of the new merge base..HEAD diff (the PR diff is unchanged)
        └─ the trusted check passes on HEAD's tree (a valid `run-check --stamp` counts)
      ──► marker: tree=HEAD tree, head, carried_from, reviewed_tree ──► print the lines as usual
```

- C is the mark's `head` (recorded by `--mark` when the working tree equals HEAD). For an older mark without it, C is the newest first-parent commit with the marked tree.
- The base is fixed when the review is recorded: the default branch (`git_refs.default_ref`), or `--mark --base <branch>` for a PR on another base (a stacked PR). `attest` takes no options, so the branch cannot pick a friendlier base after the review. A mark made before NFX-302 records no base and never carries. Nothing is fetched: after `gh pr update-branch`, run `git pull` (and `git fetch` if needed) so the merge and the base are both local.
- Anything else falls back to "run the review loop": a commit of my own after the review, a merge from any branch other than the recorded base, a base rewritten under the PR or after the merge, a conflict resolution, a merge with an extra edit, a clean merge where main changed lines right next to the PR's change (the PR diff differs), git older than 2.38, or a shallow history that hides C. A failed check or any refusal leaves the marker as it was.
- The hash is `pr_diff_hash`: git's own `diff-tree` bytes in a pinned format, minus hunk positions and text files' blob ids. I dropped `git patch-id` (design A named it) because review found five ways it skips part of a diff: git config, blank context lines, gitlinks, entries after a binary, and text after a NUL.
- A skip mark never carries (no review ran), and neither does a mark with open findings or on another branch.
- A `/via check` pass for the reviewed tree moves with the mark (`carried_from` in `via-check-ok`). A Via skip does not: it was my call for one tree.
- Only `attest` carries. The PR create hook and the pre-push hook judge the marker as before. CI sees a normal `Review-Gate:` line for the new tree plus the `Review-Carried:` line (below), so I still edit the PR body with all the new lines.
- The carry trusts the local base ref and the `--mark --base` branch. Moving `refs/remotes/origin/<base>` by hand, or naming a branch that is not the PR's real base, lets other code ride along locally. `--base` is only for PRs on another base; leaving it out there is the same mistake (the mark records the default branch, because the review loop never passes `--base`). `--mark` prints the base it recorded, and refuses the PR's own branch. CI rechecks both against the PR's real base (NFX-324, below).

**CI recheck of a carried mark (NFX-324).** A carried mark makes `attest` print one more line:

```
Review-Gate: <HEAD tree>
Review-Carried: <HEAD tree> reviewed: <commit C, the commit the review ran on>

CI: verify-carry --tree HEAD^{tree} --base refs/remotes/origin/<the PR's current base>
    for each Review-Carried line naming HEAD's tree:
      C in the clone? ── no ──► fail ("needs fetch-depth: 0")
      walk HEAD's first parents back to C (at most 500):
        every commit after C has two parents ── no ──► fail
        each second parent is already on the PR's base ── no ──► fail
      C not found ──► fail
    no such line ──► checked as an uncarried PR (as before)
```

- C is the first reviewed commit, kept over later carries (`reviewed_head` in the marker), so CI checks the whole chain. A mark carried before NFX-324 has no `reviewed_head`: `attest` prints no `Review-Carried:` line and says so on stderr; run the review loop again to get one.
- The line names HEAD's tree, so a line left in the body from an earlier carry (code pushed and reviewed again since) is ignored instead of failing. A `Review-Carried:` line CI cannot read fails.
- CI uses the base GitHub reports now, so a PR whose base was changed after `attest` is checked against the new one.
- CI checks only where the merges came from. The clean-merge, same-diff and check-command rules ran in `attest`, and the trusted check runs on HEAD in CI anyway.
- The step runs after the attestation and before the PR's code runs. A base gate without `verify-carry` (the PR that adds it) gives a warning and no recheck. The step requires `Carry check passed.` as the gate's last line.
- Limit: the PR body is written by the author, so deleting the `Review-Carried:` line skips the recheck, just as typing a `Review-Gate:` line skips the review. The recheck catches a wrong `--base` or a stale local ref when `attest`'s output is pasted whole; it does not stop a deliberate edit. CI never passes a carried line it cannot verify. A hand-moved local ref stays like editing the marker locally (forging), but CI now catches what it lets in.
- Not covered: the stale-workflow trap (PAP-90), where CI runs main's new check command with the PR's old workflow. The PR fails until it is updated, and then this carry covers the update.

Line formats:

- `Review-Gate: <40 or 64 hex chars>`
- `Review-Gate: <hash> skipped: <reason>` for a recorded skip. The reason is one line.
- `Review-Carried: <tree> reviewed: <commit>` after a carry-over (NFX-324, see above). A skip never carries, so it never has one.

- `Review-Tier: <0-3> (<reasons>)` on its own line after it, from `--mark --tier N --reasons "..."`. The review loop passes the tier that `tier.py` picked. It tells a reader how deep the review was. `verify-attestation` ignores it; `verify-tier` checks it (see CI tier check).
- `Review-Tier: <0-3> (<reasons>) override: computed <N>, <reason>` when the tier is below what `tier.py` computes and `--tier-override "<reason>"` was given.

`--mark --tier N` runs `tier.py` (from `skills/review-loop/scripts/`, next to the hook's folder, so the same path works in the repo, in `~/.claude` and in a project `.claude`) on the diff and refuses a `N` below the computed tier, naming it. The computed tier uses the diff only; Jira labels can only raise a tier in the review loop, so the gate's number can be lower than the loop's. A `--tier` at or above it passes. `--tier-override "<reason>"` records a lower tier on purpose; use it only when the user approves, as with `--skip`. The gate runs `tier.py` without `--synced` (NFX-216), so project files byte-equal to their NousFX source (on NousFX's default branch, or, for `.githooks/pre-push`, the text sync renders from it, NFX-261) count in full here and in CI (which has no NousFX checkout to compare with); the review loop sizes its review with `--synced` and records the difference as `--tier-override "synced: N files byte-equal to NousFX"`, a reason Cesar approved once for all sync PRs. A missing, failing or slow `tier.py` counts as Tier 2, with a note on stderr, so only Tier 0 or 1 needs an override then. A skip has no tier and runs nothing. A mark without `--tier` records no tier and runs nothing, so its PR body has no `Review-Tier:` line; that gap is visible to a reader but the gate does not refuse it, because older callers of `--mark` pass no tier. Old marks without a tier still attest.

This is a guardrail against a mistaken or lazy agent, not against someone editing the marker file: the override reason is self-asserted, like a skip reason. CI recomputes the tier (CI tier check above) but cannot check the reason.

`verify-attestation --tree HASH --text-file FILE [--text-file FILE]` is what CI runs. The line must start its own line. A mention inside a sentence does not count.

### What it does and does not guarantee

- It is an honor-system claim, not proof of a review.
- It proves one thing: the claim was written for exactly this code. Change the code and the claim goes stale.
- It does not prove the review ran. Anyone who can edit the PR body can type a line with the right hash.
- It does not prove the review was good, or that findings were fixed beyond the mark's count.
- A skip passes. The log shows the reason so a human can see it.
- The gate script comes from the base branch, so a PR cannot weaken the check on itself. A change to the gate takes effect only after it merges.
- Locally, sync makes the honor system harder to fake, not impossible (NFX-101). Deny rules keep Claude's file tools off the marker, the pass stamp, the proof stamp, the stamp key and the branch-name exception (`claude-review-ok`, `claude-review-check-pass`, `claude-proof-pass`, `claude-testfail-pass`, `claude-review-stamp-key`, `claude-branch-ok`, in any git dir). Ask rules make `--skip`, `--tier-override` and `--allow-branch` prompt you, even in auto or bypass mode. Block and usage messages no longer print a ready-made waiver command (`--skip`, `--tier-override`, `--allow-branch`). Known limits: the ask rules match command text, so `python3 -c`, a copy of the gate, `eval`, a variable holding the flag, quotes inside it or a glob for the path get past them, and the stamp key is same-user 0600, so a signature on the marker would prove nothing. The control is CI plus branch protection (on this repo, `main` requires `check`, admins included, since 2026-11-08).
- Real enforcement needs a human reviewer or a trusted runner that does the review. Branch protection plus this check only makes skipping visible. The check command (above) adds one real proof: the tests ran and passed on this tree.
