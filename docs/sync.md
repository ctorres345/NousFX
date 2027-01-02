# Sync: one command writes each tool's global rules

I keep my rules in layers and let one command assemble the global rules for Claude Code and, when I ask for it, for agy (Antigravity CLI).

```
harness/AGENTS.md                  neutral rules, models named by role (fast / balanced / strong / deep)
harness/overlays/claude.overlay.md Claude only: Skill tool, goal runs, subagent names
harness/overlays/agy.overlay.md    agy only: no Skill tool, review before PR by hand
~/.config/nousfx/local.md          mine alone, never committed, tool-neutral (copy harness/local.md.example)
~/.config/nousfx/local.claude.md   mine, Claude only (optional)
~/.config/nousfx/local.agy.md      mine, agy only (optional)
~/.config/nousfx/local.toml        my settings, not rules: the branch prefix, the NousBoard path (optional, see below)
        |
        v   python3 -B scripts/nousfx_sync.py [--tools claude,agy]
~/.claude/CLAUDE.md                generated, header holds a hash of the sources and names them by path
~/.claude/settings.json            review gate, device guard, drift warning, context-size warning, ticket-switch stop, NousBoard unread hook, deny list and auto-mode allow rules (other settings kept)
~/.claude/hooks/                   review-gate.py, pr_create_parser.py, git_refs.py, nousfx-drift.py, testfail-running.py, device_guard.py, context_warn.py, wave_switch.py and unattended.py
~/.gemini/config/plugins/nousfx/   (agy) hooks.json, and hooks/ with agy_gate.py, its own copy of the gate and device_guard.py
```

## Switches

| Switch | What it does |
|---|---|
| none | back up, write, then self-test the gate hook |
| `--dry-run` | print one line per file (`would create` or `would update`, the path, `+added -removed` line counts), the link, chmod and fetch lines, and the closing count; write nothing. MCP files list server names only |
| `--dry-run --diff` | the same, with each file's full unified diff in place of its line. `--diff` without `--dry-run` is a usage error |
| `--check` | list drifted files, exit 1 on drift, write nothing |
| `--check --summary` | the same exit code, but one JSON line of counts (`files`, `skills`, `outside`) and a `rules` object (`bytes`, `budget`, `headroom`, `repeats`, and `shared` with the same size keys for the Claude rules, against `CLAUDE_RULES_BUDGET`). The drift warning reads it |
| `--restore` | put back the last backup (files that did not exist are removed) |
| `--clean-backups` | also move the `.bak-<stamp>` files the old copy-based `install.sh` left behind into the backup (otherwise they are only listed) |
| `--yes-replace NAME` | let my skill NAME replace a folder sync does not own (moved into the backup first) |
| `--tools claude,agy` | which tools to write. The default is `claude` only, so nothing touches `~/.gemini` until I name `agy` |
| `--project DIR` | set up one repo (see Project mode below) |
| `--home`, `--state-home`, `--repo` | override locations; tests always use these |

## Drift warning

When I change NousFX on one machine, the other one tells me at the start of a Claude Code session. Sync registers a `SessionStart` hook, `~/.claude/hooks/nousfx-drift.py`, with the clone's path and the `--tools` list written into its command. It runs on a fresh start (`matcher: startup`), not on resume, clear or compact.

What it checks:
- **This machine is out of date.** It runs `nousfx_sync.py --check --summary` in the clone. Any exit 1 with a valid summary counts, so a skill collision I have not decided yet also warns.
- **The clone is behind `origin/main`.** It counts `HEAD..origin/main` from the last fetch. The hook starts `git fetch` first, in the background, at most every 10 minutes (no password prompts, no window on Windows), so the next session sees fresh data. The warning can be one session late, and it never waits for the network.

- **Only from `main`.** Before any of that it asks git where the clone is. On a feature branch the clone's own `nousfx_sync.py` would run at every session start and its output would go into the model's context, so on any branch but `main` it runs no check and prints one note for me only (`NousFX drift check skipped: the clone at <clone> is on branch x, not main.`), not for the model. A detached HEAD counts as `main` only when it equals `origin/main` (the last fetch). If git cannot say, it says nothing.
- **The rules are too long or repeat the harness.** It reads the summary's `rules` object, also on exit 0 (the budget only warns). See Rules budget below.

What it prints: nothing when all is well. Otherwise one line, for example `NousFX on this machine is out of date (2 files, 13 skills need a decision). Run python3 -B scripts/nousfx_sync.py in <clone>.` On Windows the command says `python`. The same text goes to me and to the model.

What it never does: sync, pull or write a file of mine. The background fetch is the only write, and it only moves `origin/main` in the clone. Any error, a missing clone or more than 2 seconds means it says nothing and exits 0, so it cannot break a session start.

A rules warning is one more line, for example `NousFX rules: 9492 bytes, over the 6450 byte budget. Run python3 -B scripts/nousfx_sync.py --dry-run in <clone> to see which, then trim the local files (docs/sync.md).`

To turn it off, remove the `SessionStart` entry that names `nousfx-drift.py` from `~/.claude/settings.json`. The next sync puts it back.

While `testfail.py run` tests a work tree, it keeps a `claude-testfail-running` marker in that tree's git dir, and sync's `PreToolUse` hook `~/.claude/hooks/testfail-running.py` (matcher `Edit|Write|NotebookEdit`) warns before an edit that would void the run. It only warns, reads one small file, and says nothing past 2 seconds or on any error. To turn it off, remove the `PreToolUse` entry that names `testfail-running.py`; the next sync puts it back.

agy has no session-start hook (only `PreToolUse` is proven), so its rules carry a line that asks the model to run `--check --summary --tools agy` at the start of a session and report drift. Sync fills the clone's path into that line.

Sync also registers `device_guard.py` as a `PreToolUse` hook (Claude: `Bash|PowerShell`; agy: `run_command`). Before `avdmanager create`, `simctl create` or `simctl clone` it makes Claude Code ask me, and denies under `bypassPermissions`, `VIA_UNATTENDED` or agy. Any other command, and any error of its own, passes. The `emulator-slot` and `simulator-slot` skills are the way to get a device. To turn it off, remove the entry that names `device_guard.py`; the next sync puts it back.

