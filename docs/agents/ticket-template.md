# Ticket template

Every ticket uses these sections. Write "None" or "N/A" instead of deleting one, so a gap is visible.

```markdown
## Goal
What the user can do afterward, and why it matters.

## Scope
In: ...
Out: ...

## Acceptance criteria
- [ ] Checkable behavior. Proof: `command that shows it`
- [ ] Something that must not break (guards alone do not prove the change). Proof: guard: `command that also passes before the change`
- [ ] Behavior only a device or network shows. Proof: manual: the step to run
- [ ] Behavior a quota-limited or paid service shows. Proof: manual: the step Backup: a recorded output or a stubbed run
- [ ] A speed, memory, size or battery claim. Proof: `command that exits non-zero when the number misses its target`

## Failure modes
- One bullet per way it could break in production, and what it does then. The plan maps each bullet to a test (review-loop `failure_modes.py list`).

## Environment
env-none | env-emulator | env-device, and the devices needed

## UI evidence (UI changes only)
- Prototype: link and artboard or screen name
- Values: colors, sizes, radii, spacing, icons, states (open, pressed, selected, empty, dark)
- [ ] Matches the prototype on the values above
- [ ] Before and after screenshots, light and dark, on the listed devices, captured by the agent (simulator, emulator or browser) and attached in the PR description's Screenshots / recording section
- [ ] Screen recording instead of or besides screenshots if it involves motion, a flow, or a bug that shows over time

## Assets (needs-assets only)
One row per image or SVG the ticket needs, with the `needs-assets` label. With no label, write "None" (or "N/A"): "None" is not enough for a ticket that has the label. Fill every cell (size: pixels, or "vector" for an SVG).

| name | svg/image | platforms | size | usage |
| --- | --- | --- | --- | --- |
| `<feature>_<what>_<variant>` (snake_case) | svg or image | android, flutter, web | e.g. 24x24 or 1024x1024 | where it appears |

## Review
- [ ] review-loop
- Fable: required or not, with the reason

## Human gates
Approvals or manual steps needed from Cesar, or "None"

## Blocked by
Ticket keys, or "None"
```

## Ready check

A ticket gets `ready-for-agent` only when all of these hold:

- Every section is filled, and each acceptance criterion ends in a `Proof:` line (a command, or `manual: <step>`).
- A manual proof that needs a quota-limited or paid service (agy images, the Gemini API, a store review) adds `Backup: <proof>`, such as a recorded output or a stubbed run, which counts when the service is unavailable. The PR's proof table says which one ran.
- Failure modes names at least one way it breaks.
- It has exactly one `env-*` label (Epics have none).
- Human gates says "None", and every blocker is Done.
- It is not `env-device`, which stays `ready-for-human`. Fable approval sits in Review and does not count as a human gate.
- A UI ticket names its prototype artboard and concrete values. If no prototype exists, it says so and states the visual source to follow (for example `docs/DESIGN_SYSTEM.md`), or it stays `ready-for-human` until a prototype is approved.
- A script a skill calls lives in `claude/skills/<skill>/scripts/`, which sync ships to every machine. Repo `scripts/` is for repo-only tools and tests. The ticket names the right one.
- A ticket with the `needs-assets` label has a filled `## Assets` section (at least one real row). With the label and an empty or `None` section it stays out of `ready-for-agent`.
- A ticket that claims a speed, memory, size or battery gain states the metric and its target, the fixed input, the number of runs (enough to show the spread, or one for a deterministic measure such as file size) and a baseline taken on the default branch before the change. Its `Proof:` compares the measurement with the target and exits non-zero on a miss, so `prove.py` can run it. A gain only a device shows is `Proof: manual: <step>` with `Backup: <recorded numbers>`. "Faster", "lighter" or "should improve" with no number is not ready. Tickets that claim no such gain skip this rule.
- The PR's proof table for such a ticket adds one row per metric with the columns Metric, Baseline, After and Method, for example `cold start | 820 ms | 610 ms | median of 5 runs, release build, same device`.

## Batch review

When a batch of tickets is drafted, the read-only Fable `architect` agent, from Cesar's Mac, critiques the whole batch once, after Cesar approves the review, and before publishing. It looks for missing prototype references, conflicting scope, wrong blocking edges, wrong `env-*` labels, and which tickets need `fable-review`. Fix real findings, then publish.

## Prototype fidelity

The prototype is the spec for UI work. Read its source before writing UI code, list its concrete values in the plan, and report deliberate differences in the PR.
