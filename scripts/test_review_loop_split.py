#!/usr/bin/env python3
"""NFX-114: the Fable offers and Gemini checks moved from review-loop/SKILL.md to references/, with no rule lost."""
import hashlib
import os
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
LOOP_DIR = os.path.join(ROOT, "claude", "skills", "review-loop")
MAX_BYTES = 16300  # NFX-192: was 16200 (Cesar chose raising over trimming); NFX-190: was 16100; ANI-194: was 14900 (NFX-124: was 14500); room for the Open the PR step, inline so every project copy has it

# SHA-256 of every non-blank line of the two sections as they stood in SKILL.md before the move (ff401cf).
OLD_FABLE = [
    "3f01d359eb9bd904f47b794bb804c9bef2a45ff222c4f2868b94018c5fa9ced0",
    "053b4eb9e5f5bc25f620538d533b6c046f9c4239f5c9694a200e57b3e13e1a98",
    "1c636dcb1bf28ac26c60ab4df5ef2bb085581aecfc54e96237557710cfbfb075",
    "db867c49385f5a947e4043a98243b3754901907f63728f21d80ee36a49953767",
    "e3a555e9f145c663f6448d2e0459d41c5f283dac7e0acb68cd7f8fa59ab8594c",
    "e44ccf405bfc8216f855988db9e7b83f7f49ee0ded3b9176f8d9fc8eb29568ce",
    "bdc0146ecdf90e5fcd8c1e2d4a046bbce53035a90a9c05333ea2b2a17810082d",  # NFX-344: the delta round reviews the fix, not counted open
]
OLD_GEMINI = [
    "8017e6e6acdf0aeae6e4caaca46f897e3630b18d39b3164990fd195c7ca3f555",
    "d7befc3bb7e61d7ce7aca4138a2858e5211e62796983b449c6e6293a72e9f88e",
    "2c58342d7fc14975f0807d0c56bb572f32fc991a5aa19b28ace878fd1ac3a6b8",
    "38fe9553a69ce5e161efbf7ef5403d570ac715ae941bac8642e4b8258e99b46d",
    "23cca02b74f386463efa24796c7a9011b0d2c93f0c38b4d15d5d276205b59b43",
    "98f9815e94db605259edda19ddd4ad612032df35f176707e6184074b04c80c43",
    "490c51ad7e2632ad59d0d9d08cd403e313158a166133c3c07c76a157819dd3ea",
    "e94405a7ab0722ea37f60029b4155b0eeed361eeef33e421bdc7c9b4589ed76c",
    "a7972d5926b879a8de92bd35e62e35ef1c2081e9bec88826d3f1b9a916e16780",
    "72066414a85b17b2fa73ee24ea68042ba0ab3c44cbb02a6299ecdf00429ca122",  # NFX-315: the line as rewritten to name ~/.agents/skills, not ~/.claude/skills
    "28a14e3b61a57ab8afdadcd32215b4df86bf3d6aea1776433626dda3b710ba6d",
    "221ab9aa64b89861bb9d3421aabe202589c755b57b7575181cf3cf553c953d5c",
    "1f888001ec8c984888dbc9a6c1c3b5bf842d668d070d0006c1cae917b3f0bdf2",
    "08c9ada1d824f476f3178fba56c779e13e6bcfe2fb93556ef7183660d3404b29",
    "762aec61f18826a8ca05cfcec4c59f828d7e44a288e281d7207f044a5bcb5656",
    "0951f8c656a0bb7b8a762ce34ea70883de33c7ea670b26d1f497ba3d25e0d5f1",  # NFX-344: the delta round reviews the fix, not counted open
]
# NFX-210: the body of "Record the review" as it stood in SKILL.md before the move (0245037). NFX-218 rewrote its
# "the check command itself still runs" sentence (a proof now reuses a matching check stamp), so the hash is of
# that edited line; a later edit to it updates this hash the same way, with its ticket (NFX-213: `--base`,
# NFX-298: explicit agy gate path, NFX-344: delta round before the stamp, revert only after it).
OLD_RECORD = [
    "a4f9918ecb3a71b550cba5fad9cefc726c67777b99dea84e8394a45dae426952",
]