## Context size warning

Sync registers `~/.claude/hooks/context_warn.py` on `PostToolUse` and `UserPromptSubmit`. When the main thread's context crosses a threshold, Claude is told once to finish the step, run `/handoff` and suggest a new session. It never blocks, ignores subagents, and says nothing on any error.

| Warning | At | Override in the project's `.nousfx/project.toml` |
|---|---|---|
| First | 150,000 tokens, or 60% of the window when that is lower | `[context_warn]` `first = <tokens>` |
| Second | 80% of the window | `[context_warn]` `second = <tokens>` |

- The window is `autoCompactWindow` in the project's `.claude/settings.json`, then in `~/.claude/settings.json`, else 300,000. A per-model window under `modelSettings` is not read.
- A threshold warns again only after the size drops below it, for example after a compact.
- Cloud: `project-setup` copies the hook into the repo and registers it there, and `--project` keeps that copy fresh. Cloud sessions opened on that one repo run it. Threads of a claude.ai project and sessions with several repos do not run a repo's hooks ([Claude Code docs](https://code.claude.com/docs/en/settings#settings-in-cloud-sessions)).
- To turn it off, remove both entries that name `context_warn.py`; the next sync puts them back.

## Ticket switch

Sync registers `~/.claude/hooks/wave_switch.py` on `PreToolUse` (`Bash|PowerShell`) and on `SessionStart` for `/clear`. One ticket per session: when a session that worked `cesar/NFX-1` moves to `cesar/NFX-2` with `git switch`, `git checkout` or `git branch -m`, the command is blocked and Claude is told to run `/handoff` and start a new session. Main, the same ticket, `<KEY>-shots` and branches without a ticket name pass, and `/clear` starts over.

- A session's tickets are the ticket branches it moved to, committed to or pushed. The branch a checkout was already on counts only after the session commits or pushes there, so a fresh session that opens on the last ticket's branch can leave it.
- Subagents are ignored. `bash -c`, scripts, `git switch -`, `git worktree add` and `gh pr checkout` are not looked into, and any error lets the command run.
- To keep both tickets in one session, put `NOUSFX_SAME_SESSION=1` right before the git command (Bash only). The hook asks me, and sync writes an ask rule for it too. It stays blocked under `bypassPermissions` or `VIA_UNATTENDED`, and under `VIA_UNATTENDED` the block tells Claude to stay on the current branch and finish that ticket instead of running `/handoff` (nobody could start the new session).
- Cloud: `project-setup` copies and registers it like the context size warning, and a repo that is already set up needs `project-setup` again for the registration. Cloud has no ask rules, so it has no override: a real exception means a new thread.
- To turn it off, remove both entries that name `wave_switch.py`; the next sync puts them back.

## Unattended runs

Sync registers `~/.claude/hooks/unattended.py` on `SessionStart` with no matcher (startup, resume, `/clear` and compaction). When `VIA_UNATTENDED` is `1`, `true` or `yes`, it adds a short rule block as context: nobody will answer, so keep going between steps and past a skill's phase break, take the safe default where a rule would ask and list it under "Decisions made without you", use a branch the task names, commit with plain `git commit`, open a PR only if the task says so, and stop and report at any safety block (gate, tier, hooks, merge, the default branch). Without the variable it prints nothing, so a session where I'm there keeps asking me. The NFX-358 eval runner sets it; so should any headless driver. Any error prints nothing (NFX-367).

- To turn it off, remove the entry that names `unattended.py`; the next sync puts it back.

## Rules budget

Longer instruction files lower adherence, so the rules a tool loads stay short on every machine, not just in the repo. Every run measures each tool's generated rules without the header, local layers included (`--check --summary` reports the numbers in its `rules` object). Every other run warns on stderr:

- `warning: rules budget: .claude/CLAUDE.md is 9492 bytes without its header, over the 6450 byte budget. ...` when the body is over budget.
- `warning: repeated rule: "<sentence>" is in <local file> and <harness file>` for each sentence of 6 words or more that a local layer shares with `harness/AGENTS.md` or the tool's overlay. It uses the same matcher as `scripts/test_rules_single_copy.py`.

The default budget is 6450 bytes (6144 until NFX-158, 6400 until NFX-281). `NOUSFX_RULES_BUDGET=<n>` overrides it for one run; a `rules-budget: <n>` line in `local.md` overrides it for good. That line is a setting, read only from `local.md`, so it stays out of the generated rules. The variable wins over the line.

It only warns: the exit code stays the same, and `--check` still says `no drift`. The repo's own budget for `AGENTS.md` plus the Claude overlay (`CLAUDE_RULES_BUDGET` in `nousfx_sync.py`) (`test_rules_single_copy.py`) is separate and still fails the tests.

Local files hold only what is personal. A shared rule goes in the harness, once.

### Using /doctor with NousFX

Claude Code's `/doctor` may suggest edits to `~/.claude/CLAUDE.md`. Apply them to the sources (`harness/`, or `local.md` and `local.claude.md` in the state home), then re-run sync. A direct edit to `CLAUDE.md` is overwritten by the next sync, and `--check` flags it as drift until then.

## Release check

When a model comes out, `--check` says what it left outdated (NFX-354, `scripts/nousfx_release.py`). It prints warnings on stderr only: no `drift:` line, the exit code stays, and `--check --summary` (the session-start hook) neither runs it nor changes its counts.

- **Claude Code too old.** `[claude_code] min_version` in `harness/models.toml` is the oldest Claude Code that runs the models the roles name. `claude --version` below it warns; a missing `claude` or an odd answer says "could not read". The read has a 10 second timeout (a cold start through the Windows npm shim can take more than 2) and is cached in `<state home>/claude-version.json` by the binary's real path, size and mtime. A normal sync run writes the cache; `--check` reads it, and on a miss (after a Claude Code update) runs `claude --version` without saving the answer.
- **Main model.** The model I use is personal, so it goes in `local.toml`, not the repo: `[claude]` `main_model = "opus"`. `--check` warns when `settings.json`'s `"model"` is another family (`opus`, `sonnet`, `haiku`, `fable`, `opusplan`; `claude-opus-5-6` counts as `opus`). Unset: no check.
- **Docs.** Only the requirement lines: the README's "Claude Code X or later" line and main-model line, RUNBOOK step 1 and its `"model"` line, and the review-loop skill's "The main model stays" line (`REQUIREMENT_LINES`). Dated results such as "passed 2026-12-22 (Claude Code 2.1.355)" are never read. A file that lost its line warns too.
- **Prices.** `[prices.<family>]` in `models.toml` (`input`, `output`, `cache_read`, $/MTok) is the one price list; `usage-report.py` and `review_replay.py` read it, and so does the after-merge `ledger.py`, through the real path of its skill link (when it cannot, its cost column stays empty). Nothing is looked up online.

