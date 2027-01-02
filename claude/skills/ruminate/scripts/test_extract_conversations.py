#!/usr/bin/env python3
"""Tests for extract_conversations.py (NFX-362). Run: python3 -B -m unittest claude/skills/ruminate/scripts/test_extract_conversations.py"""
import contextlib
import io
import json
import os
import stat
import subprocess
import sys
import tempfile
import time
import unittest

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import extract_conversations as ec  # noqa: E402

SKILL = os.path.join(os.path.dirname(HERE), "SKILL.md")
FAKE_KEY = "ghp_" + "a1B2" * 9


def user(text, ts="2026-12-10T15:00:00Z", **extra):
    return dict(type="user", timestamp=ts, gitBranch="cesar/NFX-12", message={"role": "user", "content": text}, **extra)


def assistant(blocks, ts="2026-12-10T15:00:05Z"):
    return dict(type="assistant", timestamp=ts, message={"role": "assistant", "content": blocks})


FIXTURE = [
    user("Please stop adding em dashes to my docs, I asked before."),
    assistant([{"type": "thinking", "thinking": "secret plan that should never show"},
               {"type": "text", "text": "Understood, I will use commas instead of dashes."},
               {"type": "tool_use", "id": "t1", "name": "Bash", "input": {"command": "rm -rf build-output-dir"}}]),
    user([{"type": "tool_result", "tool_use_id": "t1", "content": "TOOL OUTPUT SHOULD NOT APPEAR"}]),
    "this line is not json {",
    "[1, 2, 3]",
    user("<system-reminder>only a reminder that nobody typed</system-reminder>"),
    user("<command-name>/clear</command-name><command-message>clear</command-message>"),
    user("Meta line that the harness injected, not Cesar.", isMeta=True),
    user("Subagent prompt written by Claude, not Cesar.", isSidechain=True),
    user("This session is being continued from a previous conversation summary.", isCompactSummary=True),
    dict(type="summary", summary="A summary line that should be skipped entirely."),
    user("My token is %s so please keep it out of notes." % FAKE_KEY, ts="2026-12-12T15:00:00Z"),
    user("Old message from November that the range may drop.", ts="2026-11-01T15:00:00Z"),
]


def write_jsonl(folder, name, rows):
    os.makedirs(folder, exist_ok=True)
    path = os.path.join(folder, name)
    with open(path, "w", encoding="utf-8") as f:
        for r in rows:
            f.write((r if isinstance(r, str) else json.dumps(r)) + "\n")
    return path


def run(argv):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = ec.main(argv)
    return code, out.getvalue(), err.getvalue()


def git(*args):
    subprocess.run(["git", *args], check=True, capture_output=True)


