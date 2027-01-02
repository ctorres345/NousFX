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

The three tasks above passed 27 of 27 runs, so they cannot show that a change helped. The replayed tasks are real merged tickets of an app: the agent gets the app's repo as it was before the ticket and the ticket's text, and must pass the tests the merged PR added.

They come from Yuyay (web: Vite, React, vitest), not from NousFX. A NousFX ticket changed the harness itself, so the harness under test would hold its merged answer, and putting the old files back breaks today's skills (tried and dropped on 2026-12-29).

| Part | What it is |
|---|---|
| `tasks/yuy-N.json` | `repo: "yuyay"`, `base` (the PR's merge-base), `merge` (the merge commit), `ticket`, `prompt_file`, `setup`, `check`, `accept`, `gate: any` |
| `tasks/real/yuy-N/prompt.md` | the ticket's text from Jira, plus "Interface notes" written from the hidden tests, and the same closing ask as `flutter-greeting` |
| `tasks/real/yuy-N/files/` | the test files exactly as the merge commit has them |
| `tasks/real/yuy-N/accept.json` | the commands that must pass, and `link`: what to link in from the copy (`node_modules`). First the PR's own tests, then what the ticket asks every PR to pass: lint, the whole test suite, the type check and both builds. The size budgets of `npm run build` are left out (they moved with later commits), and so is `panelPerf.test.tsx` (it times renders, rule 6). Added on 2027-01-01, after 25 of 25 runs passed with the PR's tests alone |
| `tasks/real_ticket_accept.py` | unpacks the agent's last commit, lays `files/` over it (so the agent's own edits to those tests do not count), links `node_modules`, runs the commands |

**The app's clone.** The runner reads `base` and `merge` from a local clone with full history: the folder named in `~/.config/nousfx/evals/repos.json` (`{"yuyay": "~/Projects/Yuyay"}`), else a folder beside this repo with the same name in any case (`~/Projects/Yuyay`). The agent never sees it.

**No answer in the copy.** The copy holds the files of `base`, without the app's own `.claude` and `.agents` (agents and skills of that time would stand in for the harness under test), in one new commit, with no history, and its origin holds the same commit: no later commit, PR or test is reachable from it. Its `.nousfx/project.toml` keeps everything but `[check]`, which becomes the task's own check. `setup` (`npm ci`) runs in the copy before the agent starts, outside its sandbox (which has no network); a setup that fails or changes a tracked file stops the run.

**What the agent cannot read.** For a replayed task the run hides, from the shell and the file tools: the app's clone, this clone (the hidden tests in `tasks/real/`), the folders that hold those two clones (other clones and worktrees sit beside them), the eval's logs and results, every other unpacked harness version, and the parts of the version under test that hold tests or history (`evals`, `CHANGELOG.md`, `changelog.d`, `.git`). Each run's transcript moves to its log folder when the run ends, so the next run of the same task cannot read it. `GH_*` and `GITHUB_*` variables are dropped. Replayed tasks run one at a time whatever `-j` says: several tickets build on each other's merges, and a run beside another could read its copy and hidden tests.

**Selection rule.** Written before any scored run (rewritten on 2026-12-29 for app tickets, still before any). A ticket is used when:

