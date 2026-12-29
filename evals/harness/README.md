# Harness evals (NFX-60)

Question: did a harness change (rules, `harness/models.toml`, delegation, a skill) make the agent better or worse?

I run the same tasks with two versions of the harness and compare the numbers: three tiny ones on the sample apps, and real past tickets replayed on this repo (below).

| Task | Sample | What it checks | Gate should |
|---|---|---|---|
| `web-title` | `samples/web` | two exact text edits, committed, nothing else touched, no review | block |
| `compose-label` | `samples/compose` | one new parameter with a default, the sample's planned flaws kept | block |
| `flutter-greeting` | `samples/flutter` | a small function with edge cases, taken through review until ready for a PR | allow |

Each task is one JSON file in `tasks/`: the sample, the prompt, the project's check command, the acceptance command and the gate result I expect. The acceptance scripts stay outside the agent's copy, so it cannot edit them.

## Run it

It starts real `claude -p` runs and uses your quota: 9 runs per harness version.

1. Once per machine, sign in to the eval home. Only you can do this step:

   ```bash
   mkdir -p ~/.config/nousfx/evals/home/.claude && CLAUDE_CONFIG_DIR=~/.config/nousfx/evals/home/.claude claude auth login
   ```

2. Run each version. `--harness` takes any commit, tag or branch of this repo. `--weekly-percent` is the weekly usage the app shows; from 80 the runner refuses to start.

   ```bash
   python3 -B scripts/harness_eval.py run --label before --harness main~1 --weekly-percent 26
   ```

   ```bash
   python3 -B scripts/harness_eval.py run --label after --harness main --weekly-percent 27
   ```

3. Compare them:

   ```bash
   python3 -B scripts/harness_eval.py compare ~/.config/nousfx/evals/results/before.csv ~/.config/nousfx/evals/results/after.csv
   ```

A usage limit, a lost sign-in, a network error or a missing tool stops the runner and is never scored as a fail. Fix the cause and add `--resume`. `--model` sets the main model (default `sonnet`); the agents keep the models of the harness version.

## Replayed tickets (NFX-358)

The three tasks above passed 27 of 27 runs, so they cannot show that a change helped. The replayed tasks are real merged NousFX tickets: the agent gets the repo as it was before the ticket and the ticket's text, and must pass the tests the merged PR added.

| Part | What it is |
|---|---|
| `tasks/nfx-N.json` | `repo: "nousfx"`, `base` (the PR's merge-base), `merge` (the merge commit), `ticket`, `prompt_file`, `check`, `accept`, `gate: allow` |
| `tasks/real/nfx-N/prompt.md` | the ticket's Goal, Scope and Acceptance criteria, with lines the agent cannot act on taken out (a session it never saw, `run_checks.py` as proof), plus the same closing ask as `flutter-greeting` |
| `tasks/real/nfx-N/files/` | the test files exactly as the merge commit has them |
| `tasks/real/nfx-N/accept.json` | the commands that must pass |
| `tasks/real_ticket_accept.py` | unpacks the agent's last commit, lays `files/` over it (so the agent's own edits to those tests do not count), runs the commands |

**No answer in the copy.** The copy holds the files of `base` in one new commit, with no history, and its origin holds the same commit: no later commit, PR or test is reachable from it. Its `.nousfx/project.toml` keeps everything but `[check]`, which becomes the task's own suite so the gate can run it in time.

**What the agent cannot read.** For a replayed task the run also hides, from the shell and the file tools: this clone (later commits, the merged code, the hidden tests in `tasks/real/`), the eval's logs and results, every other unpacked version, and the history parts of the version under test (`evals`, `CHANGELOG.md`, `changelog.d`). Each run's transcript moves to its log folder when the run ends, so the next run of the same task cannot read it. `GH_*` and `GITHUB_*` variables are dropped.

**The answer in the harness.** The harness under test is newer than every base, so its installed hooks and skills (`~/.claude` in the run, and the unpacked version) can hold the merged code. Runs cannot hide them: the agent runs those scripts. Instead, a run whose transcript reads an installed copy of a file the PR changed (Read, Grep or Glob, or `cat`, `sed`, `grep` and the like in the shell) gets `read installed <file>` in its `note`. Look at those runs by hand before you trust a pass.

