#!/usr/bin/env python3
"""Tests for the reflect skill (NFX-363). Run: python3 -B scripts/test_reflect_skill.py

Reads the real claude/skills/reflect/SKILL.md and checks the routing order, the ban on editing rules and skills,
the duplicate and durability guards, the memory check before and after, the credit and the 4-line summary.
"""
import os
import re
import sys
import unittest

sys.dont_write_bytecode = True

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SKILL = os.path.join(ROOT, "claude", "skills", "reflect", "SKILL.md")
CHECK = "~/.agents/skills/memory-upkeep/scripts/check_memory.py"


def text():
    with open(SKILL, encoding="utf-8") as f:
        return f.read()


def section(src, prefix):
    """The text under the `## ` heading that starts with prefix, up to the next `## `."""
    m = re.search(rf"^## {re.escape(prefix)}[^\n]*\n(.*?)(?=^## |\Z)", src, re.S | re.M)
    assert m, f"no ## {prefix} section"
    return m.group(1)


class ReflectSkill(unittest.TestCase):
    def test_frontmatter_names_the_skill_and_when_to_use_it(self):
        m = re.match(r"---\nname: (.+)\ndescription: (.+)\n", text())
        self.assertTrue(m, "frontmatter must start with name and description")
        self.assertEqual(m.group(1), "reflect")
        self.assertIn("Use when", m.group(2))
        self.assertIn("no ticket", m.group(2))

    def test_routing_order_is_check_then_memory_then_skill(self):
        route = section(text(), "3. Route")
        steps = re.findall(r"^(\d)\. \*\*(.+?)\*\* Then it becomes a \*\*(.+?)\*\*", route, re.M)
        self.assertEqual([s[0] for s in steps], ["1", "2", "3"], "three numbered routing steps")
        self.assertIn("check, a test or a script", steps[0][1])
        self.assertEqual(steps[0][2], "ticket draft")
        self.assertIn("project", steps[1][1])
        self.assertEqual(steps[1][2], "memory note")
        self.assertIn("skill", steps[2][1])
        self.assertEqual(steps[2][2], "ticket draft")

    def test_rules_and_skills_are_never_edited(self):
        route = section(text(), "3. Route")
        self.assertIn("**Never edit rules or skills from this skill**", route)
        for name in ("CLAUDE.md", "AGENTS.md"):
            self.assertIn(name, route)

    def test_tickets_are_filed_only_on_yes_with_triage_labels(self):
        route = section(text(), "3. Route")
        self.assertIn("file it only after the user says yes to that draft", route)
        for needle in ("needs-triage", "agent-filed", "never `ready-for-agent`", "similar open ticket"):
            self.assertIn(needle, route)

    def test_existing_notes_are_read_and_updated_first(self):
        src = text()
        self.assertIn("MEMORY.md", section(src, "1. Read"))
        notes = section(src, "4. Write")
        self.assertIn("**One note per subject**", notes)
        self.assertIn("update it", notes)
        self.assertIn("Six or more words", notes)

    def test_durability_test_and_skip_list(self):
        find = section(text(), "2. Find")
        self.assertIn("durability test: would this help a different task", find)
        for needle in ("memory note", "CLAUDE.md", "git history"):
            self.assertIn(needle, find)

    def test_memory_check_runs_before_and_after(self):
        src = text()
        self.assertIn(f"{CHECK} <project folder> --json", section(src, "1. Read"))
        after = section(src, "4. Write")
        self.assertIn("run the check from step 1 again", after)
        self.assertIn("before", after)

    def test_check_exit_codes_match_check_memory(self):
        """The skill's reading of check_memory.py's contract: 0 and 1 are normal, 2 and 3 mean it did not run."""
        read = section(text(), "1. Read")
        self.assertIn("Exit 0 means no findings and exit 1 means findings", read)
        self.assertIn("Exit 2 or 3: the check could not run", read)
        self.assertIn("`memory-missing`", read)
        self.assertIn("plus `/memory`", read)
        with open(os.path.join(ROOT, "claude", "skills", "memory-upkeep", "SKILL.md"), encoding="utf-8") as f:
            upkeep = f.read()
        self.assertIn("Exit 0 means no findings, 1 means findings, 2 a usage error, 3 that it could not run", upkeep)

    def test_after_check_covers_index_findings(self):
        after = section(text(), "4. Write")
        self.assertIn("including those on `MEMORY.md`", after)
        self.assertIn("kind, its file and its evidence with the numbers taken out", after)

    def test_no_brain_folder_and_not_run_by_after_merge(self):
        src = text()
        self.assertIn("drops the `brain/` folder", src)
        self.assertIn("`after-merge` never calls it", src)

    def test_credit_names_upstream_and_license(self):
        src = text()
        for needle in ("brainmaxxing", "Lauren Tan", "MIT", "github.com/poteto/brainmaxxing", "ec4d8e4"):
            self.assertIn(needle, src)

    def test_summary_has_four_lines(self):
        summary = section(text(), "5. Summary")
        m = re.search(r"```\n(.*?)```", summary, re.S)
        self.assertIsNotNone(m, "the summary needs a code block")
        block = m.group(1)
        labels = re.findall(r"^- (\w+):", block, re.M)
        self.assertEqual(labels, ["Memory", "Tickets", "Skipped", "Check"])
        self.assertEqual(len(block.strip().splitlines()), 4)


if __name__ == "__main__":
    unittest.main()
