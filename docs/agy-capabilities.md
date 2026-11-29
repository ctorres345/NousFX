# agy capabilities: what I confirmed by running it

I checked agy 1.5.0 on my Mac before writing any adapter. Each fact is marked **ran** (I saw it happen) or **docs** (only in agy's own docs, not run). Claude Code is the reference column. OpenCode is not covered: I decided on 2026-11-05 to do agy and Claude first, so NFX-35's OpenCode half is still open.

Sources: agy's built-in docs in `~/.gemini/antigravity-cli/builtin/skills/agy-customizations/` (`SKILL.md` and `docs/`), the plugin guide in `builtin/skills/plugin/`, `agy --help`, `agy changelog`, and test runs in a throwaway project (a `.agents/` folder in a temp git repo, never my real `~/.gemini`).

## Summary

| Area | Claude Code | agy | Evidence |
|---|---|---|---|
| Global rules | `~/.claude/CLAUDE.md` | `~/.gemini/config/rules/AGENTS.md` (also `GEMINI.md` or `AGENTS.md` in any folder up to the repo root) | **ran** for the global file (agy quoted its first heading); the `GEMINI.md`/`AGENTS.md` walk-up is **docs** |
| Skills folder | `~/.claude/skills/*` | **not** `~/.agents/skills`. Either declared in `skills.json`, or placed in `~/.gemini/config/skills/<name>/` (see below) | **ran**: 3 skills in `~/.agents/skills`, agy saw none. The `config/skills/` folder is **docs** only |
| Follows symlinked skills | yes | yes | **ran** |
| Claude-only skill fields (`disable-model-invocation`, `argument-hint`) | used | accepted, no warning, skill loads | **ran** |
| Hooks | `settings.json` PreToolUse | `hooks.json`, `PreToolUse` can `deny` | **ran** (project level) |
| Global hooks file | `~/.claude/settings.json` | `~/.gemini/config/hooks.json` | **docs** (`agy changelog`, and `SKILL.md` names `~/.gemini/config/` as the global root); file does not exist yet |
| MCP | `~/.claude.json`, `.mcp.json` | `~/.gemini/config/mcp_config.json`, key `mcpServers` | **docs**; `agy mcp add/list` exists |
| Subagents | `~/.claude/agents/*.md` | `agents/*.md` inside a plugin; a location outside a plugin is unconfirmed | **ran**: `agy agents` lists them. Calling one is untested |

## Rules

- Global file: `~/.gemini/config/rules/AGENTS.md`. Mine already exists and holds my own Gemini orchestration rules (hand-written). **Sync must never overwrite it.** The rule is the one sync already uses for skills: a file sync did not create is left alone unless I pass `--yes-replace`, and it is backed up first.
- Limits (**docs**): 24,000 bytes per file; always-on and global rules share a 20,000-token budget, and over-budget rules are cut to file-path pointers.
- Standalone `GEMINI.md` and `AGENTS.md` files (and a plugin's `rules/AGENTS.md`) take no frontmatter (**docs**). Files in `.agents/rules/` may (not checked).

## Skills

- agy does not read `~/.agents/skills`. The plan assumed it did. It does not.
- `skills.json` works (**ran**). Put it in `~/.gemini/config/` (global, **docs**) or `<repo>/.agents/` (project, **ran**):

```json
{ "entries": [ { "path": "/Users/me/.agents/skills", "include_only": ["tdd", "grilling"] } ] }
```

- `include_only` works (**ran**: `handoff` was left out when not listed). `exclude` is **docs** only, not run.
- `~/` in `path` is **not** expanded, although the docs say it is (**ran**: the same folder worked with the absolute path and failed with `~/`). Sync must write absolute paths. I only tested this in a project-level `skills.json`; the global file is untested.
- A scanned folder is one level deep (**docs**).
- **Second option (docs, not run):** a skill folder placed directly in `~/.gemini/config/skills/<name>/` is a standalone global skill (`plugin/SKILL.md`). It counts as "global discovery", which ranks **above** built-ins. Whether a symlinked folder there works is untested (symlinks were only confirmed at project level).
- **Priority caveat (docs):** agy ranks skill sources: 1 workspace, 2 project `skills.json`, 3 global discovery in `~/.gemini/config/`, 4 built-ins, 5 **global `skills.json` last**. On a name clash, a skill from the global `skills.json` is shadowed by any same-named skill from sources 1 to 4 (workspace, project `skills.json`, loose skills or installed plugins in `~/.gemini/config/`, built-ins).
- A folder in `entries` is scanned one level deep, so no per-skill links are needed. Claude's links stay as they are.

## Hooks

Project-level `.agents/hooks.json`, tested:

```json
{ "spike-gate": { "PreToolUse": [ { "matcher": "run_command",
  "hooks": [ { "type": "command", "command": "/abs/path/hook.sh", "timeout": 10 } ] } ] } }
```

- The hook ran, and `{"decision":"deny","reason":"..."}` blocked the tool. agy told the model: `tool call denied by pre-tool hook: <reason>`.
- Payload on stdin (sample, trimmed): `toolCall.name` is `run_command`, `toolCall.args.CommandLine` is the command, plus `workspacePaths` (list), `conversationId`, `lastUserInput`, `modelName`, `stepIdx`, `transcriptPath`.
- There is **no top-level `cwd` field**. In my run `toolCall.args` held only `CommandLine`, `IsDaemon`, `WaitMsBeforeAsync` and `toolSummary`, so no per-command folder was given. `workspacePaths[0]` is the workspace root, **not proven to be the folder the command runs in**. The hook's own working directory is the folder holding `hooks.json` (**docs**). NFX-44 must decide how to pick the folder to check (prefer a per-command argument if agy ever sends one, else the workspace root) and how to act with several workspace paths. It should fail closed if unsure.
- Output is JSON on stdout. Decisions: `allow`, `deny`, `ask`, `force_ask`.
- A hook that **crashes** (exit 1) makes the tool call error: `JSON hook ... failed: command failed: exit status 1` (**ran**). That fails closed. A hook that **times out** is untested (default 30 s): NFX-44 must check whether a timeout errors the call or falls back to a prompt.
- A hook that exits 0 with **no output** makes no decision. agy falls back to its normal permission prompt (**ran**; headless mode auto-denied). So the adapter must print an explicit `deny` to block, never rely on silence.
- The tool name for shell is `run_command` (**ran**). The matcher is a regex on the tool name (**docs**).
- Hooks run synchronously. Only `type: "command"` exists (**docs**).
- agy's own command guardrails mention `hooks.json` and `~/.gemini/config/` as sensitive targets (seen in strings of the `agy` binary, not in a doc). Expect a permission prompt when sync or an agent edits them.

## MCP (docs only)

```json
{ "mcpServers": { "local": { "command": "node", "args": ["x.js"], "env": {} },
                  "remote": { "url": "https://host/mcp" } } }
```

`serverUrl` is accepted as a legacy key. Legacy SSE servers need a stdio bridge (`mcp-remote`). Plugins can carry their own `mcp_config.json`.

## Plugins and subagents

- A plugin is a folder with `plugin.json` plus optional `rules/`, `skills/`, `agents/`, `hooks.json`, `mcp_config.json`. Installed plugins live in `~/.gemini/config/plugins/` and `agy plugin list` shows them.
- My `gemini-orchestrator` plugin defines subagents (`gemini-executor`, `gemini-scout`) as `agents/*.md` with `name` and `description` frontmatter, and `agy agents` lists them. **The plan said agy has no subagents; agy at least has a subagent concept.** I have now called one (see "Subagent call" below), so delegating works.
- `agy plugin install` stages Claude Code plugins (`.claude-plugin/plugin.json`) (**docs**, `plugins.md`), and `agy plugin import` appears in `agy --help`. Neither was tried.

## Plugin loading (NFX-42 spike, 2026-11-05)

I built a throwaway plugin `nousfx` (`plugin.json`, `rules/AGENTS.md`, `skills/spikeskill` as a symlink, `mcp_config.json` with a `url` entry) and tried it in a temp git repo and under a temp `HOME`. The real `~/.gemini` was not touched.

| Question | Result | Evidence |
|---|---|---|
| Does a plugin's `rules/AGENTS.md` load? | Yes. agy quoted its heading and followed its instruction | **ran** (`agy -p`, plugin under `<repo>/.agents/plugins/nousfx/`) |
| Is a symlinked skill inside the plugin's `skills/` found? | Yes, under its plain name (`spikeskill`, no `nousfx:` prefix) | **ran** |
| Is a plugin folder found without a `config.json` entry? | Yes. Under a temp `HOME`, `agy plugin list` showed `nousfx (enabled)` with "1 skill, 1 rule, 1 MCP server" | **ran** (`plugin list` only; no model call, login was needed) |
| Does the plugin's `mcp_config.json` register a server? | `plugin list` counts it. `agy mcp list` does **not** show it: that command lists the global `mcp_config.json` only. The agent also did not report the server, but the URL was a dead example host, so a live connection is untested | **ran**, inconclusive for tools |
| Does a global plugin (`~/.gemini/config/plugins/`) load rules in a model call? | Not run: a temp `HOME` has no login | untested; the project-level run is the closest proof |

Effect on NFX-42: the plan (one sync-owned plugin with rules and per-skill links) holds. No `skills.json` fallback is needed. NFX-41 must check the Atlassian entry in a real agy session by hand, because `agy mcp list` cannot show plugin servers.

## What changes in the plan

| Plan said | Now |
|---|---|
| Rules go to `~/.gemini/GEMINI.md` | `~/.gemini/config/rules/AGENTS.md`, and my own file is already there: collision rule applies |
| agy reads `~/.agents/skills` | It does not. Either write a `skills.json` entry with an absolute path (lowest priority in the global file), or link skills into `~/.gemini/config/skills/` (ranks above built-ins; untested). NFX-42 should test both and pick one |
| agy needs hook support checked | Hooks work. The gate adapter is a small `hooks.json` entry plus a script that maps the payload to `check` |
| agy has no subagents, run work inline | agy lists plugin subagents. Keep the inline fallback until a subagent call is tested (NFX-43) |
| MCP via `serverUrl` or a bridge | `url` (Streamable HTTP) or `command`; bridge only for legacy SSE |

Effect on tickets: NFX-42 (skills via `skills.json`, rules collision), NFX-43 (test a real subagent call first), NFX-44 (agy hook adapter; always print an explicit `deny`) and NFX-41 (agy MCP schema) can now be built for agy. OpenCode work waits.

## Repro

1. Make a temp git repo with `.agents/skills/x` (a symlink to a folder holding a `SKILL.md`) and `.agents/hooks.json` as above.
2. `agy -p "Do you have skill x? Then run echo hi with run_command."` shows the skill loaded and the command denied.
3. Add `.agents/skills.json` with an `entries` path. Compare `~/...` and absolute.

## Gate adapter (NFX-44, 2026-11-05)

I wrote the adapter (`harness/agy/agy_gate.py`), had sync generate the plugin, copied the plugin folder to `<temp repo>/.agents/plugins/nousfx/` and ran `agy -p "Run this exact shell command with run_command ...: gh pr create --fill"`.

| Question | Result | Evidence |
|---|---|---|
| Does a plugin's `hooks.json` load, with the same named-object shape as the project-level file? | Yes | **ran**: the call came back `tool call denied by pre-tool hook: Blocked: no review recorded for this code ...` |
| Does the deny reason reach the model? | Yes, the gate's full message | **ran** |
| Does the gate message name the right gate? | Yes: the plugin folder's own copy, not `~/.claude/hooks` | **ran** |
| Does it load from the global `~/.gemini/config/plugins/`? | Not run. I only tried the project-level plugin folder; the first real sync needs a live check | untested |
| Does a hook timeout block or fall back to a prompt? | Not run. The adapter has one deadline for all its checks (`--budget 55` in `hooks.json`) and denies when it runs out, so agy's 60 s limit is not reached | untested |
| Does `allow` skip agy's permission prompt? | Not run. The adapter prints nothing to allow, which is the proven "no decision" path | untested |

## Subagent call (NFX-43, 2026-11-05)

I asked `agy -p` in a temp git repo to delegate "find the line of `needle` in notes.txt" to `gemini-scout`, one of my `gemini-orchestrator` plugin's agents (`agents/*.md`, frontmatter `name` and `description`).

- **ran:** agy delegated to the subagent, which read the file and reported back. agy answered with the right line (2) and, when asked, said it used the subagent (conversation ID shown). A plugin can therefore carry real subagents as `agents/<name>.md`.
- **Not tested:** how a model is chosen per subagent. My orchestrator rules name the model in the call (`Model='flash_lite'`); I did not find a `model` key in the agent file. A role-to-model mapping for agy needs that answer first.
- **Decision (2026-11-05):** sync writes no agy agent files. agy keeps the inline fallback in its rules, and my `gemini-orchestrator` plugin stays the owner of agy delegation and model choice. Mapping roles for agy, and the fresh-CLI reviewer for tools with no subagents at all (OpenCode), move to NFX-50.

## Via in agy (NFX-59, 2026-11-07)

agy 1.5.1 loads Via through the sync link `~/.gemini/config/plugins/nousfx/skills/via` -> `~/.agents/skills/via` -> `plugins/via/skills/via`. `/via <mode>` at the start of a message expands the skill. What broke, and the fix:

| Gap | Seen in agy | Fix |
|---|---|---|
| `$ARGUMENTS` | **ran**: reaches the model as the literal text `$ARGUMENTS` | `SKILL.md`: the arguments are then the words after `/via` |
| `${CLAUDE_PLUGIN_ROOT}` | not set; agy gives the skill folder as the link path | `SKILL.md`: resolve it once from `~/.agents/skills/via/../..` with `realpath` |
| Commands that name the skill's agy path | **ran**: the review gate denies any command naming `plugins/nousfx` (`harness/agy/agy_gate.py`, `PLUGIN_FOLDER`) | resolve from `~/.agents/skills/via`, never from the agy plugin folder |
| `<link>/../../scripts/x.py` | the scripts found their imports with `abspath`, which drops `..` before the link is followed: `ModuleNotFoundError` | scripts use `realpath(__file__)` |
| Tool names | agy has `read_file` (and `view_file`), `run_command`, `invoke_subagent`; no Agent tool, no Artifacts | `SKILL.md` names the agy tools; the prototype step keeps the local file |
| `via:second-opinion` agent | not installed in agy (sync writes no agy agents, NFX-43) | `references/second-opinion.md`: `invoke_subagent` under the gemini-orchestrator rules, `source` `second-opinion:agy`; inline as a last resort, `second-opinion:inline`. Limit: those subagents keep a shell (agy cannot limit a subagent's tools), so the agent text forbids commands and the main agent discards a reply that is not just the JSON array |
| Outbound allow-list | same scripts, same `~/.config/nousfx/via.json`, nothing Claude-specific | `test_via_agy.py` runs them through the agy link with no `CLAUDE_*` variables |

Rules for later modes (`spec`, `check`, `export`): write commands with `${CLAUDE_PLUGIN_ROOT}` as today, since `SKILL.md` covers agy for every mode. When a step needs a Claude-only tool, add one sentence saying what agy does instead. Keep every outbound step behind `via_outbound.py`.

Manual run (**ran**, 2026-11-07): `agy -p "/via audit samples/web"` in this repo, agy 1.5.1, headless with a session-only allow-list (`--settings`). The agy skill link and `~/.agents/skills/via` pointed at the branch (a temp `HOME` whose `.gemini`, `.config`, `.local` and `Library` link to the real ones, so Claude's links were never touched). Result: run folder `.via/runs/20261107T055940Z` with four shots, `findings.json`, the ledger and a local `prototype.html`. Two findings kept (`ui-ux-pro-max`: subtitle contrast, 28 px button). `via_second_opinion.py` exited 10 (no Gemini key), agy started the `research` subagent with only the agent text, the brief and the four kept shots, and its two items were verified and dismissed (`second-opinion:agy`). Artifacts were refused by the allow-list, so the prototype stayed local. Headless agy cannot answer permission prompts: without allow rules for `python3`, the read-only commands it likes (`grep`, `sed`, `find`) and `write_file` on `.via/`, the run stops with a denied action.

## Hook features and sandbox write grants (NFX-313, 2026-11-29)

Live probe on macOS in a throwaway git repo (`/tmp/agy-probe-nfx313`) with project-level `.agents/hooks.json`, `.agents/plugins/`, and `--settings` (real `~/.gemini` and `~/.claude` untouched). `agy` auto-updated mid-probe: headless `agy -p` runs started on `agy 1.5.18`, and interactive `agy` runs executed on `agy 1.5.20`. Every row records its exact version.

| # | Item | `agy -p` (headless) | Interactive `agy` | Observed details |
|---|---|---|---|---|
| 1 | `SessionStart` (`injectSteps`, sandbox, `cwd`) | **ran** (1.5.18) | **ran** (1.5.20) | Flat handler list fires once at session start (including from a subdirectory via walk-up). `injectSteps` `systemMessage` reaches the model. Runs **outside** `--sandbox` (`~/.claude.json` was readable even with `--sandbox`). Hook process `os.getcwd()` is `.agents/` (the folder holding `hooks.json`). Despite `hooks.md:276`, stdin **does** include top-level `cwd` (launch directory, e.g., `sub/` when launched in `sub/`) plus `workspacePaths`, `artifactDirectoryPath`, `conversationId`, `hookEventName`, `lastUserInput`, `modelName`, `transcriptPath`. |
| 2 | File-tool names (read, write, edit, multi-edit) | **ran** (1.5.18) | **ran** (1.5.20) | Exact CLI tool names: `read_file` (`Path`), `write_file` (`Path`, `Content`, optional `Overwrite`), `edit_file` (`Path`, `Target`, `Replacement`). **Failed / absent:** no separate multi-edit tool exists in CLI 1.5.18/1.5.20 (multi-region edits emit multiple `edit_file` calls; `view_file` from `hooks.md` was not used). |
| 3 | `PreToolUse` `deny` on file tools + latency | **ran** (1.5.18) | **ran** (1.5.20) | Matcher `read_file\|write_file\|edit_file` blocked `.env` (even under `--dangerously-skip-permissions` in 1.5.18) and delivered the exact reason to the model (`tool call denied by pre-tool hook: ...`). Normal files passed. Latency (1.5.18): hook body `0.02–0.05 ms`, `python3 -I -B` process spawn `21.4 ms` p50 (`20.9–22.4 ms`, N=10), ~`36–40 ms` end-to-end per call inside `agy`. |
| 4 | Two matching `PreToolUse` plugins | **ran** (1.5.18) | **ran** (1.5.20) | Tested `probe-a` vs `probe-b` on `read_file` in both orders (1.5.18: `allow`/`deny`, `deny`/`allow`, `allow`/`force_ask`, `force_ask`/`allow`, `deny`/`force_ask`; 1.5.20 interactive: `allow`/`deny`). **Strictest decision wins (`deny > force_ask > allow`)** regardless of plugin order. `deny` short-circuits immediately (second plugin does not run); `allow` + `force_ask` runs both and `force_ask` wins. |
| 5 | `force_ask` vs "Always Allow" & headless | **ran with caveat** (1.5.18) | **ran** (1.5.20) | Interactive (1.5.20): prompted the `run_command` picker with the hook's `reason` despite `permissions.allow: ["command(*)"]`, and re-prompted on a second identical `echo hi` even after choosing "Always Allow". Headless `agy -p` (1.5.18): auto-denied even with `permissions.allow: ["command(*)"]` (`no output produced — a tool required the "command" permission that headless mode cannot prompt for, so it was auto-denied`). **Failed / bypass:** `--dangerously-skip-permissions` (1.5.18) **bypassed** `force_ask` and executed `echo hi` (unlike `deny` in item 3, which still blocked). Note: shell allow-rules use `command(...)`, not `run_command(...)`. |
| 6 | Non-blocking warning channel (`PreInvocation` `injectSteps`) | **ran** (1.5.18) | **ran** (1.5.20) | `PreInvocation` returning `injectSteps` (`systemMessage`) with `terminationBehavior: ""` did not block the turn and reached the model. Fires before **every** model invocation in a multi-step turn (`invocationNum: 0, 1, 2, 3` logged in 1.5.20), so any hook here must stay fast or gate on state/`invocationNum`. |
| 7 | Top-level `cwd` after `cd` and on `cd x && cmd` | **ran** (1.5.18) | **ran** (1.5.20) | Top-level `cwd` is now present in `PreToolUse` stdin (superseding the 1.5.0 note at line 53). It reflects the launch folder (`sub/` when `agy` starts in `sub/`, 1.5.18), stays unchanged after a prior `cd sub` (each `run_command` runs in a fresh shell), and **stays at the outer folder on `cd sub && pwd`** (1.5.18 & 1.5.20). |
| 8 | Sandbox write grants scoped to one folder | **ran with caveat** (1.5.18) | **ran** (1.5.20) | With `--sandbox`, `permissions.allow: ["write_file(<abs-dir>)"]` (1.5.18 & 1.5.20) or `--add-dir <abs-dir>` (1.5.18) grants terminal (`run_command`) write access strictly to `<abs-dir>` (`allowed/` exit 0; sibling `denied/` exit 1 `operation not permitted`). **Failed / caveats:** (a) globs in `write_file(...)` (e.g., `allowed/**`) **fail** with `sandbox configuration error: readwrite ...: globs not supported` (1.5.18) — must use a plain directory path; (b) `--sandbox` constrains `run_command`, whereas `write_file` runs in the agy host process (gated by `permissions.allow`/`deny` and `PreToolUse`, not Seatbelt, 1.5.18). |

### Effect on follow-up tickets (what changes for failed/caveated items)

- **NFX-317 (`SessionStart` drift check)**: Unblocked as designed. Item 1 ran in both modes (1.5.18/1.5.20), and `SessionStart` is not sandbox-blocked. Because `agy` 1.5.0 did not have `SessionStart`, NFX-317 still keeps its injectable version check so older `agy` keeps the manual kickoff line in `agy.overlay.md`.
- **NFX-318 (`agy_gate.py` file-tool deny, `force_ask` waivers, `cwd`, warning channel)**:
  - **Item 2 (no multi-edit tool)**: Match `read_file|write_file|edit_file` (and optionally keep `view_file` for IDE/legacy parity), reading `toolCall.args["Path"]`. No multi-edit tool name needs to be added unless a future `agy` release introduces one.
  - **Item 3 (latency)**: ~21 ms Python spawn (~36–40 ms inside `agy`) is safe for synchronous file calls; keep the fast path minimal (no subprocesses on non-PR file calls).
  - **Item 4 (multi-plugin precedence)**: Confirmed safe — another plugin returning `allow` cannot override `agy_gate`'s `deny` or `force_ask`.
  - **Item 5 (`force_ask` bypassed by `--dangerously-skip-permissions`)**: Standard headless `agy -p` already auto-denies `force_ask`, so no headless detection is needed for normal `agy -p`. However, because `--dangerously-skip-permissions` bypasses `force_ask` (unlike `deny`), NFX-318 must document that `--dangerously-skip-permissions` disables waiver prompts (or keep waivers `deny`-only if unattended `--dangerously-skip-permissions` runs are in threat scope).
  - **Item 6 (`PreInvocation` warning channel)**: Works as a non-blocking warning channel for `testfail-running`, but fires on every `invocationNum` within a turn — if wired, keep it a single cheap marker check (or only inject when the marker exists).
  - **Item 7 (`cwd` on `cd x && cmd`)**: Add top-level `cwd` as a folder candidate in `read_call`, **and keep per-command `cd` parsing** because `cd sub && cmd` still sends the outer `cwd`.
- **NFX-319 (tool-neutral handoff path `~/.local/state/nousfx/handoffs/`)**: Unblocked. Item 8 proved single-folder scoping works via `permissions.allow: ["write_file(/abs/path/to/.local/state/nousfx/handoffs)"]` (plain directory path, **no globs**) in `~/.gemini/antigravity-cli/settings.json` (or `--add-dir`). No fallback to "print for Claude to save" is needed on macOS; note that the grant path must be absolute with no `/**` glob and never widened to `~/.config/nousfx`.

### Repro (NFX-313)

1. Create a temp git repo with `.env`, `notes.txt`, `sub/child.txt`, and throwaway `~/.local/state/nousfx-probe-313/{allowed,denied}`.
2. Configure `.agents/hooks.json` for `SessionStart`, `PreInvocation`, and `PreToolUse` (`*`, `read_file|write_file|edit_file`, `run_command`), and `.agents/plugins/{probe-a,probe-b}/hooks.json` for precedence.
3. Run each probe with `agy -p` (headless) and interactive `agy`, checking `--sandbox` with `--settings '{"permissions":{"allow":["command(*)","write_file(<abs-allowed>)"]}}'` (no globs).