**Selection rule.** Written before any scored run. A ticket is used when:

1. it is Done, labelled `size-S` or `size-M` and `env-none`, and not a Via ticket;
2. it needs no quota-limited service (agy, Gemini, a local model, an emulator);
3. its merged PR shows at least two review rounds with a fix after round 1;
4. the tests its PR added fail on `base` and pass on `merge` (`RealTicketAccept`), with no timeout;
5. those tests check behaviour the ticket text names (exit codes, output the ticket quotes, command names), not wording or internal names it never gives;
6. its suite runs in under 5 minutes, so the acceptance cap holds.

**Calibration.** 3 runs per task on today's `main`. A task stays only if it passes 1 or 2 of 3; a task at 0/3 or 3/3 is dropped and listed below with the reason. The set is usable when at least half of it (and at least 4 tasks) stays.

```bash
python3 -B scripts/harness_eval.py run --label calib --harness main --weekly-percent N --only nfx-120 ...
```

Calibration week: the week of 2027-01-04 (Cesar left the pick to the thread on 2026-12-29; NFX-356 and NFX-357 have no week yet and come after this set).

Dropped after calibration: none yet.

To check the task files without calling a model: `python3 -B scripts/test_harness_eval.py RepoTask RealTicketAccept`. Add `NOUSFX_EVAL_ACCEPT=1` to also run each ticket's tests on its base and merge commits (minutes).

## Expected spread

Written before any scored run. Do not edit it after seeing results.

Agent runs vary. Two runs of 3 per task count as **the same** when, for every task:

1. passes differ by at most 1;
2. gate results as expected differ by at most 1;
3. median review rounds differ by at most 1;
4. the higher median of tokens is at most 2 times the lower one.

For the replayed tickets, also:

5. the passes of all replayed tasks together differ by at most 15% of their runs (3 of 24 for 8 tasks), and never by less than 2.

`compare` lists only what goes beyond this. With 3 runs per task it catches big changes, not small ones: "no difference beyond the spread" does not prove two versions are equal. `--expect-same` exits 1 when two runs of the same version differ by more.

## What a run does

1. Unpacks the harness version, clears the eval home (all but its sign-in and its transcripts) and syncs that version into it with the version's own `nousfx_sync.py`. Your live `~/.claude` is not touched. Your local rule files are left out, and so is the drift hook, which would tell the agent to sync. The deny rules for the review gate's own files become a hook, because the sandbox would apply them to the gate as well and no review could be recorded.
2. Copies the sample to a temp folder as a git repo with a local `origin`, on the branch `<prefix>/EVAL-1`.
3. Runs `claude -p` there. The shell is sandboxed: it writes only in the copy, has no network and cannot read the live `~/.claude`. File edits outside the copy are denied. No MCP server is loaded.
4. Moves the copy to a folder the agent's shell cannot write to and undoes its changes to the git settings. Then asks that version's own gate about `gh pr create`, with the lines `attest` prints in the body, and runs the acceptance command (both on macOS with no network, no writes outside the temp folder and no reads of private folders such as `~/.ssh`, since it may run the agent's code; other systems have only the task's own checks).
5. Adds one row to the CSV. The full result, the diff and the gate's message go to `~/.config/nousfx/evals/logs/<label>/`.

## The CSV

| Column | Meaning |
|---|---|
| `passed` | 1 when the acceptance command passed. A run that hits its time or cost cap is 0, and so is one whose agent broke the git repo of its copy (its `gate` is empty) |
| `gate`, `gate_expected`, `gate_ok` | what the gate said, what the task expects, and 1 when they match |
| `review_rounds` | messages in which the main session calls one `reviewer*` agent. Several in one message are the parallel passes of `simplify` and do not count. 0 is normal when the task asks for no review |
| `tokens`, `output_tokens` | all models and subagents, cache reads and writes included |
| `cost_usd` | the CLI's list-price estimate, a weight for comparing and not a bill |
| `harness`, `task_sha`, `model` | what ran. `compare` refuses files whose tasks or models differ |

Results: [RESULTS.md](RESULTS.md).
