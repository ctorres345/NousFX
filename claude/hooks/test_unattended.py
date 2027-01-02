#!/usr/bin/env python3
"""Tests for unattended.py (NFX-367): the unattended rules reach a run nobody answers, and only that run.

Run: python3 -B claude/hooks/test_unattended.py
"""
import json
import os
import re
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
HOOK = os.path.join(HERE, "unattended.py")
SOURCES = ("startup", "resume", "clear", "compact")


def run(raw, value=None):
    env = {k: v for k, v in os.environ.items() if k != "VIA_UNATTENDED"}
    if value is not None:
        env["VIA_UNATTENDED"] = value
    return subprocess.run([sys.executable, "-I", "-B", HOOK], input=raw, capture_output=True, text=True, env=env)


def start(source="startup", **extra):
    return json.dumps({"session_id": "s1", "hook_event_name": "SessionStart", "source": source, **extra})


class Unattended(unittest.TestCase):
    def context(self, r):
        self.assertEqual(r.returncode, 0, r.stderr)
        out = json.loads(r.stdout)["hookSpecificOutput"]
        self.assertEqual(out["hookEventName"], "SessionStart")
        return out["additionalContext"]

    def test_every_source_gets_the_rules(self):
        for source in SOURCES:
            for value in ("1", "true", "YES", " 1 "):
                with self.subTest(source=source, value=value):
                    self.assertIn("nobody will answer", self.context(run(start(source), value)))

    def test_the_rules_cover_the_three_stops_and_keep_the_safety_blocks(self):
        text = self.context(run(start(), "1"))
        for cause, phrases in (("pause after simplify", ("phase break", "same turn")),
                               ("branch clash", ("a branch the task names wins", "Never ask about the branch")),
                               ("commit needing approval", ("plain `git commit", "Never `git -c`")),
                               ("rules it overrides", ("the PR question", "/handoff", "Fable", "Decisions made without you")),
                               ("safety blocks", ("never skip or override the review gate", "merge"))):
            for phrase in phrases:
                with self.subTest(cause=cause, phrase=phrase):
                    self.assertIn(phrase, text)

    def test_quiet_when_somebody_can_answer(self):
        for value in (None, "", "0", "false", "no", "maybe"):
            with self.subTest(value=value):
                r = run(start(), value)
                self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))

    def test_quiet_for_other_events_and_subagents(self):
        for raw in (json.dumps({"session_id": "s1", "hook_event_name": "PreToolUse"}), start(agent_id="a1")):
            with self.subTest(raw=raw):
                self.assertEqual(run(raw, "1").stdout, "")

    def test_broken_input_exits_0_silently(self):
        for raw in ("", "nope", "[]", "5", "\xff"):
            with self.subTest(raw=raw):
                r = run(raw, "1")
                self.assertEqual((r.returncode, r.stdout, r.stderr), (0, "", ""))


class ReviewLoopKeepsGoing(unittest.TestCase):
    def test_review_loop_step_0_goes_on_to_step_1_in_the_same_turn(self):
        with open(os.path.join(ROOT, "claude", "skills", "review-loop", "SKILL.md"), encoding="utf-8") as f:
            text = f.read()
        step0 = re.search(r"## Step 0.*?(?=\n## )", text, re.S).group(0)
        self.assertIn("in the same turn", step0)
        self.assertIn("not a stop", step0)


if __name__ == "__main__":
    unittest.main()