class Base(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.root = os.path.realpath(self.tmp.name)
        self.repo = os.path.join(self.root, "code", "App")
        git("init", "-q", self.repo)
        self.projects = os.path.join(self.root, "cc-projects")
        self.src = os.path.join(self.projects, ec.slug(self.repo))
        write_jsonl(self.src, "11111111-aaaa.jsonl", FIXTURE)
        self.out = os.path.join(self.root, "releases", "ruminate", "2027-01-01")

    def tearDown(self):
        self.tmp.cleanup()

    def args(self, *extra):
        return ["--repo", self.repo, "--projects-root", self.projects, "--out", self.out, *extra]

    def extract_all(self, *extra):
        code, out, err = run(self.args(*extra))
        self.assertEqual(code, 0, err)
        summary = json.loads(out)
        text = ""
        for b in summary["batches"]:
            with open(b["manifest"], encoding="utf-8") as f:
                for path in f.read().split():
                    with open(path, encoding="utf-8") as g:
                        text += g.read()
        return summary, text


class KeepsOnlyTypedText(Base):
    def test_user_and_assistant_text_kept(self):
        _, text = self.extract_all()
        self.assertIn("[USER 2026-12-10]: Please stop adding em dashes", text)
        self.assertIn("[ASSISTANT]: Understood, I will use commas", text)

    def test_tool_calls_results_thinking_and_noise_skipped(self):
        summary, text = self.extract_all()
        for gone in ("rm -rf", "TOOL OUTPUT", "secret plan", "only a reminder", "/clear", "Meta line",
                     "Subagent prompt", "continued from a previous", "A summary line"):
            self.assertNotIn(gone, text)
        self.assertEqual(summary["bad_lines"], 2)

    def test_header_names_session_branch_and_ticket(self):
        _, text = self.extract_all()
        self.assertTrue(text.startswith("# session 11111111-aaaa | 2026-11-01 to 2026-12-12 | branch cesar/NFX-12 | ticket NFX-12"), text[:120])

    def test_key_cut_by_the_length_cap_still_redacted(self):
        write_jsonl(self.src, "33333333-cccc.jsonl", [user("y" * (ec.USER_CAP - 10) + " " + FAKE_KEY)])
        _, text = self.extract_all()
        self.assertNotIn(FAKE_KEY[:9], text)

    def test_private_key_block_redacted_whole(self):
        body = "MIIEvQIBADANBgkqhkiG9w0BAQEFAASC"
        pem = "-----BEGIN RSA PRIVATE KEY-----\n%s\n%s\n-----END RSA PRIVATE KEY-----" % (body, body[::-1])
        write_jsonl(self.src, "44444444-dddd.jsonl", [user("Here is the key I pasted:\n" + pem + "\nthanks")])
        _, text = self.extract_all()
        self.assertNotIn(body, text)
        self.assertNotIn(body[::-1], text)
        self.assertIn("pasted:\n[redacted]\nthanks", text)

    def test_secret_shaped_strings_redacted(self):
        _, text = self.extract_all()
        self.assertNotIn(FAKE_KEY, text)
        self.assertIn("My token is [redacted] so", text)


class DateRange(Base):
    def test_from_drops_older_messages(self):
        _, text = self.extract_all("--from", "2026-12-01")
        self.assertNotIn("Old message from November", text)
        self.assertIn("em dashes", text)

    def test_to_drops_newer_messages(self):
        _, text = self.extract_all("--to", "2026-12-10")
        self.assertNotIn("My token is", text)
        self.assertIn("em dashes", text)

    def test_from_and_to_same_day(self):
        _, text = self.extract_all("--from", "2026-12-12", "--to", "2026-12-12")
        self.assertIn("My token is", text)
        self.assertNotIn("em dashes", text)

    def test_range_with_nothing_in_it_exits_3(self):
        code, _, _ = run(self.args("--from", "2027-06-01"))
        self.assertEqual(code, 3)

    def test_no_message_in_range_exits_3_and_leaves_no_folder(self):
        code, _, _ = run(self.args("--to", "2026-01-01"))
        self.assertEqual(code, 3)
        self.assertFalse(os.path.exists(self.out))

    def test_from_after_to_refused(self):
        code, _, err = run(self.args("--from", "2026-12-12", "--to", "2026-12-01"))
        self.assertEqual(code, 2)
        self.assertFalse(os.path.exists(self.out))


class ByteCap(Base):
    def test_batches_stay_under_cap_and_big_chats_split(self):
        rows = [user("Long correction number %d: " % i + "x" * 2900, ts="2026-12-1%dT10:00:00Z" % (i % 10))
                for i in range(40)]
        write_jsonl(self.src, "22222222-bbbb.jsonl", rows)
        cap = 20_000
        summary, text = self.extract_all("--max-batch-bytes", str(cap))
        self.assertGreater(len(summary["batches"]), 3)
        for b in summary["batches"]:
            self.assertLessEqual(b["bytes"], cap)
        names = os.listdir(os.path.join(self.out, "conversations"))
        self.assertTrue(any("_part2" in n for n in names), names)
        self.assertEqual(text.count("# session 22222222-bbbb"), len([n for n in names if "22222222" in n]))

    def test_tiny_cap_refused(self):
        code, _, _ = run(self.args("--max-batch-bytes", "100"))
        self.assertEqual(code, 2)


class SafeTempFolder(Base):
    @unittest.skipIf(os.name == "nt", "POSIX modes")
    def test_files_are_0600_and_folders_0700(self):
        self.extract_all()
        for dirpath, dirs, files in os.walk(self.out):
            self.assertEqual(stat.S_IMODE(os.stat(dirpath).st_mode), 0o700, dirpath)
            for name in files:
                self.assertEqual(stat.S_IMODE(os.stat(os.path.join(dirpath, name)).st_mode), 0o600, name)

    def test_out_dir_inside_git_refused(self):
        repo = os.path.join(self.root, "repo")
        os.makedirs(os.path.join(repo, ".git"))
        self.out = os.path.join(repo, "tmp")
        code, _, err = run(self.args())
        self.assertEqual(code, 2)
        self.assertIn("inside a git checkout", err)
        self.assertFalse(os.path.exists(self.out))

    def test_default_out_dir_is_under_report_root(self):
        os.environ["NOUSFX_REPORT_ROOT"] = os.path.join(self.root, "rel")
        try:
            code, out, err = run(["--repo", self.repo, "--projects-root", self.projects])
        finally:
            del os.environ["NOUSFX_REPORT_ROOT"]
        self.assertEqual(code, 0, err)
        got = json.loads(out)["out_dir"]
        self.assertEqual(os.path.dirname(got), os.path.join(self.root, "rel", "App", "ruminate"))

    def test_non_empty_out_dir_refused(self):
        os.makedirs(self.out)
        open(os.path.join(self.out, "keep.txt"), "w").close()
        code, _, _ = run(self.args())
        self.assertEqual(code, 2)

    def test_cleanup_deletes_only_marked_folders(self):
        self.extract_all()
        other = os.path.join(self.root, "not-ours")
        os.makedirs(other)
        self.assertEqual(run(["--cleanup", other])[0], 2)
        self.assertTrue(os.path.isdir(other))
        self.assertEqual(run(["--cleanup", self.out])[0], 0)
        self.assertFalse(os.path.exists(self.out))

    def test_clean_stale_runs_even_when_nothing_is_in_range(self):
        old = os.path.join(os.path.dirname(self.out), "2026-12-01")
        os.makedirs(old)
        open(os.path.join(old, ec.MARKER), "w").close()
        past = time.time() - 2 * 24 * 3600
        os.utime(os.path.join(old, ec.MARKER), (past, past))
        self.assertEqual(run(self.args("--from", "2027-06-01"))[0], 3)
        self.assertFalse(os.path.exists(old))

    def test_clean_stale_removes_old_marked_siblings_only(self):
        parent = os.path.dirname(self.out)
        old, fresh, foreign = (os.path.join(parent, n) for n in ("2026-12-01", "2026-12-31", "notes"))
        for d in (old, fresh, foreign):
            os.makedirs(d)
        for d in (old, fresh):
            open(os.path.join(d, ec.MARKER), "w").close()
        past = time.time() - 2 * 24 * 3600
        os.utime(os.path.join(old, ec.MARKER), (past, past))
        self.extract_all()
        self.assertFalse(os.path.exists(old))
        self.assertTrue(os.path.isdir(fresh))
        self.assertTrue(os.path.isdir(foreign))


class RepoSources(Base):
    def test_reads_main_listed_and_app_worktrees_only(self):
        git("-C", self.repo, "-c", "user.name=t", "-c", "user.email=t@t", "commit", "-q", "--allow-empty", "-m", "init")
        elsewhere = os.path.join(self.root, "wt-elsewhere")
        git("-C", self.repo, "worktree", "add", "-q", elsewhere)
        base = ec.slug(self.repo)
        write_jsonl(os.path.join(self.projects, ec.slug(elsewhere)), "wt1.jsonl", FIXTURE)
        write_jsonl(os.path.join(self.projects, base + "--claude-worktrees-calm-fox"), "wt2.jsonl", FIXTURE)
        write_jsonl(os.path.join(self.projects, base + "Old"), "other.jsonl", FIXTURE)
        main, trees = ec.checkouts(elsewhere)
        self.assertEqual(main, self.repo)
        found = sorted(os.path.basename(p) for p in ec.repo_sources(main, trees, self.projects))
        self.assertEqual(found, sorted([base, base + "--claude-worktrees-calm-fox", ec.slug(elsewhere)]))
        self.repo = elsewhere
        summary, _ = self.extract_all()
        self.assertEqual(summary["conversations"], 3)

    def test_outside_git_refused(self):
        self.repo = os.path.join(self.root, "plain")
        os.makedirs(self.repo)
        code, _, err = run(self.args())
        self.assertEqual(code, 2)
        self.assertIn("not inside a git checkout", err)


class SkillText(unittest.TestCase):
    """The SKILL.md promises the ticket makes (NFX-362)."""

    def setUp(self):
        with open(SKILL, encoding="utf-8") as f:
            self.text = f.read()

    def test_frontmatter(self):
        self.assertTrue(self.text.startswith("---\nname: ruminate\ndescription: "))
        self.assertIn("Use when", self.text.split("\n")[2])

    def test_yes_per_line_before_any_write(self):
        self.assertIn("Nothing is written until Cesar answers. Apply only the lines he says yes to", self.text)
        self.assertIn("Write to memory, the ledger or Jira without Cesar's yes per line.", self.text)
        for place in ("memory", "watch add", "Jira"):
            self.assertIn(place, self.text)

    def test_two_plus_bar_and_one_offs(self):
        self.assertIn("2 or more", self.text)
        self.assertIn("one-off", self.text)

    def test_helpers_capped_and_script_named(self):
        self.assertIn("at most 3", self.text)
        self.assertIn("~/.agents/skills/ruminate/scripts/extract_conversations.py", self.text)
        self.assertIn("--cleanup", self.text)

    def test_never_edits_rules_or_skills_and_credits_upstream(self):
        self.assertIn("Never edit rules or skills", self.text)
        self.assertIn("brainmaxxing", self.text)


if __name__ == "__main__":
    unittest.main()