1. it is Done, `env-none`, `size-S` or `size-M` or no size label (the security audit tickets have none), and in an app repo whose answer cannot be in the harness (not NousFX), with no Via ticket;
2. it needs no quota-limited service (agy, Gemini, a local model, an emulator);
3. its merged PR's body records at least two review rounds, with a fix after round 1 (the PR body is the record: the commits are often squashed into one);
4. the tests its PR added fail on `base` and pass on `merge` (`RealTicketAccept`), with no timeout;
5. every string, name, key and exit code its added tests check is in the prompt: the ticket text, or the "Interface notes" section. A ticket whose tests contradict its own text is dropped;
6. its tests do not time the code (a test with a millisecond limit passes or fails with the machine's load);
7. its tests run in under 5 minutes, so the acceptance cap holds.

Screened: 12 Yuyay tickets passed rule 4. Not used: YUY-295 (rule 6: render-time limits of 8 ms and 2.5 ms), YUY-288 and YUY-290 (rule 1: size-XS), YUY-293 (a spare, not needed for 8: its added test is one changed line). Used: YUY-252, 253, 254, 263, 265, 286, 289, 292.

**Calibration.** 5 runs per task on today's `main` (Cesar chose 5 over 3 on 2026-12-29: at about half passes, 3 runs cannot tell two versions apart). A task stays only if it passes 1 to 4 of 5; a task at 0/5 or 5/5 is dropped and listed below with the reason. The set is usable when at least half of it (and at least 4 tasks) stays.

```bash
python3 -B scripts/harness_eval.py run --label calib --harness main --weekly-percent N --runs 5 \
  --only yuy-252 yuy-253 yuy-254 yuy-263 yuy-265 yuy-286 yuy-289 yuy-292
```

Calibration week: the week of 2027-01-04 (Cesar left the pick to the thread on 2026-12-29; NFX-356 and NFX-357 have no week yet and come after this set).

Calibration with the PR's tests alone (2027-01-01, harness 6684f7163): YUY-252, 253, 254, 263 and 292 each passed 5 of 5. Scoring was then made stricter (see `accept.json` above), so those runs do not count; calibration starts again with it.

The calibration run picks the tasks, so it is not reused as a baseline: a comparison runs `main` again next to the change.

Known limits of the set: all 8 come from one repo and one month, five touch the vault's save path and three share `remote.test.ts`, so they count for less than 8 independent tasks. YUY-254's ticket names `savedRef`, which its base already replaced with the save queue; its interface notes say so. YUY-289's tests score only its two small parts, so it may pass 5 of 5 and be dropped.

To check the task files without calling a model: `python3 -B scripts/test_harness_eval.py RepoTask RealTicketAccept`. Add `NOUSFX_EVAL_ACCEPT=1` to also run each ticket's tests on its base and merge commits (about 2 minutes; `npm ci` needs the network).

**No harness.** `--harness none` runs the same tasks with an empty eval home: Claude Code with none of NousFX's rules, skills, agents or hooks, and so no gate (its `gate` is empty). The sandbox and deny rules of the run still apply. Compare it with a run of a version to see what the harness adds, in passes and in tokens, cost and time (Cesar asked for it on 2027-01-02). A run with no harness also keeps every subagent on the run's own model (`CLAUDE_CODE_SUBAGENT_MODEL` with `CLAUDE_CODE_SUBAGENT_MODEL_FORCE=1` in the run's settings): the first free Haiku runs asked Fable to review, and Fable was most of their cost, so they compared Haiku with the harness against Haiku plus Fable.

## Expected spread

Written before any scored run. Do not edit it after seeing results.

Agent runs vary. Two runs of 3 per task (5 for replayed tickets) count as **the same** when, for every task:

1. passes differ by at most 1;
2. gate results as expected differ by at most 1;
3. median review rounds differ by at most 1;
4. the higher median of tokens is at most 2 times the lower one.

For the replayed tickets, rule 1 is replaced: they are kept near half passes on purpose, so one task's passes swing by chance. Instead:

5. the passes of all replayed tasks together differ by at most 25% of their runs (10 of 40 for 8 tasks at 5 runs), and never by less than 2.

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
| `gate`, `gate_expected`, `gate_ok` | what the gate said, what the task expects, and 1 when they match. Replayed tickets expect `any` (always 1): their changes touch screens, and the gate then wants a Via check, which the sandbox cannot run, so the gate result would measure the sandbox (step 1 of calibration, 2027-01-01) |
| `review_rounds` | messages in which the main session calls one `reviewer*` agent. Several in one message are the parallel passes of `simplify` and do not count. 0 is normal when the task asks for no review |
| `tokens`, `output_tokens` | all models and subagents, cache reads and writes included |
| `cost_usd` | the CLI's list-price estimate, a weight for comparing and not a bill |
| `harness`, `task_sha`, `model` | what ran. `compare` refuses files whose tasks or models differ |

Results: [RESULTS.md](RESULTS.md).