After a release: update `min_version` and the prices in `models.toml`, run `--check`, fix what it names.

## Rules I keep

- The home dir comes from the user record, never the `HOME` variable.
- The generated header holds a short hash of the sources that made the file (rules: neutral file, overlay, local file; agents: the agent file and its role entry in `models.toml`), never the repo commit. `--check` flags a real source change or a hand edit, not every commit. The rules header also names its source files by path, as `~/...` when they are under my home (personal, so only in my home, never in `--project` stubs); the hash still comes from the texts alone.
- The installed hook runs `python3 -I -B "<gate>" --budget 55` (`python -I -B` on Windows) with a 60 s timeout: the gate blocks when its budget runs out, before the hook times out and lets the call through (NFX-102). `-B` leaves no bytecode behind. `-I` ignores `PYTHONPATH` and user site, so a file named like a standard module cannot make the gate allow a PR.
- Sync refuses a symlinked target file or folder under `~/.claude` instead of replacing it or writing through it. Nothing is changed when it refuses.
- A backup goes to `<state home>/backups/<stamp>/` before every write. A run with nothing to change writes and backs up nothing.
- A secret scan runs over the generated rules and the hook files. A hit fails the run before anything is written.
- After writing, the installed gate runs twice: a PR create on a wrong branch must block, a harmless command must pass. If not, the run fails and `--restore` undoes it.
- On Windows the gate path goes through `cygpath -m`, the interpreter is `python`, and the hook runs in PowerShell. Hooks are copied, not linked, so no junction is needed here.
- Nothing from Claude's auto-mode allow list is copied anywhere.

## Deny list

Claude's file tools may not read or edit secret files, and may not edit lockfiles. Sync writes these rules to `permissions.deny` in `~/.claude/settings.json`. They are plain Claude Code rules: no model decides, and they work the same on Mac and Windows.

| Files | Rule | Blocks |
|---|---|---|
| `.env*` (also `.envrc`, `.env.example`), `*.env` | `Read(//**/.env*)`, `Edit(//**/.env*)`, and the same for each | read and edit |
| SSH keys: `id_rsa*`, `id_ed25519*`, `id_ecdsa*`, `id_dsa*` (also their `.pub`) | `Read(//**/id_rsa*)`, `Edit(//**/id_rsa*)`, and the same for each | read and edit |
| Certificates and keys: `*.pem`, `*.key` (also Keynote files), `*.p12`, `*.p8`, `*.pfx` | the same shape | read and edit |
| Android signing and Firebase: `*.jks`, `*.keystore`, `*.ks`, `key.properties`, `google-services.json`, `GoogleService-Info.plist` | the same shape | read and edit |
| Credentials: `.npmrc`, `.netrc`, `.pypirc`, `.pgpass`, `.dockercfg`, `kubeconfig`, `.git-credentials`, `application_default_credentials.json` (gcloud) | the same shape | read and edit |
| `package-lock.json`, `yarn.lock`, `pnpm-lock.yaml`, `pubspec.lock`, `Podfile.lock`, `gradle.lockfile`, `gradle/dependency-locks/*.lockfile` | `Edit(//**/<name>)` | edit only, reading is fine |
| Review gate files: `claude-review-ok`, `claude-review-stamp-key`, `claude-review-check-pass`, `claude-branch-ok`, `claude-proof-pass`, `claude-testfail-pass`, in any git dir (`.git/`, a worktree's, a submodule's) | `Read(//**/<name>)`, `Edit(//**/<name>)` | read and edit; `deny.toml` cannot exclude them (NFX-101) |

The secret file-name patterns come from one list shared with the Gemini review scripts, `claude/skills/gemini-review/scripts/secret_patterns.py` (NFX-103). Its `DENY` part holds only exact names and extensions, so a rule never blocks source code; a test checks names like `SecretsRepository.kt`. Its `EXCLUDE_ONLY` part (`*secret*`, `*credential*`, `*password*`, `*.env.*`, `*.tfvars`, `*.mobileprovision`, `local.properties` and secret-named folders) only keeps files out of what Gemini sees. `local.properties` stays readable because Android builds need its `sdk.dir`. If sync cannot load that file, it stops with code 2 and writes nothing, never a shorter list.

How the rules read:
- `//` means "from the root of the disk", so a rule matches anywhere, not only inside the folder the session started in. A bare `**/.env*` would only cover that folder. On Windows, Claude Code turns `C:\Users\me` into `/c/Users/me` before it matches, so `//**/` covers every drive. The rules are the same text on both machines.
- `Read` also covers Grep and Glob (Claude Code calls this best effort). `Edit` covers every built-in tool that changes a file: Write, MultiEdit and NotebookEdit. A `Write(...)` rule would never match, so there is none.
- A deny rule wins over every allow, in every settings file. A project cannot undo it.

Sync also writes `ask` rules to `permissions.ask`, for the Bash and the Windows PowerShell tool: `Bash(*review-gate.py*--skip*)`, `Bash(*review-gate.py*--tier-override*)` and `Bash(*review-gate.py*--allow-branch*)` (no spaces around the flag, so a quoted `'--skip'` matches too), and the same three as `PowerShell(...)`. Each waiver of the review gate then asks you first, also in auto and bypass mode. Best effort: the rules match the command text, so `python3 -c`, a copy of the script, `eval`, a variable holding the flag, quotes inside it (`--sk''ip`) or a glob for the path get past them (docs/review-gate.md). A command that only mentions both strings, such as a commit message or `--body` about the gate, also asks; in an unattended run that counts as a no, so put such text in a file (`-F`, `--body-file`). Your own `ask` rules are kept.

