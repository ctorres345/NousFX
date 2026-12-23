#!/usr/bin/env python3
"""NFX-106: review-loop gives every finding a disposition, runs one delta round on fixed lows,
checks each Proof: against its criterion, and docs hold a /goal condition template."""
import os
import re
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as f:
        return f.read()


def section(text, heading):
    """Text of '## heading' up to the next '## '."""
    m = re.search(r"^## " + re.escape(heading) + r"\n(.*?)(?=^## |\Z)", text, re.S | re.M)
    return m.group(1) if m else ""


SKILL = read("claude", "skills", "review-loop", "SKILL.md")
RECORD = read("claude", "skills", "review-loop", "references", "record.md")


class Dispositions(unittest.TestCase):
    def setUp(self):
        self.sec = section(SKILL, "Dispositions")

    def test_section_names_the_three_dispositions(self):
        self.assertTrue(self.sec, "no '## Dispositions' section")
        for word in ("`fix-now`", "`follow-up`", "`note`"):
            self.assertIn(word, self.sec)

    def test_a_note_needs_a_reason_and_is_listed_in_the_pr(self):
        self.assertIn("A `note` needs a reason", self.sec)
        self.assertIn("the PR body lists the notes", self.sec)

    def test_required_findings_cannot_be_notes(self):
        self.assertIn("A `high`, or a `med` at 60 or more, is always `fix-now`", self.sec)
        self.assertIn("`rejected` is not a disposition", self.sec)
        self.assertIn("report it as open and count it in `--findings`", self.sec)
        self.assertIn("A `med` under 60 is never `fix-now`", self.sec)

    def test_fix_now_lows_are_fixed_before_the_final_argon_call(self):
        self.assertIn("Fix the `fix-now` lows after any Fable pass and before the final Argon call", self.sec)

    def test_follow_up_is_a_draft_that_claude_never_files(self):
        self.assertIn("docs/agents/ticket-template.md", self.sec)
        self.assertIn("never create the ticket", self.sec)
        self.assertIn("Follow-ups", self.sec)


class DeltaRound(unittest.TestCase):
    def setUp(self):
        self.sec = section(SKILL, "Delta round")

    def test_section_exists_and_is_one_round_outside_the_cap(self):
        self.assertTrue(self.sec, "no '## Delta round' section")
        self.assertIn("one round", self.sec)
        self.assertIn("does not count toward the cap", self.sec)

    def test_reviewer_sees_only_the_fix_diff_built_without_stash(self):
        self.assertIn("only the fix diff", self.sec)
        self.assertIn("git diff <tree1> <tree2>", self.sec)
        self.assertIn("GIT_INDEX_FILE", self.sec)

    def test_a_bad_fix_for_a_low_is_reverted_to_follow_up(self):
        self.assertIn("revert that fix", self.sec)
        self.assertIn("a fixed low's finding becomes a `follow-up`", self.sec)

    def test_runs_for_every_unseen_fix(self):
        # NFX-344: it was skipped unless a fix-now low was fixed, so fixes from the last round went unreviewed.
        for phrase in ("whenever the final tree holds a fix no reviewer has seen", "whatever its severity",
                       "however the loop ended", "the last round at the cap", "the tie-breaker",
                       "the Fable final pass", "the final Argon call", "Skip it only when there is no such fix"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, self.sec)
        self.assertNotIn("Skip it when no `fix-now` low was fixed", self.sec)

    def test_bad_high_or_med_fix_stays_open(self):
        for phrase in ("the finding of a fixed `high` or `med` is open and counted in `--findings`",
                       "never a `follow-up`"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, self.sec)
        self.assertNotIn("mark its finding `follow-up`", self.sec)

    def test_snapshot_is_taken_before_each_review(self):
        self.assertIn("Before each call that reviews the whole diff", self.sec)
        ref = read("claude", "skills", "review-loop", "references", "findings.md")
        self.assertIn("a call that only asks for evidence", ref)
        step = "rite the snapshot tree"
        self.assertLess(SKILL.index(step), SKILL.index("Call the tier's reviewer subagent with"))
        self.assertIn(step, read("claude", "skills", "review-loop", "references", "fable.md"))
        self.assertIn("The newest whose reviewer gave a report is `<tree1>`", self.sec)
        self.assertIn("if it is unknown or was written after a fix it should show, review the full diff", self.sec)
        self.assertNotIn("Before the first such fix", self.sec)

    def test_nothing_is_fixed_after_it(self):
        self.assertIn("After it, only revert", self.sec)
        self.assertNotIn("repair or revert it", RECORD)
        self.assertIn("revert it, never repair it", RECORD)
        self.assertIn("only the scratch proof list may change", RECORD)

    def test_one_delta_round_follows_the_final_argon_call(self):
        self.assertIn("the final Argon call, the delta round and Record the review follow", SKILL)
        body = section(RECORD, "Record the review")
        for step in ("final Argon call", "/via check", "testfail.py attest", "failure_modes.py check", "prove.py base-check"):
            self.assertLess(body.index(step), body.index("the delta round"), step)
        self.assertLess(body.index("the delta round"), body.index("run-check --stamp"))
        self.assertIn("the checks `references/record.md` puts before it", self.sec)
        self.assertIn("then the checks that can still ask for a fix, then the delta round", SKILL)
        for name in ("fable.md", "gemini.md"):
            with self.subTest(ref=name):
                self.assertIn("the delta round reviews it", read("claude", "skills", "review-loop", "references", name))

    def test_checks_that_ask_for_a_fix_agree_on_the_order(self):
        testfail = read("claude", "skills", "review-loop", "references", "testfail.md")
        self.assertIn("before the delta round, while a `no` can still be fixed", testfail)
        self.assertLess(self.sec.index("run `tier.py`"), self.sec.index("write `<tree2>`"))
        prove = read("claude", "skills", "review-loop", "scripts", "prove.py")
        for printed in ("passes on the base", "passes without the change"):
            with self.subTest(printed=printed):
                self.assertIn(printed, RECORD)
                self.assertIn(printed, prove)

    def test_a_check_fix_needs_a_failing_test_before_the_reviewer_call(self):
        # NFX-242: after the delta round only reverts are allowed, so a missing test must show before it.
        self.assertIn("Read `references/testfail.md` after Step 0, in Delta round and Record.", section(SKILL, "Test-fail check"))
        self.assertIn("(details: `references/findings.md`). One round with the tier's reviewer", self.sec)
        details = section(read("claude", "skills", "review-loop", "references", "findings.md"), "Delta round details")
        for phrase in ("before the reviewer call", "scripts/testfail.py delta --tree1 <tree1>", "references/testfail.md"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, details)
        self.assertIn("`testfail.py delta` before its reviewer call", RECORD)
        rules = section(read("claude", "skills", "review-loop", "references", "testfail.md"), "Before the delta round")
        for phrase in ("no failing test", "a hook, a gate, a refuse or keep rule", "write `<tree2>` again",
                       "the nearest case the check must still refuse or keep", "match each check fix to a `failing:` line", "never skip the delta round"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, rules)

    def test_the_stamp_run_tests_the_final_tree(self):
        # NFX-138: the delta round adds no suite run of its own.
        self.assertIn("No suite run here: `run-check --stamp` tests the final tree", self.sec)

    def test_runs_before_record_the_review(self):
        self.assertLess(SKILL.index("## Delta round"), SKILL.index("## Record the review"))


