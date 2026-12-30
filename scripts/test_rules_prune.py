#!/usr/bin/env python3
"""Tests for scripts/rules_prune.py (NFX-355): candidates, protected ranges, errors, and an unchanged tree."""
import hashlib
import io
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import rules_prune  # noqa: E402

DUP = "- Always run the full check suite before you ask about opening the pull request."
NEAR = "- Always run the full check suite before you ask about opening a pull request."
SAFE = "- Never print a secret value, not even the first characters of a key or token."


def write(root, name, text):
    path = os.path.join(root, name)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def snapshot(root):
    """Hash of every file under root (no .git): the proof that a run changed nothing."""
    out = {}
    for d, dirs, files in os.walk(root):
        dirs[:] = [x for x in dirs if x != ".git"]
        for f in files:
            p = os.path.join(d, f)
            with open(p, "rb") as fh:
                out[os.path.relpath(p, root)] = (hashlib.sha256(fh.read()).hexdigest(), os.stat(p).st_mtime_ns)
    return out


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.join(self.tmp.name, "repo")
        self.out = os.path.join(self.tmp.name, "out", "report.md")
        write(self.root, "harness/AGENTS.md", f"# Rules\n\n{DUP}\n{SAFE}\n- Wave: one fresh session per ticket.\n")
        write(self.root, "harness/overlays/claude.overlay.md", f"## Claude\n{DUP}\n")
        write(self.root, "harness/agents/helper.md", f"---\nname: helper\n---\n\n{NEAR}\n")
        write(self.root, "claude/hooks/wave_switch.py", "# hook\n")
        write(self.root, "claude/skills/big/SKILL.md", f"# Big\n\n<!-- protected -->\n{SAFE}\n{DUP}\n<!-- /protected -->\n"
                                                       "```\n" + DUP + "\n```\n" + NEAR + "\n" + "x" * 300 + "\n")
        write(self.root, "claude/skills/small/SKILL.md", f"# Small\n{DUP}\n")

    def tearDown(self):
        self.tmp.cleanup()

    def sidecar(self, text):
        write(self.root, "harness/rules-protected.toml", text)

    def run_main(self, *extra):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = rules_prune.main(["--root", self.root, "--out", self.out, "--skills", "1", *extra])
        return code, out.getvalue(), err.getvalue()

    def found(self):
        cands, _ = rules_prune.collect(self.root, 1)
        return {(c["file"], c["line"]): c for c in cands}

    def test_lists_duplicate_with_file_line_reason_bytes(self):
        c = self.found()[("harness/overlays/claude.overlay.md", 2)]
        self.assertEqual(c["reasons"], ["duplicate of harness/AGENTS.md:3"])
        self.assertEqual(c["bytes"], len(DUP.encode()) + 1)

    def test_lists_near_duplicate(self):
        c = self.found()[("claude/skills/big/SKILL.md", 10)]
        self.assertTrue(c["reasons"][0].startswith("near-duplicate ("), c["reasons"])
        self.assertIn("harness/AGENTS.md:3", c["reasons"][0])

    def test_agent_prompt_copies_never_listed(self):
        write(self.root, "harness/agents/other.md", f"{NEAR}\n{DUP}\n")
        self.assertFalse([k for k in self.found() if k[0].startswith("harness/agents/")])

    def test_copy_between_overlays_or_skills_not_listed(self):
        write(self.root, "harness/AGENTS.md", "# Rules\n")
        self.assertEqual(self.found(), {})

    def test_first_copy_is_kept(self):
        self.assertNotIn(("harness/AGENTS.md", 3), self.found())

    def test_enforced_line_listed(self):
        self.sidecar('[[enforced]]\nfile = "harness/AGENTS.md"\nstart = "- Wave:"\nby = "claude/hooks/wave_switch.py"\n'
                     'why = "hook"\n')
        c = self.found()[("harness/AGENTS.md", 5)]
        self.assertEqual(c["reasons"], ["enforced by `claude/hooks/wave_switch.py`: hook"])

    def test_enforced_by_missing_file_is_error(self):
        self.sidecar('[[enforced]]\nfile = "harness/AGENTS.md"\nstart = "- Wave:"\nby = "claude/hooks/gone.py"\n')
        code, _, err = self.run_main()
        self.assertEqual(code, 2)
        self.assertIn("gone.py", err)
        self.assertFalse(os.path.exists(self.out))

    def test_enforced_stale_anchor_is_error(self):
        self.sidecar('[[enforced]]\nfile = "harness/AGENTS.md"\nstart = "reworded"\nby = "claude/hooks/wave_switch.py"\n')
        with self.assertRaises(rules_prune.PruneError):
            rules_prune.collect(self.root, 1)

    def test_inline_protected_duplicate_never_listed(self):
        found = self.found()
        self.assertFalse([k for k in found if k[0] == "claude/skills/big/SKILL.md" and 3 <= k[1] <= 6], found)

    def test_code_fence_and_front_matter_skipped(self):
        lines = rules_prune.read_lines(os.path.join(self.root, "harness/agents/helper.md"))
        self.assertEqual([n for n, _ in rules_prune.body_lines(lines)], [5])

    def test_sidecar_start_protects_duplicate(self):
        self.sidecar(f'[[protect]]\nfile = "harness/overlays/claude.overlay.md"\nstart = "{DUP[2:30]}"\n')
        self.assertNotIn(("harness/overlays/claude.overlay.md", 2), self.found())

    def test_sidecar_section_protects_until_next_heading(self):
        name = "harness/overlays/claude.overlay.md"
        write(self.root, name, f"# A\n## Gate\n{NEAR}\n### Sub\n{NEAR}\n## Other\n{NEAR}\n")
        self.sidecar(f'[[protect]]\nfile = "{name}"\nsection = "## Gate"\n')
        keys = [k[1] for k in self.found() if k[0] == name]
        self.assertEqual(keys, [7])

    def test_section_runs_past_comment_in_code_fence(self):
        name = "harness/overlays/claude.overlay.md"
        write(self.root, name, f"# A\n## Gate\n```bash\n# a comment\n```\n{NEAR}\n## Other\n{NEAR}\n")
        self.sidecar(f'[[protect]]\nfile = "{name}"\nsection = "## Gate"\n')
        self.assertEqual([k[1] for k in self.found() if k[0] == name], [8])

    def test_copy_of_protected_shared_rule_still_listed(self):
        self.sidecar('[[protect]]\nfile = "harness/AGENTS.md"\nstart = "Always run"\n')
        found = self.found()
        self.assertNotIn(("harness/AGENTS.md", 3), found)
        self.assertEqual(found[("harness/overlays/claude.overlay.md", 2)]["reasons"], ["duplicate of harness/AGENTS.md:3"])

    def test_start_only_range_covers_wrapped_list_item(self):
        name = "harness/overlays/claude.overlay.md"
        write(self.root, name, f"# C\n- Gate rule starts here and\n  {DUP[2:]}\n{NEAR}\n")
        self.sidecar(f'[[protect]]\nfile = "{name}"\nstart = "Gate rule starts"\n')
        self.assertEqual([k[1] for k in self.found() if k[0] == name], [4])

    def test_partial_enforced_says_partly(self):
        self.sidecar('[[enforced]]\nfile = "harness/AGENTS.md"\nstart = "- Wave:"\nby = "claude/hooks/wave_switch.py"\n'
                     'partial = true\n')
        self.assertEqual(self.found()[("harness/AGENTS.md", 5)]["reasons"],
                         ["partly enforced by `claude/hooks/wave_switch.py`"])

    def test_unclosed_marker_is_error(self):
        write(self.root, "harness/overlays/claude.overlay.md", f"## Claude\n<!-- protected -->\n{DUP}\n")
        code, _, err = self.run_main()
        self.assertEqual(code, 2)
        self.assertIn("claude.overlay.md:2: protected marker is never closed", err)
        self.assertFalse(os.path.exists(self.out))

    def test_stray_close_and_nested_open_are_errors(self):
        for text in ("<!-- /protected -->\n", "<!-- protected -->\n<!-- protected -->\n<!-- /protected -->\n"):
            write(self.root, "harness/AGENTS.md", text)
            with self.assertRaises(rules_prune.PruneError):
                rules_prune.collect(self.root, 1)

    def test_marker_inside_code_fence_is_an_example(self):
        write(self.root, "harness/overlays/claude.overlay.md", f"## Claude\n```\n<!-- protected -->\n```\n{DUP}\n")
        self.assertIn(("harness/overlays/claude.overlay.md", 5), self.found())

    def test_section_anchor_at_another_level_is_error(self):
        write(self.root, "harness/overlays/claude.overlay.md", f"# C\n### Gate\n{DUP}\n")
        self.sidecar('[[protect]]\nfile = "harness/overlays/claude.overlay.md"\nsection = "## Gate"\n')
        with self.assertRaises(rules_prune.PruneError):
            rules_prune.collect(self.root, 1)

    def test_stale_sidecar_anchor_is_error(self):
        write(self.root, "harness/AGENTS.md", f"# Rules\n{DUP}\n{NEAR}\n")
        matches_nothing = 'start = "no such line"'
        matches_two_lines = 'start = "Always run"'
        not_a_heading = 'section = "Always run the full check suite before you ask about opening the"'
        cases = (matches_nothing, matches_two_lines, not_a_heading)
        for body in cases:
            self.sidecar(f'[[protect]]\nfile = "harness/AGENTS.md"\n{body}\n')
            with self.assertRaises(rules_prune.PruneError, msg=body):
                rules_prune.collect(self.root, 1)

    def test_sidecar_end_before_start_is_error(self):
        self.sidecar('[[protect]]\nfile = "harness/AGENTS.md"\nstart = "Never print"\nend = "Always run"\n')
        with self.assertRaises(rules_prune.PruneError):
            rules_prune.collect(self.root, 1)

    def test_sidecar_missing_file_is_error(self):
        self.sidecar('[[protect]]\nfile = "harness/nope.md"\nstart = "x"\n')
        with self.assertRaises(rules_prune.PruneError):
            rules_prune.collect(self.root, 1)

    def test_largest_skills_only(self):
        files = [rules_prune.rel(p, self.root) for p in rules_prune.source_files(self.root, 1)]
        self.assertIn("claude/skills/big/SKILL.md", files)
        self.assertNotIn("claude/skills/small/SKILL.md", files)

    def test_report_written_and_tree_unchanged(self):
        before = snapshot(self.root)
        code, out, _ = self.run_main()
        self.assertEqual(code, 0, out)
        self.assertEqual(snapshot(self.root), before)
        with open(self.out, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("`harness/overlays/claude.overlay.md:2`", text)
        self.assertIn("Nothing was cut", text)

    def test_report_inside_repo_refused(self):
        self.out = os.path.join(self.root, "report.md")
        code, _, err = self.run_main()
        self.assertEqual(code, 2)
        self.assertFalse(os.path.exists(self.out))

    def test_default_out_never_overwrites(self):
        old = os.environ.get("NOUSFX_REPORT_ROOT")
        os.environ["NOUSFX_REPORT_ROOT"] = self.tmp.name
        try:
            first = rules_prune.default_out("2026-12-30")
            self.assertTrue(first.startswith(os.path.realpath(self.tmp.name)), first)
            write(os.path.dirname(first), os.path.basename(first), "kept")
            self.assertTrue(rules_prune.default_out("2026-12-30").endswith("2026-12-30-2.md"))
        finally:
            if old is None:
                del os.environ["NOUSFX_REPORT_ROOT"]
            else:
                os.environ["NOUSFX_REPORT_ROOT"] = old


class RealTree(unittest.TestCase):
    def test_repo_sidecar_valid_and_run_leaves_tree_unchanged(self):
        before = snapshot(ROOT)
        with tempfile.TemporaryDirectory() as tmp, redirect_stdout(io.StringIO()):
            code = rules_prune.main(["--out", os.path.join(tmp, "r.md")])
        self.assertEqual(code, 0)
        self.assertEqual(snapshot(ROOT), before)

    def test_every_protect_range_keeps_out_a_line_that_would_be_listed(self):
        side = rules_prune.load_sidecar(ROOT)
        hook = "claude/hooks/wave_switch.py"
        extra = ""
        for p in side["protect"]:
            anchor = (p.get("section") or p["start"]).replace("\\", "\\\\").replace('"', '\\"')
            extra += f'[[enforced]]\nfile = "{p["file"]}"\nstart = "{anchor}"\nby = "{hook}"\n\n'
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(ROOT, rules_prune.SIDECAR), encoding="utf-8") as f:
                real = f.read()
            guarded, bare = os.path.join(tmp, "guarded.toml"), os.path.join(tmp, "bare.toml")
            write(tmp, "guarded.toml", real + "\n" + extra)
            write(tmp, "bare.toml", extra)
            skills = 50
            listed_guarded = [c for c in rules_prune.collect(ROOT, skills, guarded)[0]
                              if any(r.startswith(f"enforced by `{hook}`") for r in c["reasons"])]
            listed_bare = [c for c in rules_prune.collect(ROOT, skills, bare)[0]
                           if any(r.startswith(f"enforced by `{hook}`") for r in c["reasons"])]
        self.assertEqual(listed_guarded, [c for c in listed_guarded if "one fresh session" in c["text"]])
        self.assertGreaterEqual(len(listed_bare), len(side["protect"]))

    def test_gate_secret_approval_lines_of_todays_rules_never_listed(self):
        cands, _ = rules_prune.collect(ROOT, 5)
        texts = " ".join(c["text"] for c in cands)
        for phrase in ("review-gate.py", "never open or print", "deploy it", "is blocked by", "Fable agents",
                       "needed approval", "--allow-branch", "never create one"):
            self.assertNotIn(phrase, texts, phrase)


if __name__ == "__main__":
    unittest.main()
