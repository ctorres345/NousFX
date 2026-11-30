#!/usr/bin/env python3
"""Tests for check_memory.py (NFX-79). Run: python3 -B claude/skills/memory-upkeep/scripts/test_check_memory.py

Each test builds a temp home (with a memory folder and a transcript beside it) and a temp git repo.
"""
import contextlib
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

sys.dont_write_bytecode = True
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import check_memory  # noqa: E402

OPENED = []
RECORD = [False]


def _audit(event, args):
    if RECORD[0] and event == "open" and isinstance(args[0], str):
        OPENED.append(os.path.realpath(args[0]))


sys.addaudithook(_audit)

DUP = "Always run the review loop before opening a pull request on this repo."


def write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def note(name, text):
    return f"---\nname: {name}\ndescription: x\n---\n\n{text}\n"


CLEAN_ENV = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
CLEAN_ENV.update(GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM="1")


def sh(cwd, *args):
    return subprocess.run(args, cwd=cwd, check=True, capture_output=True, text=True, env=CLEAN_ENV).stdout.strip()


class Fixture(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.home = os.path.join(self.tmp, "home")
        self.repo = os.path.join(self.tmp, "repo")
        os.makedirs(self.repo)
        sh(self.repo, "git", "init", "-q", "-b", "main")
        sh(self.repo, "git", "config", "user.email", "t@example.com")
        sh(self.repo, "git", "config", "user.name", "t")
        write(os.path.join(self.repo, "scripts", "kept.py"), "def keep_me():\n    pass\n")
        write(os.path.join(self.repo, ".gitignore"), "out/\n.claude/\n")
        sh(self.repo, "git", "add", ".")
        sh(self.repo, "git", "commit", "-q", "-m", "one")
        self.first = sh(self.repo, "git", "rev-parse", "--short", "HEAD")
        sh(self.repo, "git", "commit", "-q", "--allow-empty", "-m", "two")
        sh(self.repo, "git", "checkout", "-q", "-b", "cesar/NFX-1")
        self.project_dir = os.path.join(self.home, ".claude", "projects", check_memory.slug(self.repo))
        self.mem = os.path.join(self.project_dir, "memory")
        self.note = os.path.join(self.home, ".local", "state", "nousfx", "handoffs", check_memory.slug(self.repo) + ".md")
        self.note_rel = "handoffs/" + os.path.basename(self.note)  # the shared note since NFX-319
        # A transcript beside memory/: the script must never open it.
        write(os.path.join(self.project_dir, "abc.jsonl"), '{"never": "read"}\n')

    def memory(self, index, notes):
        write(os.path.join(self.mem, "MEMORY.md"), index)
        for name, text in notes.items():
            write(os.path.join(self.mem, name), note(name[:-3], text))

    def stale_handoff(self):
        self.handoff(f"# Handoff: demo (2026-11-01, main, {self.first})")

    def handoff(self, header, legacy=False, old=False):
        """The shared note (NFX-319); old=True the one beside memory/ (NFX-158); legacy=True the repo's .claude/ one."""
        if legacy:
            path = os.path.join(self.repo, ".claude", "handoff.md")
        else:
            path = os.path.join(self.project_dir, "handoff.md") if old else self.note
        write(path, header + "\n\n## Goal\nx\n")
        if path == self.note:
            os.chmod(os.path.dirname(path), 0o700)
            os.chmod(path, 0o600)

    def run_json(self, *extra):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = check_memory.main([self.repo, "--json", "--home", self.home, *extra])
        return code, json.loads(out.getvalue())

    def kinds(self):
        code, data = self.run_json()
        return {(f["kind"], f["file"]) for f in data["projects"][0]["findings"]}, data

    def broken_memory(self):
        self.memory(
            "- [Kept](kept.md) — ok\n- [Gone](gone.md) — dangling\n- [Dup A](dup-a.md) — a\n- [Dup B](dup-b.md) — b\n",
            {"kept.md": "Use `scripts/kept.py` and `keep_me()` on branch `cesar/NFX-1`.",
             "deleted.md": "The check lives in `scripts/removed.py`.",
             "dup-a.md": DUP + " First note.",
             "dup-b.md": "Second note. " + DUP})


class Findings(Fixture):
    def test_all_four_memory_problems_are_listed_with_evidence(self):
        self.broken_memory()
        found, data = self.kinds()
        self.assertIn(("index-dangling", "MEMORY.md"), found)
        self.assertIn(("index-unlisted", "deleted.md"), found)
        self.assertIn(("stale-path", "deleted.md"), found)
        self.assertIn(("duplicate", "dup-a.md"), found)
        for f in data["projects"][0]["findings"]:
            self.assertTrue(f["evidence"])
        evidence = " ".join(f["evidence"] for f in data["projects"][0]["findings"])
        self.assertIn("gone.md", evidence)
        self.assertIn("scripts/removed.py", evidence)
        self.assertIn("dup-b.md", evidence)

    def test_live_paths_symbols_and_branches_are_not_reported(self):
        self.broken_memory()
        found, _ = self.kinds()
        self.assertFalse([k for k in found if k[1] == "kept.md"])

    def test_deleted_branch_and_symbol_are_reported(self):
        self.memory("- [A](a.md) — a\n", {"a.md": "Work on branch `cesar/NFX-9`; call `gone_func()` first."})
        found, _ = self.kinds()
        self.assertEqual(found, {("stale-branch", "a.md"), ("stale-symbol", "a.md")})

    def test_placeholders_slash_commands_and_ignored_paths_are_skipped(self):
        self.memory("- [A](a.md) — a\n", {"a.md": "Run `/goal`, name it `cesar/DEM-n`, see `docs/...`, build to `out/app.apk`."})
        found, _ = self.kinds()
        self.assertEqual(found, set())

    def test_index_over_200_lines(self):
        self.memory("- [A](a.md) — a\n" + "x\n" * 200, {"a.md": "fine"})
        found, _ = self.kinds()
        self.assertIn(("index-too-long", "MEMORY.md"), found)

    def test_stale_handoff_header(self):
        self.memory("- [A](a.md) — a\n", {"a.md": "fine"})
        self.stale_handoff()
        found, data = self.kinds()
        self.assertIn(("handoff-branch", self.note_rel), found)
        self.assertIn(("handoff-sha", self.note_rel), found)
        self.assertEqual(data["projects"][0]["handoff"], self.note_rel)

    def test_legacy_handoff_is_checked_and_flagged(self):
        self.memory("- [A](a.md) — a\n", {"a.md": "fine"})
        self.handoff(f"# Handoff: demo (2026-11-01, main, {self.first})", legacy=True)
        found, data = self.kinds()
        self.assertIn(("handoff-legacy", ".claude/handoff.md"), found)
        self.assertIn(("handoff-sha", ".claude/handoff.md"), found)
        self.assertEqual(data["projects"][0]["handoff"], ".claude/handoff.md")

    def test_handoff_beside_memory_wins_over_legacy(self):
        self.memory("- [A](a.md) — a\n", {"a.md": "fine"})
        self.handoff("no header in the old copy", legacy=True)
        self.stale_handoff()
        found, data = self.kinds()
        self.assertEqual(data["projects"][0]["handoff"], self.note_rel)
        self.assertIn(("handoff-legacy", ".claude/handoff.md"), found)  # a leftover copy drifts: flag it
        self.assertNotIn("handoff-header", {k for k, _ in found})  # but it is not the note that is read

    def test_current_handoff_header_is_clean(self):
        head = sh(self.repo, "git", "rev-parse", "--short", "HEAD")
        self.memory("- [A](a.md) — a\n", {"a.md": "fine"})
        self.handoff(f"# Handoff: demo (2026-11-01, cesar/NFX-1, {head})")
        found, _ = self.kinds()
        self.assertEqual(found, set())

    def test_handoff_neutral_new_wins_and_the_old_beside_memory_is_flagged(self):
        self.memory("- [A](a.md) — a\n", {"a.md": "fine"})
        head = sh(self.repo, "git", "rev-parse", "--short", "HEAD")
        self.handoff(f"# Handoff: demo (2026-11-01, main, {self.first})", old=True)
        self.handoff(f"# Handoff: demo (2026-11-30, cesar/NFX-1, {head})")
        found, data = self.kinds()
        self.assertEqual(data["projects"][0]["handoff"], self.note_rel)
        self.assertIn(("handoff-legacy-claude", "handoff.md"), found)
        self.assertNotIn("handoff-sha", {k for k, _ in found})

    def test_handoff_neutral_reads_the_old_one_only_when_the_new_is_missing(self):
        self.memory("- [A](a.md) — a\n", {"a.md": "fine"})
        self.handoff(f"# Handoff: demo (2026-11-01, main, {self.first})", old=True)
        found, data = self.kinds()
        self.assertEqual(data["projects"][0]["handoff"], "handoff.md")
        self.assertIn(("handoff-legacy-claude", "handoff.md"), found)
        self.assertIn(("handoff-sha", "handoff.md"), found)

    def test_handoff_neutral_says_when_the_old_note_is_newer(self):
        self.memory("- [A](a.md) — a\n", {"a.md": "fine"})
        head = sh(self.repo, "git", "rev-parse", "--short", "HEAD")
        self.handoff(f"# Handoff: demo (2026-11-30, cesar/NFX-1, {head})")
        self.handoff(f"# Handoff: demo (2026-11-30, cesar/NFX-1, {head})", old=True)
        old = os.path.join(self.project_dir, "handoff.md")
        os.utime(old, (os.stat(self.note).st_mtime + 100,) * 2)
        _, data = self.kinds()
        ev = [f["evidence"] for f in data["projects"][0]["findings"] if f["kind"] == "handoff-legacy-claude"]
        self.assertTrue(ev and "newer" in ev[0], ev)

    def test_handoff_neutral_flags_a_note_others_can_read(self):
        self.memory("- [A](a.md) — a\n", {"a.md": "fine"})
        head = sh(self.repo, "git", "rev-parse", "--short", "HEAD")
        self.handoff(f"# Handoff: demo (2026-11-30, cesar/NFX-1, {head})")
        os.chmod(self.note, 0o644)
        found, _ = self.kinds()
        self.assertIn(("handoff-mode", self.note_rel), found)

    def test_handoff_neutral_refuses_a_symlinked_folder(self):
        self.memory("- [A](a.md) — a\n", {"a.md": "fine"})
        elsewhere = os.path.join(self.tmp, "elsewhere")
        write(os.path.join(elsewhere, os.path.basename(self.note)), "# Handoff: x (2026-11-30, main, abc1234)\n")
        os.makedirs(os.path.dirname(os.path.dirname(self.note)))
        os.symlink(elsewhere, os.path.dirname(self.note))
        found, _ = self.kinds()
        self.assertIn(("handoff-symlink", self.note_rel), found)
        self.assertNotIn("handoff-sha", {k for k, _ in found})

    def test_handoff_neutral_flags_a_broken_link_and_a_linked_old_note(self):
        self.memory("- [A](a.md) — a\n", {"a.md": "fine"})
        head = sh(self.repo, "git", "rev-parse", "--short", "HEAD")
        os.makedirs(os.path.dirname(self.note))
        os.symlink(os.path.join(self.tmp, "nowhere"), self.note)
        found, _ = self.kinds()
        self.assertIn(("handoff-symlink", self.note_rel), found)
        os.unlink(self.note)
        self.handoff(f"# Handoff: demo (2026-11-30, cesar/NFX-1, {head})")
        write(os.path.join(self.tmp, "real-old.md"), "x\n")
        os.symlink(os.path.join(self.tmp, "real-old.md"), os.path.join(self.project_dir, "handoff.md"))
        found, _ = self.kinds()
        self.assertIn(("handoff-symlink", "handoff.md"), found)

    def test_handoff_neutral_broken_link_with_old_note_does_not_crash(self):
        self.memory("- [A](a.md) — a\n", {"a.md": "fine"})
        self.handoff(f"# Handoff: demo (2026-11-01, main, {self.first})", old=True)
        os.makedirs(os.path.dirname(self.note), exist_ok=True)
        os.symlink(os.path.join(self.tmp, "nowhere"), self.note)
        found, data = self.kinds()
        self.assertIn(("handoff-symlink", self.note_rel), found)
        ev = [f["evidence"] for f in data["projects"][0]["findings"] if f["kind"] == "handoff-legacy-claude"]
        self.assertTrue(ev and "wins" not in ev[0], ev)

    def test_handoff_neutral_an_empty_shared_note_does_not_hide_the_old_one(self):
        self.memory("- [A](a.md) — a\n", {"a.md": "fine"})
        self.handoff(f"# Handoff: demo (2026-11-01, main, {self.first})", old=True)
        write(self.note, "")
        os.chmod(self.note, 0o600)
        found, data = self.kinds()
        self.assertEqual(data["projects"][0]["handoff"], "handoff.md")
        self.assertIn(("handoff-sha", "handoff.md"), found)
        ev = [f["evidence"] for f in data["projects"][0]["findings"] if f["kind"] == "handoff-legacy-claude"]
        self.assertTrue(ev and "next write" in ev[0] and "deletes" not in ev[0], ev)  # never advise deleting the only real note

    def test_handoff_neutral_repo_line_may_be_quoted_or_use_a_tilde(self):
        self.memory("- [A](a.md) — a\n", {"a.md": "fine"})
        head = sh(self.repo, "git", "rev-parse", "--short", "HEAD")
        for said in (f"`{self.repo}`", f'"{self.repo}"'):
            self.handoff(f"# Handoff: demo (2026-11-30, cesar/NFX-1, {head})\nRepo: {said}")
            found, _ = self.kinds()
            self.assertEqual(found, set(), said)

    def test_handoff_neutral_repo_line_may_name_a_worktree_of_the_repo(self):
        self.memory("- [A](a.md) — a\n", {"a.md": "fine"})
        tree = os.path.join(self.tmp, "tree")
        sh(self.repo, "git", "worktree", "add", "-q", "-b", "other", tree)
        head = sh(self.repo, "git", "rev-parse", "--short", "HEAD")
        self.handoff(f"# Handoff: demo (2026-11-30, cesar/NFX-1, {head})\nRepo: {tree}")
        found, _ = self.kinds()
        self.assertEqual(found, set())

    def test_handoff_neutral_all_skips_a_cut_key_it_cannot_resolve(self):
        write(os.path.join(os.path.dirname(self.note), "a" * 150 + "-0123456789abcdef.md"), "x\n")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            check_memory.main(["--all", "--json", "--home", self.home])
        self.assertEqual(json.loads(out.getvalue())["projects"], [])

    def test_handoff_neutral_header_with_a_tool_and_a_repo_line(self):
        self.memory("- [A](a.md) — a\n", {"a.md": "fine"})
        head = sh(self.repo, "git", "rev-parse", "--short", "HEAD")
        self.handoff(f"# Handoff: demo (2026-11-30, cesar/NFX-1, {head}, agy)\nRepo: {self.repo}")
        found, _ = self.kinds()
        self.assertEqual(found, set())
        self.handoff(f"# Handoff: demo (2026-11-30, cesar/NFX-1, {head}, agy)\nRepo: {self.tmp}/other")
        found, _ = self.kinds()
        self.assertEqual({k for k, _ in found}, {"handoff-repo"})

    def test_header_variants(self):
        p = check_memory.parse_header
        self.assertEqual(p("# Handoff — 2026-10-25 · branch `main` (c150137, in sync)"), ("2026-10-25", "main", "c150137"))
        self.assertEqual(p("# Handoff · 2026-10-20 · main @ 02ec238"), ("2026-10-20", "main", "02ec238"))
        self.assertIsNone(p("# Handoff\nno state here"))
        self.assertIsNone(p("# Handoff on 2026-10-25 · abc1234"))
        self.assertIsNone(p("# Handoff: work on parser (2026-11-07 · abc1234)"))
        self.assertEqual(p("# Handoff\n**Header:** 2026-11-07 · branch `main` · abc1234"), ("2026-11-07", "main", "abc1234"))


class Safety(Fixture):
    def snapshot(self):
        out = {}
        for root in (self.home, self.repo):
            for d, _, files in os.walk(root):
                for f in files:
                    p = os.path.join(d, f)
                    with open(p, "rb") as fh:
                        out[p] = hashlib.sha256(fh.read()).hexdigest()
        return out

    def test_writes_nothing(self):
        self.broken_memory()
        self.stale_handoff()
        before = self.snapshot()
        self.run_json()
        self.assertEqual(self.snapshot(), before)

    def test_opens_only_memory_and_handoff(self):
        self.broken_memory()
        self.stale_handoff()
        OPENED.clear()
        RECORD[0] = True
        try:
            self.run_json()
        finally:
            RECORD[0] = False
        handoff = self.note
        inside = [p for p in OPENED if p.startswith(self.tmp + os.sep)]
        self.assertTrue(inside, "the audit hook saw no opens")
        bad = [p for p in inside if not p.startswith(self.mem + os.sep) and p != handoff]
        self.assertEqual(bad, [])

    def test_cli_leaves_no_bytecode_in_the_repo(self):
        self.broken_memory()
        cache = os.path.join(HERE, "..", "..", "..", "..", "scripts", "__pycache__")
        if os.path.exists(cache):
            self.skipTest("scripts/__pycache__ already exists")
        subprocess.run([sys.executable, "-I", os.path.join(HERE, "check_memory.py"), self.repo, "--home", self.home],
                       capture_output=True)
        self.assertFalse(os.path.exists(cache))

    def test_json_is_stable(self):
        self.broken_memory()
        _, one = self.run_json()
        _, two = self.run_json()
        self.assertEqual(one, two)
        self.assertEqual(one["version"], 2)
        self.assertEqual(set(one["projects"][0]), {"project", "memory", "handoff", "findings"})
        self.assertEqual(set(one["projects"][0]["findings"][0]), {"kind", "file", "evidence"})

    def test_all_finds_the_project_from_its_slug(self):
        self.memory("- [A](a.md) — a\n", {"a.md": "fine"})
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            check_memory.main(["--all", "--json", "--home", self.home])
        projects = json.loads(out.getvalue())["projects"]
        self.assertEqual([p["project"] for p in projects], [self.repo])

    def test_all_finds_a_project_with_only_a_handoff(self):
        self.stale_handoff()  # no memory/ folder yet: the handoff skill creates the project folder itself
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            check_memory.main(["--all", "--json", "--home", self.home])
        projects = json.loads(out.getvalue())["projects"]
        self.assertEqual([(p["project"], p["handoff"]) for p in projects], [(self.repo, self.note_rel)])

    def test_unslug_handles_folder_names_with_mixed_punctuation(self):
        folder = os.path.join(self.tmp, ".odd_name-v2", "x.y")
        os.makedirs(folder)
        self.assertEqual(check_memory.unslug(check_memory.slug(folder)), [folder])
        self.assertEqual(check_memory.unslug(check_memory.slug(folder) + "-missing"), [])

    def test_worktree_and_subfolder_use_the_main_checkouts_memory(self):
        self.memory("- [A](a.md) — a\n", {"a.md": "fine", "b.md": "unlisted"})
        tree = os.path.join(self.tmp, "tree")
        sh(self.repo, "git", "worktree", "add", "-q", "-b", "other", tree)
        for folder in (tree, os.path.join(self.repo, "scripts")):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                code = check_memory.main([folder, "--json", "--home", self.home])
            result = json.loads(out.getvalue())["projects"][0]
            self.assertEqual(result["memory"], self.mem)
            self.assertIn("index-unlisted", {f["kind"] for f in result["findings"]})
            self.assertEqual(code, 1)

    def test_worktree_checks_the_main_checkouts_handoff_not_its_copy(self):
        self.memory("- [A](a.md) — a\n", {"a.md": "fine"})
        tree = os.path.join(self.tmp, "tree")
        sh(self.repo, "git", "worktree", "add", "-q", "-b", "other", tree)
        self.stale_handoff()  # the shared note: an old sha, so it has a handoff-sha finding
        write(os.path.join(tree, ".claude", "handoff.md"), "no header in the worktree's stale copy\n")
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            check_memory.main([tree, "--json", "--home", self.home])
        kinds = {f["kind"] for f in json.loads(out.getvalue())["projects"][0]["findings"]}
        self.assertIn("handoff-sha", kinds)  # the shared note beside memory/ (NFX-153, NFX-158)
        self.assertNotIn("handoff-header", kinds)  # the worktree's copy is never read

    def test_note_written_from_a_worktree_is_current(self):
        self.memory("- [A](a.md) — a\n", {"a.md": "fine"})
        tree = os.path.join(self.tmp, "tree")
        sh(self.repo, "git", "worktree", "add", "-q", "-b", "other", tree)
        sh(tree, "git", "commit", "-q", "--allow-empty", "-m", "on other")
        head = sh(tree, "git", "rev-parse", "--short", "HEAD")
        self.handoff(f"# Handoff: demo (2026-11-15, other, {head})")  # the shared note; the main checkout is on main
        for folder in (tree, self.repo):
            out = io.StringIO()
            with contextlib.redirect_stdout(out):
                check_memory.main([folder, "--json", "--home", self.home])
            kinds = {f["kind"] for f in json.loads(out.getvalue())["projects"][0]["findings"]}
            self.assertFalse(kinds & {"handoff-branch", "handoff-sha"}, folder)

    def test_missing_memory_folder_is_a_finding(self):
        found, _ = self.kinds()
        self.assertIn(("memory-missing", ""), found)

    def test_remote_refs_and_dotted_paths(self):
        sh(self.repo, "git", "update-ref", "refs/remotes/upstream/main", "HEAD")
        self.memory("- [A](a.md) — a\n", {"a.md": "Compare with `upstream/main`; data in `db/app.db`."})
        found, data = self.kinds()
        self.assertEqual(found, {("stale-path", "a.md")})

    def test_symlinked_note_is_reported_not_read(self):
        self.memory("- [A](a.md) — a\n", {"a.md": "fine"})
        os.symlink(os.path.join(self.project_dir, "abc.jsonl"), os.path.join(self.mem, "link.md"))
        found, _ = self.kinds()
        self.assertIn(("note-symlink", "link.md"), found)

    def test_ambiguous_slug_prefers_the_git_checkout(self):
        plain = os.path.join(self.tmp, "repo", "x")  # repo/x is not a checkout; repo-x is
        os.makedirs(plain)
        other = os.path.join(self.tmp, "repo-x")
        os.makedirs(other)
        sh(other, "git", "init", "-q")
        self.assertEqual(sorted(check_memory.unslug(check_memory.slug(other))), sorted([plain, other]))
        self.assertEqual(check_memory.resolve(check_memory.slug(other)), (other, None))

    def test_index_links_with_anchors_and_urls(self):
        self.memory("- [A](a.md#top) — a\n- [Web](https://example.com/x.md) — web\n", {"a.md": "fine"})
        found, _ = self.kinds()
        self.assertEqual(found, set())

    def test_branch_placeholders_are_skipped(self):
        self.memory("- [A](a.md) — a\n", {"a.md": "Use branch `cesar/<TICKET-KEY>` or branch `cesar/NFX-n`."})
        found, _ = self.kinds()
        self.assertEqual(found, set())

    def test_non_git_project_says_checks_were_skipped(self):
        plain = os.path.join(self.tmp, "plain")
        os.makedirs(plain)
        mem = os.path.join(self.home, ".claude", "projects", check_memory.slug(plain), "memory")
        write(os.path.join(mem, "MEMORY.md"), "- [A](a.md) — a\n")
        write(os.path.join(mem, "a.md"), note("a", "See `gone/file.py`."))
        result = check_memory.run(self.home, plain)[0]
        self.assertEqual([f["kind"] for f in result["findings"]], ["project-not-git"])

    def test_exit_codes(self):
        self.memory("- [A](a.md) — a\n", {"a.md": "fine"})
        self.assertEqual(self.run_json()[0], 0)
        self.memory("- [A](a.md) — a\n", {"a.md": "fine", "b.md": "unlisted"})
        self.assertEqual(self.run_json()[0], 1)


if __name__ == "__main__":
    unittest.main()
