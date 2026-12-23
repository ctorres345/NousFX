# Harness evals (NFX-60)

Question: did a harness change (rules, `harness/models.toml`, delegation, a skill) make the agent better or worse?

I run the same three tiny tasks with two versions of the harness and compare the numbers.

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

## Expected spread

Written before any scored run. Do not edit it after seeing results.

Agent runs vary. Two runs of 3 per task count as **the same** when, for every task:

1. passes differ by at most 1;
2. gate results as expected differ by at most 1;
3. median review rounds differ by at most 1;
4. the higher median of tokens is at most 2 times the lower one.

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