def read(*parts):
    with open(os.path.join(LOOP_DIR, *parts), encoding="utf-8") as f:
        return f.read()


def section(text, heading):
    """The body under the first line that starts with `heading`, up to the next `## ` heading."""
    return text.split("\n" + heading, 1)[1].split("\n## ", 1)[0]


def digests(text):
    return {hashlib.sha256(l.encode()).hexdigest() for l in text.splitlines() if l.strip()}


class ReviewLoopSplit(unittest.TestCase):
    def test_skill_is_under_the_byte_cap(self):
        self.assertLess(os.path.getsize(os.path.join(LOOP_DIR, "SKILL.md")), MAX_BYTES)

    def test_no_moved_line_is_lost(self):
        for name, old in (("fable", OLD_FABLE), ("gemini", OLD_GEMINI), ("record", OLD_RECORD)):
            with self.subTest(ref=name):
                self.assertEqual([h for h in old if h not in digests(read("references", name + ".md"))], [])

    def test_headings_stay_in_skill_as_stubs(self):
        skill = read("SKILL.md")
        self.assertIn("## Fable offers (interactive only)\n", skill)
        self.assertIn("## Gemini checks\n", skill)
        self.assertIn("references/fable.md", skill)
        self.assertIn("references/gemini.md", skill)

    def test_stubs_and_first_lines_name_the_trigger(self):
        skill = read("SKILL.md")
        fable_stub = skill.split("## Fable offers (interactive only)\n")[1].split("\n")[0]
        gemini_stub = skill.split("## Gemini checks\n")[1].split("\n")[0]
        for word in ("Tier 3", "Tier 0/1", "unattended", "`/goal`"):
            self.assertIn(word, fable_stub)
        for word in ("UI changes", "Tier 3", "Argon"):
            self.assertIn(word, gemini_stub)
        fable_first = read("references", "fable.md").split("\n")[0]
        gemini_first = read("references", "gemini.md").split("\n")[0]
        self.assertTrue(fable_first.startswith("Read this when"))
        for word in ("Tier 3", "Interactive only", "/goal"):
            self.assertIn(word, fable_first)
        self.assertTrue(gemini_first.startswith("Read this on"))
        for word in ("`ui` is true", "Tier 3", "final Argon call"):
            self.assertIn(word, gemini_first)

    def test_record_body_left_skill(self):
        # NFX-210: the steps live only in references/record.md; MAX_BYTES stays the only size limit.
        skill = read("SKILL.md")
        self.assertEqual([h for h in OLD_RECORD if h in digests(skill)], [])
        for phrase in ("where `<gate>` is the gate path printed in the gate's block message", "--findings <open high count"):
            self.assertNotIn(phrase, skill)
            self.assertIn(phrase, read("references", "record.md"))

    def test_record_stub_names_the_step_and_its_commands(self):
        skill = read("SKILL.md")
        self.assertIn("## Record the review (last step)\n", skill)
        stub = skill.split("## Record the review (last step)\n")[1].split("\n")[0]
        for word in ("references/record.md", "Last step of every run", "before Open the PR",
                     "(after any Fable final pass) make the final Argon call", "`run-check --stamp`",
                     "`prove.py`", "`--mark`", "`gh pr create`"):
            self.assertIn(word, stub)
        record = read("references", "record.md")
        self.assertTrue(record.startswith("Read this at the last step of every run"))
        for word in ("Record the review", "before Open the PR", "--mark"):
            self.assertIn(word, record.split("\n")[0])

    def test_project_setup_installs_the_references(self):
        with open(os.path.join(ROOT, "claude", "skills", "project-setup", "SKILL.md"), encoding="utf-8") as f:
            self.assertIn("`references/*.md`", f.read())

    def test_the_test_fail_check_is_named_with_its_step_and_its_no_finding(self):
        skill = read("SKILL.md")
        self.assertIn("## Test-fail check\n", skill)
        stub = skill.split("## Test-fail check\n")[1].split("\n")[0]
        for word in ("references/testfail.md", "after Step 0", "Delta round", "Record"):
            self.assertIn(word, stub)
        ref = read("references", "testfail.md")
        self.assertTrue(ref.startswith("Read this after Step 0"))
        for word in ("scripts/testfail.py run", "testfail.py attest", "Tests-Fail-Without:", "AC-Proof:"):
            self.assertIn(word, ref)
        no_row = [l for l in ref.splitlines() if l.startswith("| `no` |")]
        self.assertEqual(len(no_row), 1)
        for word in ("`med` finding", "pure-refactor"):
            self.assertIn(word, no_row[0])
        self.assertTrue(os.path.isfile(os.path.join(LOOP_DIR, "scripts", "testfail.py")))

    def test_the_comment_check_is_named_with_the_keep_list_judgment(self):
        # NFX-196: the step and how the reviewer judges each flag; its severity is in test_comment_check_severity.py.
        skill = read("SKILL.md")
        self.assertIn("## Comment check\n", skill)
        stub = skill.split("## Comment check\n")[1].split("\n")[0]
        for word in ("references/comments.md", "after Step 0", "keep list"):
            self.assertIn(word, stub)
        ref = read("references", "comments.md")
        self.assertTrue(ref.startswith("Read this in Step 0"))
        for word in ("scripts/comment_check.py <base hash>", "## Severity", "never blocks",
                     "If no keep-list item clearly applies, it is a finding", "rename, extract or type change",
                     "test or check", "names the external cause", "never copy it here"):
            self.assertIn(word, ref)
        self.assertTrue(os.path.isfile(os.path.join(LOOP_DIR, "scripts", "comment_check.py")))

    def test_step0_clears_comment_flags(self):
        skill = read("SKILL.md")
        step0 = section(skill, "## Step 0")
        self.assertIn("Then the Comment check: fix or justify every flag", step0)
        self.assertLess(step0.index("Comment check"), step0.index("Re-run the tests"))
        self.assertIn("Read `references/comments.md` in Step 0", section(skill, "## Comment check"))
        self.assertIn("you clear them before round 1", read("references", "comments.md").split("\n")[0])

    def test_reviewer_gets_only_the_flags_left_after_step0(self):
        gets = section(read("references", "comments.md"), "## What the reviewer gets")
        for phrase in ("only the flags left after Step 0, each with its reason", "plus any that later rounds add",
                       "claim to judge, not a verdict", "the list of deleted comments",
                       "A deleted comment that fits the keep list, or whose replacement does not cover it, is a finding",
                       "in a synced file or outside the loop's scope is not a finding"):
            self.assertIn(phrase, gets)
        skill = read("SKILL.md")
        self.assertIn("flags left after Step 0, with reasons", section(skill, "## Comment check"))
        exceptions = skill.split("Only these get more than that, sent as written:")[1].split(". ")[0]
        self.assertIn("flag/deletion reasons", exceptions)
        with open(os.path.join(ROOT, "docs", "review-gate.md"), encoding="utf-8") as f:
            doc = f.read().split("### Comment check (NFX-196)\n")[1].split("\n### ")[0]
        self.assertIn("the reviewer judges only the flags left", doc)

    def test_step0_comment_rules(self):
        ref = read("references", "comments.md")
        step0 = section(ref, "## Step 0")
        for phrase in ("same keep list", "fix rules as Severity", "the count before", "the count after",
                       "Every flag left has a reason", "List each comment you deleted",
                       "After every later edit", "before round 1 if", "before the delta round's `<tree2>`", "Exit 2 is not a pass", "\"comment check did not run\"", "go on"):
            self.assertIn(phrase, step0)
        for phrase in ("it then stays deleted", "Check its quote against the list of deleted comments"):
            self.assertIn(phrase, section(ref, "## Severity"))
        self.assertIn("the comments deleted since `<tree1>`", section(read("references", "findings.md"), "## Delta round details"))
        self.assertIn("Comment check (comments.md)", section(read("SKILL.md"), "## Final report"))
        report = section(ref, "## In the final report")
        for phrase in ("before and after Step 0", "each kept flag with its reason", "each deleted comment"):
            self.assertIn(phrase, report)

    def test_record_the_review_still_names_the_final_argon_call(self):
        self.assertIn("make the final Argon call", read("SKILL.md"))

    def test_the_adr_step_is_named_with_its_steps_bar_supersede_rule_and_reviewer_evidence(self):
        skill = read("SKILL.md")
        self.assertIn("## ADR step\n", skill)
        stub = skill.split("## ADR step\n")[1].split("\n")[0]
        for word in ("references/adr.md", "after Step 0", "before Record the review", "as you make"):
            self.assertIn(word, stub)
        ref = read("references", "adr.md")
        self.assertTrue(ref.startswith("Read this after Step 0"))
        for word in ("scripts/adr_step.py", "again before Record the review", "as you make it", "--adr",
                     "claude/skills/delete-comments/SKILL.md", "scripts/test_adr_format.py",
                     "superseded by ADR-NNNN", "`high` finding", "accepted-ADR list", "as evidence",
                     "Going on", "never restate"):
            self.assertIn(word, ref)
        self.assertTrue(os.path.isfile(os.path.join(LOOP_DIR, "scripts", "adr_step.py")))

    def test_the_failure_mode_step_is_a_stub_with_its_body_in_a_reference(self):
        # NFX-201: plan rows, the check after Step 0 and in Record, the med finding and its waiver; SKILL.md keeps a stub.
        skill = read("SKILL.md")
        self.assertIn("## Failure-mode coverage\n", skill)
        stub = skill.split("## Failure-mode coverage\n")[1].split("\n\n")[0]
        self.assertEqual(stub.count("\n"), 0)
        for word in ("references/failure-modes.md", "planning", "after Step 0", "Record the review"):
            self.assertIn(word, stub)
        ref = read("references", "failure-modes.md")
        self.assertTrue(ref.startswith("Read this when planning"))
        for word in ("scripts/failure_modes.py list", "scripts/failure_modes.py check", "`med` finding",
                     "confidence 80", "waived: <why>", "Failure-Modes:", "AC-Proof:", "as evidence"):
            self.assertIn(word, ref)
        self.assertTrue(os.path.isfile(os.path.join(LOOP_DIR, "scripts", "failure_modes.py")))

    def test_brief_evidence(self):
        # NFX-328: the main session pastes one script's block, so no brief misses a part.
        step2 = read("SKILL.md").split("\n2. ")[1].split("\n3. ")[0]
        self.assertIn("Paste the output of `scripts/brief_evidence.py` (`references/brief.md`).", step2)
        ref = read("references", "brief.md")
        self.assertTrue(ref.startswith("Read this before each reviewer call that reviews the whole diff"))
        for word in ("scripts/brief_evidence.py --base <base hash>", "as printed", "did not run: <reason>",
                     "only the flags left after Step 0, each with its reason", "\"What the reviewer gets\"",
                     "The delta round does not use it", "Never write a part by hand", "reviewers stop at 20 turns"):
            self.assertIn(word, ref)
        self.assertTrue(os.path.isfile(os.path.join(LOOP_DIR, "scripts", "brief_evidence.py")))

    def test_planning_reaches_the_failure_mode_table(self):
        # NFX-201: review-loop loads after the code, so the ticket template and the implementer point at the plan step.
        for parts, phrase in ((("docs", "agents", "ticket-template.md"), "`failure_modes.py list`"),
                              (("harness", "agents", "implementer.md"), "`references/failure-modes.md`")):
            with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
                self.assertIn(phrase, f.read())

    def test_the_findings_table_goes_into_the_pr_body(self):
        # NFX-202: a retro reads the findings from the PR body, so the last steps before the PR both name the table.
        table = section(read("references", "findings.md"), "## Put the table in the PR body")
        for word in ("session_report.py findings-table <KEY>", "PR body", "as printed", "## Review findings",
                     "ID, severity, class, problem and disposition", "Never type or edit a row"):
            self.assertIn(word, table)
        record = read("references", "record.md")
        self.assertIn("findings-table", record)
        self.assertIn("Put the table in the PR body", record)
        log = section(read("references", "findings.md"), "## Log the findings")
        for word in ("--class", "--problem", "in your own words"):
            self.assertIn(word, log)

    def test_decisions_are_logged_as_made_not_only_in_the_final_report(self):
        skill = read("SKILL.md")
        before_final = skill.split("## Final report")[0]
        self.assertIn("session_report.py decide", before_final)


if __name__ == "__main__":
    unittest.main()