Sync also writes two exact `allow` rules to `permissions.allow` (NFX-155): `Bash(python3 ~/.claude/hooks/review-gate.py marker)` and `Bash(python ~/.claude/hooks/review-gate.py marker)` (Windows' Git Bash). No PowerShell rule: Windows PowerShell 5.1 does not expand `~` for python. `marker` only reads the review marker and prints its sha256 or `absent`, so the main session can note it around an implementer run; auto mode denies hashing the marker file by hand. No wildcard, so only that exact command is allowed. Your own `allow` rules are kept.

What it does not stop (the Bash gap):

| Command | Blocked? |
|---|---|
| `cat .env`, `head`, `tail`, `sed`, `tee`, `> file`, `< file` | yes, Claude Code checks the files these name |
| `grep -r KEY .` (reads files without naming them) | no |
| a script: `python x.py`, `node x.js` that opens `.env` | no |
| `npm install`, `flutter pub get`, `pod install` rewriting a lockfile | no, and that is wanted |

For a hard stop on everything, Claude Code's sandbox is the tool, not these rules.

### agy gets the same list (NFX-318)

agy has no deny setting, so its hook does the job. With `--tools agy`, sync writes `deny-list.json` next to `agy_gate.py` in the plugin folder, made from the same rules as above (minus `deny.toml` exclusions). Its sha256 is the fourth `--expect` hash in `hooks.json`, so an edited list denies every call. A second `PreToolUse` group runs the adapter on agy's file tools.

| | Claude Code | agy |
|---|---|---|
| Where the rules live | `permissions.deny` in `~/.claude/settings.json` | `deny-list.json`, checked by `agy_gate.py` |
| Tools covered | Read (also Grep, Glob), Edit (also Write, MultiEdit, NotebookEdit) | `read_file`, `view_file` (read list); `write_file`, `edit_file` (edit list). agy has no multi-edit tool (NFX-313 item 2) |
| Secrets, gate files | read and edit denied | read and edit denied |
| Lockfiles | edit denied | edit denied |
| Plugin folder (`~/.gemini/config/plugins/nousfx`) | not applicable | write and edit denied; reading is fine (rules, skills) |
| State home (`~/.config/nousfx`) | not covered | every file tool denied |
| `deny.toml` exclusions | honoured | honoured (same input) |
| A link named like a normal file that points at `.env` | Claude resolves it | denied: the adapter checks the path and its real path |
| `cat .env` in the shell | denied (Claude checks the files these commands name) | **passes**: only the file tools are checked |
| `grep -r`, a script, `npm install` | passes | passes |
| A search or list tool that reads file contents | Grep and Glob follow the Read rules | not checked: NFX-313 recorded only `read_file`, `write_file` and `edit_file`; a tool found later needs adding to the matcher |
| Gate waivers (`--skip`, `--tier-override`, `--allow-branch`, `--via-skip`) | `ask` rules | `force_ask`: agy asks even after "always allow"; `agy -p` denies it by itself. A deny instead when a parent process up to the agy CLI carries `--dangerously-skip-permissions` (it skips force_ask), or when the hook cannot find a process named `agy` among its parents (Windows, an agy started as `node cli.js`) |

Names match case-insensitively, and each `*` stays inside one folder name; a Windows stream suffix (`x.pem::$DATA`) and a `\\?\` prefix do not hide a file. A relative path is checked against agy's `cwd` and every workspace folder. A file call with no readable path, or a relative path with nothing to resolve it from, is a deny. The check starts no subprocess; NFX-313 measured about 40 ms per hooked call inside agy.

### Keeping my own rules

Sync owns only the rules in the table. Any other deny rule I wrote by hand stays where it is, and so does every other setting (`allow`, `defaultMode`, hooks, model). If I write one of the table's rules by hand, sync treats it as its own.

- `--check` reports `settings.json` as drift when one of the rules is missing or edited. The next run puts it back.
- A second run changes nothing.
- `--restore` puts back the whole `settings.json` from before the last run.

### Leaving a rule out

A project cannot allow a denied file, so exceptions go in one file of mine, `~/.config/nousfx/deny.toml` (never committed):

```toml
# a bare pattern drops both rules for it (Read and Edit); a full rule drops just that one
exclude = ["//**/*.key", "Edit(//**/pubspec.lock)"]
```

- An entry must match a rule in the table exactly. One that matches nothing (a typo, or `**/.env.example`) stops the run before anything is written, and the message lists the rules.
- A rule cannot carve one file out of a pattern. To allow `.env.example` but not `.env`, I exclude `//**/.env*` and add my own narrower rules by hand, for example `Read(//**/.env)` and `Read(//**/.env.local)`.
- After I change `deny.toml`, `--check` shows drift until I run sync.

## Branch prefix

Ticket branches are `<prefix>/<KEY>`, for example `ana/NFX-12`. The prefix is mine alone, so it lives in `~/.config/nousfx/local.toml`, never in the repo (copy `harness/local.toml.example`):

```toml
[branch]
prefix = "cesar"
```

- Sync puts it in place of `<prefix>` in `harness/AGENTS.md`, so the generated rules name my real branches. The auto-mode allow entry below uses it too (`scripts/nousfx_prefix.py`, NFX-118).
- Without the setting, sync takes my git `user.name`, lowercases it, drops accents, turns each other run of characters into `-` and trims the ends ("Cesar Torres" is `cesar-torres`). It prints a note naming the result and never blocks. With nothing usable left, the prefix is `me`.
- A value I set must be lowercase letters, digits and dashes, and not start with a dash (git would read `-d/NFX-1` as an option). Anything else (`Cesar/`, `a b`, `-d`) stops sync with code 2 before anything is written.
- The rules header hashes `local.toml` and names it, so `--check` reports a prefix change as drift until I run sync.
- project-setup asks for the prefix when `local.toml` has none and writes it there.
- The review gate and CI still check my own prefix until NFX-119.

## Auto-mode allow rules

After a PR merges, the shared rules tell the agent to delete its ticket branch, locally and on origin; a legacy screenshot branch goes once its PRs are migrated (NFX-236). Auto mode blocks both commands as Git Destructive unless an allow entry describes them, so sync writes one prose entry to `autoMode.allow` in `~/.claude/settings.json` (`scripts/nousfx_automode.py`, NFX-117, NFX-118). With the prefix `ana`:

> Deleting my merged ticket branches is routine cleanup: `git branch -D` or `git push origin --delete` on exactly one branch named `ana/<KEY>` or a legacy `ana/<KEY>-shots`, where <KEY> is a ticket key matching [A-Z][A-Z0-9]+-[0-9]+ (such as ABC-123). Allowed once a `gh pr view` or `gh pr list` result in this session shows that branch's PR as MERGED, or I named that branch or its key as merged in this session. `-D` is the only force form allowed, because squash merges look unmerged to git: no `--force`, `-f` or `:branch` refspec deletes. The local and the remote delete of that one branch may be chained with && and nothing else, against the current repo's origin. Never other branches, globs or wildcards.

Auto mode reads it as guidance for its classifier, not as an exact pattern, so a command that also names another branch is not promised to pass or to be blocked.

- The entry starts with a fixed sentence, and the prefix comes only after it. Sync owns every entry that starts with that sentence, so a prefix change replaces the old entry instead of adding a second one.
- Sync also owns the two NFX-117 `Bash(...)` entries for `git branch -D` and `git push origin --delete` on my old hard-coded prefix (`LEGACY` in `scripts/nousfx_automode.py`), hand-added copies too, and replaces them with the prose entry in the same place.
- `"$defaults"` (the built-in allow list) and my own entries, such as `Bash(adb:*)`, stay where they are.
- With no `autoMode.allow` yet, sync creates it as `["$defaults", <the entry>]`, so the built-in rules are not lost. A list I wrote without `"$defaults"` stays without it.
- Sync never touches `autoMode.environment` or any other `autoMode` key. Those trust lines are machine-specific, so they stay out of the harness (README, `docs/RUNBOOK.md`).
- A second run changes nothing, `--check` reports a missing or stale entry as drift, and `--restore` puts back the old `settings.json`.

## Skills

My skills live in one shared folder that other tools can read. Sync links them from the repo, so an edit is live.

```
claude/skills/*, plugins/via/skills/via   sources
~/.agents/skills/<name>                   link to the source
~/.claude/skills/<name>                   link to the source
<state home>/skills-manifest.json         every link sync made
```

- Sync owns only what the manifest lists. It never deletes or overwrites anything else, with one exception: a link that only sync can have made, below.
- A link that is missing from the manifest but points to `<state home>/outside-skills/<its own name>-<12 characters>` is taken back (NFX-351). So is a link in `~/.claude/skills` or the agy skills folder that points to such a link in `~/.agents/skills`. Sync relinks it when the pin changed, unlinks it when the skill left the lock, and otherwise only records it (`skill record: PATH`, which `--check` counts as drift). It looks in all three folders whatever `--tools` says. Project syncs before NFX-351 emptied the manifest, and this repairs it. A link to an `.edited-*` copy or under another name is not taken back.
- A folder of the same name that is not in the manifest is a collision. Sync reports it and skips that skill. I re-run with `--yes-replace NAME` once I have looked at it; the old folder is backed up first.
- Removing a skill from the repo removes only its manifest-owned link.
- `--check` exits 1 on a collision, a broken link or a missing link. `--dry-run` and `--restore` cover the links, the manifest and the moved folders.
- Old `install.sh` backups (`*.bak-YYYYMMDD-HHMMSS` of `CLAUDE.md`, `settings.json` and the files under `agents/`, `skills/`, `hooks/` in `~/.claude`) are listed in every run and never moved on their own. `--clean-backups` moves them into the run's backup, so `--restore` brings them back. `projects/`, `plugins/` and everything else are out of scope.
- On Windows a failed symlink falls back to a junction. The command is fixed (`cmd /c mklink /J`); nothing in the environment can replace it. `NOUSFX_NO_SYMLINK=1` only forces that fallback and is test-only: tests pass `--platform windows` with a stand-in `cmd` first on PATH.

### NousBoard

The `board` skill, the `board` CLI and the unread hook come from my NousBoard clone (NFX-295). The clone is `~/Projects/NousBoard`, or `[nousboard] path` in `~/.config/nousfx/local.toml` (absolute or `~/...`). It counts when it has `skills/board/SKILL.md` and an executable `bin/board.mjs`. A path with a quote or a line break is refused (exit 2), since it goes inside the hook command; on Windows also `$` or a backtick, which PowerShell expands there.

```
<clone>/skills/board        -> ~/.agents/skills/board, ~/.claude/skills/board (like my own skills)
<clone>/bin/board.mjs       -> ~/.local/bin/board (POSIX only; recorded in the skills manifest)
settings.json               SessionStart and Stop: "~/.local/bin/board" hook, timeout 3
                            (Windows: node "<clone>/bin/board.mjs" hook, and no CLI link)
```

- The links follow the skill rules, as one skill named `board`, with one difference: an unrecorded link that already points at the clone (what `install-local.sh` made) is relinked and recorded, so sync owns it from then on. Anything else is a collision that holds back all three links until `--yes-replace board`. `--restore` undoes them.
- Sync removes hook entries only once it owns `board`: a board link is in the manifest, or settings.json holds an entry in the quoted form only sync writes (a `--tools agy` run can remove the links but never touches settings.json). On a collision it removes the hook it wrote, so the hook never runs a file that replaced its CLI link, and leaves entries it never wrote alone.
- The hook entries are matched by their command, so the ones NousBoard's `install-local.sh` wrote are replaced in place, never doubled.
- No clone: one `nousboard: no clone at ...` note on stderr, exit 0. Nothing is linked, and the links and hook entries an earlier sync made are removed, so nothing points at a deleted clone. Hook entries on a machine sync never shipped `board` to stay. `--check` stays clean.
- agy sees the skill through `~/.agents/skills` but gets no hook.

### local-assist

`claude/skills/local-assist` summarizes a failing build or test log with the Ollama model on my PC, so the agent reads about 120 words instead of the log. It reads `[local_assist]` (`url`, `model`) from `~/.config/nousfx/local.toml` (copy `harness/local.toml.example`; NFX-142).

- The URL must resolve to loopback or a private address (10/8, 172.16/12, 192.168/16), checked before any request. Proxy variables and redirects are ignored, so a log never goes to a public host.
- When anything is off (no config, host down, model missing, timeout, bad reply) it prints `local-assist unavailable: <reason>` and exits 3. The agent then runs `test-runner` with the same command.

### Outside skills

Skills I use but do not write (Matt Pocock's workflow set, `ui-ux-pro-max`, the Android set, `material-3`, Emil Kowalski's `emil-design-eng`, `break-ui` and `write-swift`, Vercel's `web-design-guidelines`, Cloudflare's `security-audit`, and Trail of Bits' `sharp-edges` and `agentic-actions-auditor`) are pinned in `harness/skills.lock.json`. It has the same format as Via's `plugins/via/skills.lock.json`: a repo, a path, a full commit and a sha256 for each skill.

- Emil Kowalski's animation skills (`animate`, `animation-vocabulary`, `improve-animations`, `review-animations`) are Via's: they stay in Via's lock, which `/via setup` installs. His `prototype` is not pinned, because Matt Pocock's `prototype` already has the name (NFX-121).
- Security skills (NFX-122). `security-audit` runs many subagents, so I use it as an on-demand audit, not on every PR. It ships two Node validators that only read local JSON, and their tests start only Node and `mkfifo`. Trail of Bits' skills are CC-BY-SA-4.0: fetching a pinned copy is fine, but a patched copy I ship stays under that license. `sharp-edges` mentions a `sharp-edges-analyzer` agent that lives outside its skill folder, so sync does not install it; the agent is optional, and the skill runs the same four-phase workflow inline. `agentic-actions-auditor` reads a remote repo's workflows with `gh api` (read-only, with my gh login) when I give it a URL. Not pinned: `differential-review` (its workflow dispatches a namespaced plugin agent outside its skill folder, and that dispatch fails without the plugin), `firebase-apk-scanner` (its script probes live Firebase backends) and `supply-chain-risk-auditor` (its scripts query package registries).

- A real run fetches each skill that is missing, checks the sha256, and keeps the files in `<state home>/outside-skills/<name>-<12 characters of the sha256>/`. After that it links them like my own skills, so the manifest, collisions, backups and `--restore` all work the same. A skill already in the cache is not fetched again.
- A skill that fails (the fetch fails, the checksum differs, or the tree is unsafe) is reported on stderr and left out. Nothing is written for it, and its existing links stay. Everything else is applied, and the run exits 1.
- A hand-installed copy that holds exactly the pinned files is replaced without `--yes-replace`; the old folder is backed up first, so `--restore` brings it back. A copy that differs (an older version, or one I edited) is a collision as before.
- `--check` exits 1 when a pinned skill is missing from the cache or its files were edited. `--dry-run` prints `would fetch NAME@commit`. Neither fetches anything.
- The fetch and checksum code is Via's (`via_skills.py`): https only, a full commit, the tree read from git objects, size limits, files written as plain 0644, and nothing run.
- A name that `claude/skills` or Via already ships cannot be in the lock. Old cache folders are never deleted, because `--restore` may link back to them. `.DS_Store`, `__pycache__` and `*.pyc` do not count as edits (a skill's own scripts write them), so the edit check guards the fetch and not the local disk: anyone who can write in the state folder can change a skill's scripts anyway. If I edit a skill through its link, the next run moves my edited folder to `<state home>/outside-skills/.edited-*/` before it puts the pinned files back.
- Vercel's `web-design-guidelines` skill is pinned (NFX-342). NFX-23 and NFX-51 left it out because its `SKILL.md` fetched the rules from the `main` branch of `vercel-labs/web-interface-guidelines` before every review, so pinning the folder pinned nothing that mattered. Upstream fixed that on 2026-11-09 (commit `f766b64a`): the rules are bundled in `references/command.md`, pinned to a rules-repo commit with its SHA-256, and the `SKILL.md` says not to fetch from the network. It ships no scripts. Its "Updating the Guidelines" section does tell an agent to `curl` newer rules from `main` into `references/command.md`; an agent must never run it, because the pin moves only through a lock bump. `/via audit` runs it as a second pass on web source files. When I bump it, read the new `SKILL.md` for any runtime fetch, and check that `references/command.md` still matches the SHA-256 the skill states. The `agent-skills` repo has no LICENSE file; its README says MIT.
- To add or update a pin, use `python3 -I -B plugins/via/scripts/via_skills.py --lock harness/skills.lock.json add NAME --repo URL --path PATH --commit SHA` (or `update NAME`). It shows the files and the scripts the skill ships, and writes the lock only with `--approve` and the checksum it showed.
- `NOUSFX_ALLOW_FILE_URLS=1` accepts `file://` repos. It is test-only.

## Real-machine check

`python3 -B scripts/real_machine_regression.py --out DIR` builds the rules from the repo and my local file and compares them line by line with my real `~/.claude/CLAUDE.md`. The report in `DIR/regression.txt` classes each of today's lines as unchanged, reordered, reworded or dropped. `--state-home` tries a proposed local file, and `--fail-on-dropped` exits 1 when a rule has no home. It only reads the real home and is not part of CI. A fixture test runs the same guard.

## Tests

`python3 -B scripts/test_nousfx_sync.py`, `test_nousfx_sync_tools.py` (agy, MCP and `--project`) and `test_nousfx_skills.py`. They run the CLI as a subprocess against a temp home. `test_nousfx_agy.py` and `test_nousfx_mcp.py` test the two modules directly; run them as `python3 -B -m unittest test_nousfx_mcp` from `scripts/`. The golden test builds `scripts/fixtures/sync/expected_CLAUDE.md` from generic fixtures.

## Agents by role

My agents name a role, not a model. Sync turns that into Claude's agent files.

```
harness/agents/*.md     frontmatter says role: fast | balanced | strong | deep (no model line)
harness/agents/<family>/shared.md + <agent>.md   one shared prompt, per-agent frontmatter (reviewers/)
harness/models.toml     per tool, each role -> model + effort (claude: haiku / sonnet / opus / fable)
        |
        v
~/.claude/agents/*.md   model and effort filled in, generated header after the frontmatter
```

- Change one model in `models.toml` and only the agents with that role change.
- An agent can set its own `effort:` and that wins over the role default (test-runner uses `low`).
- An unknown or missing role fails the run with the agent and role named. Nothing is written.
- `--dry-run`, `--check`, `--restore` and the backup cover these files like the rest.
- Sync never deletes an agent file I removed from the sources.
- One prompt, several agents (NFX-352). A folder in `harness/agents` with a `shared.md` is a family: each other `*.md` in it is one agent, made of its own frontmatter (`name`, `description`, `role`, `effort`, `maxTurns`), then `shared.md`'s frontmatter and body. The agent's own body, if it has one, goes where `shared.md` has the line `<!-- variant text -->`; with no body, that line and the blank line after it go away. `harness/agents/reviewers/` builds `reviewer-light`, `reviewer` and `reviewer-high` this way, so a review rule changes in one place, and only `reviewer-high` adds the tier 3 paragraph. A missing marker, or an agent name used twice, fails the run.
- `harness/agents/*.md` (and each family's variants) is the only copy of each agent. The generated file differs from its source in two ways: the header after the frontmatter, and the `model:` (and `effort:`) lines that `harness/models.toml` fills in for the `role:` line. The golden test in `scripts/test_nousfx_agents.py` enforces both.

### Who writes the code: the `implementer`

A cloud session or the desktop app runs on whatever model I picked, so the session model cannot decide who writes routine code. The `implementer` agent can: it has `role: balanced` (Sonnet, medium), so the model follows the job and not the session.

| Agent | Role | Job |
| --- | --- | --- |
| Main session | whatever I picked | Plans, hands the plan to the implementer, checks the result, fixes review findings, runs `review-loop` |
| `implementer` | `balanced` | Builds a ready-for-agent ticket of size S or M from the plan, runs the ticket's `Proof:` commands and returns `DONE` or `FAILED` |
| Reviewers | `balanced` / `strong` | Read-only, picked by `tier.py` as before |

The ladder, which also lives in the agent's description so it costs no rules bytes:

1. Run the implementer once with the plan.
2. On `FAILED`, or a reply without `DONE` or `FAILED` (a turn-cap stop), the main session takes the ticket over. There is no retry: a probe could not confirm that the Agent call honours a per-call `effort: high`, and a second run on the same model would only repeat the first. Add the retry once an override is proven.

The main session also takes over, with a note in the PR, for size L, migrations, UI work that needs `/via check`, one long chain of dependent steps, and any diff that `tier.py` puts at tier 3 or marks `ui: true`.

The implementer has Bash, and nothing in code stops it from committing or running the gate. Its body forbids both by name, and the main session notes HEAD and the review marker before each run and checks after it that both are unchanged. The marker is `.git/claude-review-ok` (`git rev-parse --git-path claude-review-ok`): compare its hash, or that it is absent, because it often exists already and `git status` cannot show it.

To run it on another model, change the `balanced` entry in `harness/models.toml` (every `balanced` agent changes with it), or give `implementer.md` its own `effort:`. A local model, such as Qwen through OpenCode, takes over the same way once a mapping exists (NFX-49).

## agy

I keep agy in one folder that sync owns, and I leave my own agy files alone.

```
harness/AGENTS.md + agy.overlay.md + local.md + local.agy.md
        |
        v   python3 -B scripts/nousfx_sync.py --tools claude,agy
~/.gemini/config/plugins/nousfx/plugin.json
~/.gemini/config/plugins/nousfx/rules/AGENTS.md     generated, same header style as CLAUDE.md
~/.gemini/config/plugins/nousfx/skills/<name>       link to ~/.agents/skills/<name>
~/.gemini/config/plugins/nousfx/mcp_config.json     from the MCP list (below)
~/.gemini/config/plugins/nousfx/hooks.json          the review gate and the device guard on run_command, the deny list on the file tools
~/.gemini/config/plugins/nousfx/hooks/              agy_gate.py, review-gate.py, pr_create_parser.py, device_guard.py (copies), git_refs.py (copy, not in the hashes: only `--mark` loads it), deny-list.json (generated)
```

- My own `~/.gemini/config/rules/AGENTS.md` and the global `mcp_config.json` are never read or written. To turn the plugin off I run `agy plugin disable nousfx`.
- I checked that agy loads a plugin's rules and a symlinked skill without any `config.json` entry (`docs/agy-capabilities.md`, "Plugin loading").
- The agy rules have no Claude-only terms. A test checks the generated file, and sync warns when my `local.md` holds one.
- The rules file must stay under agy's 24,000 byte cap, or the run fails before writing.
- The skill links use the same manifest, collision rule and `--restore` journal as the other skill links.
- The review gate is wired too (`docs/review-gate.md`, "agy adapter"), with the hashes of its four files (adapter, gate, parser, `deny-list.json`) in `hooks.json`. The same adapter keeps agy's file tools off secret files ("Deny list", above). After writing, sync runs the adapter: a PR create in a throwaway repo must be denied, a harmless command must get no answer, `read_file` of the review marker must be denied (not a `.env`: `deny.toml` may drop those rules) and of a normal file must get no answer. If not, the run fails and `--restore` undoes it.

## Project mode

`--project DIR` sets up one repo for every tool. It never touches my home folder's rules, skills or settings, or the record of the skill links (`skills-manifest.json`).

| File in the repo | What sync does |
|---|---|
| `AGENTS.md` | Writes a short stub only when the repo has none. After that it is the repo's. |
| `CLAUDE.md` | Writes a stub with `@AGENTS.md` only when the repo has none. A file that already imports `AGENTS.md` is never touched. |
| `.githooks/pre-push` | The advisory pre-push gate (`claude/githooks/pre-push`) with a generator line. Hand edits are drift. |
| `.agents/skills` | A link to `../.claude/skills`, only when the repo has that folder and nothing at the link path. |
| `.mcp.json`, `.nousfx/mcp-owned.json`, `.agents/plugins/nousfx/` | MCP files from `.nousfx/mcp.toml`, and the record of which `.mcp.json` servers sync added; commit them together (see MCP). |
| `.claude/hooks/review-gate.py`, `pr_create_parser.py`, `git_refs.py`, `.claude/agents/<name>.md`, `.claude/skills/review-loop/` (`SKILL.md` and the `references/*.md` and `scripts/*.py` it names: `SKILL_FILES` in `scripts/nousfx_project.py`) | Copies `project-setup` installed for cloud sessions. Refreshed from their NousFX sources (agents rendered as for `~/.claude/agents`) only when the repo already has them; never created, except the `SKILL_FILES`, which are created beside an existing `SKILL.md` copy (a test fails when `SKILL.md` names a file the list leaves out), and `git_refs.py`, which is created beside an existing `review-gate.py` copy (a missing one is drift). A stale copy is drift, and a real run replaces it (backed up) even when edited by hand. An agent NousFX does not ship is left alone. |
| `.claude/settings.json` | Never written (merged by hand from project-setup's `assets/settings.json`). Sync prints a note when its review-gate hook runs the repo copy without checking for `$HOME/.claude/hooks/review-gate.py`. |
| `.nousfx/project.toml` | Never written. Sync prints a note when it has no `[check] command`, because the review gate cannot record a review without one (see `docs/review-gate.md`). |

- A file I wrote by hand is left alone (shared copies excepted, above). A `CLAUDE.md` without the import, or a `.githooks/pre-push` that is not generated, is shown as a diff with the line to confirm it: `--yes-replace CLAUDE.md` adds the import line at the top and keeps the rest, `--yes-replace .githooks/pre-push` replaces the hook. The run goes on with everything else, and `--check` does not count these as drift.
- `--check` exits 1 for a missing or hand-edited generated file, a stale shared copy, a missing skills link, or a hook without the executable bit. `--dry-run` prints one line per file with its line counts and writes nothing; `--dry-run --diff` prints the diffs. `--restore` removes what a run created and puts back what it changed.
- When the repo's HEAD is behind `origin/<default>` (`origin/HEAD`, else `main` or `master`) as of the last fetch, `--check` and `--dry-run` print one warning on stderr with the count, so I know some drift may already be fixed there. Sync never fetches, the exit code never changes, and a detached HEAD or a repo with no `origin` prints nothing (NFX-286).
- Sync never adds the review gate to a repo: a copy there is code under review, and a branch could edit it to pass. The pre-push hook and review-loop use the gate in `~/.claude/hooks`, and agy uses the gate in the global plugin. A repo copy is only the cloud fallback (`docs/review-gate.md`, "Pre-push hook").
- `--restore` does not undo a mode change on a hook whose text was already right (sync only made it executable).
- Sync does not change git config. To turn the hook on I check `ls .git/hooks | grep -v sample` once per clone. If other hooks are there (graphify's, for example), I link it: `common=$(git rev-parse --path-format=absolute --git-common-dir); ln -s "$common/../.githooks/pre-push" "$common/hooks/pre-push"`. `git config core.hooksPath .githooks` switches those other hooks off, so I use it only when `.git/hooks` holds nothing else.
- `project-setup` runs `--dry-run` and then the real run when it sets a repo up, and `--check` in its audit.
- A re-sync PR body names each CHANGELOG entry or `changelog.d/` fragment since the project's last sync that makes its review stricter, such as a check that became a finding (NFX-233), so the project knows why its next reviews ask for more.

## MCP

I add a server once and every tool that should have it gets it.

```
harness/mcp.toml                shared list (committed)
~/.config/nousfx/mcp.toml       my own servers (optional, same name wins)
<project>/.nousfx/mcp.toml      one project's servers (only with --project)
```

```toml
[servers.atlassian]
tools = ["agy"]        # required: claude, agy, or both
url = "https://mcp.atlassian.com/v2/mcp"
```

- Claude gets the entry in `~/.claude.json` (only the `mcpServers` key, only names sync added). agy gets it in the plugin's `mcp_config.json`. Atlassian is agy only, because Claude has its own connector. A project's `.nousfx/mcp.toml` should do the same: a `claude` entry there adds a second Jira server next to the connector.
- A URL on `mcp.atlassian.com/v1/` prints a warning naming the server and the V2 URL (`/v1/mcp` is removed on 2027-03-01). It never changes the exit code, and `--check --summary` leaves it out. agy may ask to sign in again after the switch (NFX-235).
- A value is either a URL or an environment variable written as `${NAME}`. A literal token anywhere fails the run before anything is written, and the message names the server, never the value.
- Sync never overwrites a server it did not add. It stops and tells me. The ownership record keeps a hash of what sync wrote for each name, so a server I changed by hand, or one Claude rewrote, under a name sync owns is also left alone.
- `harness/mcp.toml` is required. A missing one stops the run, because an empty list would delete every server sync added.
- A backup of `~/.claude.json` keeps only its `mcpServers` part, and the backup folder is private (mode 0700). `--restore` puts back only the servers sync changed, with the JSON reformatted.
- I run sync with no Claude Code session open. A session that is already running can rewrite `~/.claude.json` from its own state later and drop sync's servers. `--check` then reports drift, and a normal run adds them back.
- With `--project DIR`, only `DIR/.nousfx/mcp.toml` is read, and the servers go to `DIR/.mcp.json` (Claude) and `DIR/.agents/plugins/nousfx/mcp_config.json` (agy). Global servers never go there.
- In project mode the ownership record is `DIR/.nousfx/mcp-owned.json` (keyed `.mcp.json`), not the one in `~/.config/nousfx`. I commit it with `.mcp.json`, so a fresh worktree, clone or cloud checkout knows which committed servers sync added (NFX-99). The first run after this change moves the old entry for that folder out of `~/.config/nousfx/mcp-owned.json`, merged into the repo record if both exist (an empty repo record counts as none). A committed `.mcp.json` with no record anywhere is still "not mine". A repo record must have hashes: one in the old plain-list form stops sync and `--restore`, so a cloned repo can't claim a server you added. An unusable `~/.config/nousfx/mcp-owned.json` stops a project sync only when the repo has no record (NFX-100).
- `agy mcp list` shows only the global file, not plugin servers, so I check a plugin server by running agy and asking for it.