class FindingLog(unittest.TestCase):
    """NFX-344: SKILL.md says when to log, references/findings.md says how."""

    def test_skill_names_when_to_log(self):
        sec = section(SKILL, "Record the review (last step)")
        for phrase in ("before `--mark`", "`scripts/session_report.py finding`", "every round with none",
                       "`references/findings.md`"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, sec)

    def test_reference_holds_the_logging_rules(self):
        ref = read("claude", "skills", "review-loop", "references", "findings.md")
        for phrase in ("--none", "never quote code", "as reported", "never counts as a clean review", "say so and go on",
                       "in single quotes", "--id='H1'", "a reason that starts with `Correction:`", "Only such an entry replaces an earlier one",
                       "starts one above the highest `round`", "end each command with `|| echo \"FAILED <n>\"`", "that it finds outside a fix, is not fixed"):
            with self.subTest(phrase=phrase):
                self.assertIn(phrase, ref)

    def test_gate_doc_describes_the_delta_round(self):
        text = read("docs", "review-gate.md")
        self.assertIn("### Delta round and findings log (NFX-344)", text)
        self.assertIn("findings.jsonl", text)


class ProofCheck(unittest.TestCase):
    def test_reviewer_checks_each_proof(self):
        self.assertIn("a proof that cannot fail", SKILL)

    def test_guard_proofs_are_exempt_unless_they_are_the_only_command_proofs(self):
        step = section(SKILL, "Loop (hard cap: the tier's rounds)").split("\n3. ", 1)[0].split("\n2. ", 1)[1]
        self.assertIn("`manual:` and `guard:` proofs are exempt, but a ticket whose only command proofs are guards "
                      "is a `med`", step)


class FinalReport(unittest.TestCase):
    def test_per_finding_table_has_a_disposition_column(self):
        sec = section(SKILL, "Final report")
        self.assertIn("| ID | severity | disposition | reason or ticket draft |", sec)

    def test_existing_summary_items_stay(self):
        sec = section(SKILL, "Final report")
        self.assertIn("Gemini checks (calls made, findings, real, wrong, or why skipped)", sec)
        self.assertIn("Fable offers (made, accepted or declined, outcome)", sec)


class GoalTemplate(unittest.TestCase):
    def test_docs_hold_the_goal_condition(self):
        text = read("docs", "review-gate.md")
        self.assertIn("AC-Proof: n/n manual:0", text)
        self.assertIn("run_checks.py passes", text)
        self.assertIn("review recorded with 0 open", text)
        self.assertIn('"review recorded for tree" without "(skipped:"', text)
        self.assertIn("at most N turns", text)

    def test_readme_points_at_the_template(self):
        self.assertIn("docs/review-gate.md", read("README.md"))


if __name__ == "__main__":
    unittest.main()
