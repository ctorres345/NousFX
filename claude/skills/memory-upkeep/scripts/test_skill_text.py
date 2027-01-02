#!/usr/bin/env python3
"""Tests for the memory-upkeep skill's quality bar (NFX-364). Run: python3 -B claude/skills/memory-upkeep/scripts/test_skill_text.py

Reads the real claude/skills/memory-upkeep/SKILL.md and checks that step 3 states the three-part bar and the
"same lesson in 2+ notes" step with credit, and that a delete is applied only on a yes to its own line.
"""
import os
import re
import sys
import unittest

sys.dont_write_bytecode = True

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))))
SKILL = os.path.join(ROOT, "claude", "skills", "memory-upkeep", "SKILL.md")


def section(title):
    with open(SKILL, encoding="utf-8") as f:
        src = f.read()
    m = re.search(rf"^## {re.escape(title)}\n(.*?)(?=^## |\Z)", src, re.S | re.M)
    assert m, f"no ## {title} section"
    return m.group(1)


class QualityBar(unittest.TestCase):
    def test_step_3_states_the_three_part_bar_with_credit(self):
        step = section("3. Verify and propose")
        for part in ("high-signal", "high-frequency", "high-impact"):
            self.assertIn(f"**{part}**", step)
        self.assertIn("github.com/poteto/brainmaxxing", step)
        self.assertIn("MIT", step)

    def test_low_value_notes_are_a_delete_proposal_not_an_action(self):
        step = section("3. Verify and propose")
        self.assertRegex(step, r"\*\*Delete \(low value\)\*\*: a note that meets none of the three")
        self.assertIn("its own line", step)

    def test_a_lesson_in_two_or_more_notes_becomes_a_ticket_draft(self):
        step = section("3. Verify and propose")
        self.assertRegex(step, r"\*\*Distill\*\*: the same lesson in 2 or more notes")
        self.assertIn("references/retro.md", step)
        self.assertIn("A lesson in one note only is not distilled", step)
        self.assertIn("Draft only", step)

    def test_a_delete_needs_a_yes_to_its_own_line(self):
        step = section("4. Apply on yes")
        self.assertIn("A delete needs a yes to its own line", step)
        self.assertIn("does not cover a delete", step)


if __name__ == "__main__":
    unittest.main()
