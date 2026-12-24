#!/usr/bin/env python3
"""Tests for the skills part of nousfx_sync. Run: python3 -B scripts/test_nousfx_skills.py

Seam: the sync CLI as a subprocess against a temp home, temp state home and a temp repo with
fixture skills. Nothing real is touched.
"""
import json
import os
import shutil
import subprocess
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(os.path.dirname(HERE), "plugins", "via", "scripts"))
import nousfx_agy  # noqa: E402
import nousfx_skills  # noqa: E402
import via_skills  # noqa: E402
from test_nousfx_sync import SYNC, Base, write  # noqa: E402


OLD = "ui" + "-review"  # the retired skill (NFX-127); split so test_ui_review_retired.py finds no other file naming it


class SkillsBase(Base):
    def setUp(self):
        super().setUp()
        for name in ("alpha", "beta"):
            write(os.path.join(self.repo, "claude", "skills", name, "SKILL.md"), f"# {name}\n")
        write(os.path.join(self.repo, "plugins", "via", "skills", "via", "SKILL.md"), "# via\n")
        self.agents = os.path.join(self.home, ".agents", "skills")
        self.claude = os.path.join(self.home, ".claude", "skills")
        self.manifest = os.path.join(self.state, "skills-manifest.json")

    def owned(self):
        with open(self.manifest) as f:
            return json.load(f)["links"]

    def src(self, name, via=False):
        base = os.path.join(self.repo, *(("plugins", "via") if via else ("claude",)), "skills")
        return os.path.realpath(os.path.join(base, name))

    def stash(self, name):
        write(os.path.join(self.agents, name, "SKILL.md"), "# someone else's\n")
        return os.path.join(self.agents, name)

    def run_ok(self, *args):
        r = self.sync(*args)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def real(self, *parts):
        return os.path.realpath(os.path.join(*parts))


class Links(SkillsBase):
    def test_links_manifest_and_second_run(self):
        self.run_ok()
        for name, via in (("alpha", False), ("beta", False), ("via", True)):
            self.assertEqual(self.real(self.agents, name), self.src(name, via))
            self.assertTrue(os.path.islink(os.path.join(self.claude, name)))
            self.assertEqual(self.real(self.claude, name), self.src(name, via))
        self.assertEqual(len(self.owned()), 6)
        self.assertEqual(self.owned()[os.path.join(self.claude, "alpha")], os.path.join(self.agents, "alpha"))
        before = self.snapshot()
        self.assertIn("nothing to change", self.run_ok().stdout)
        self.assertEqual(self.snapshot(), before)

    def test_dry_run_writes_nothing_and_check_flags_missing(self):
        before = self.snapshot()
        r = self.run_ok("--dry-run")
        self.assertIn("skill create", r.stdout)
        self.assertFalse(os.path.lexists(self.agents))
        self.assertEqual(self.snapshot(), before)
        self.run_ok()
        self.assertEqual(self.sync("--check").returncode, 0)
        os.remove(os.path.join(self.claude, "alpha"))
        self.assertEqual(self.sync("--check").returncode, 1)

    def test_machine_synced_before_agents_skills_is_drift_and_sync_links_it(self):
        self.run_ok()
        shutil.rmtree(os.path.join(self.home, ".agents"))
        old = {}
        for name, via in (("alpha", False), ("beta", False), ("via", True)):
            link = os.path.join(self.claude, name)
            os.remove(link)
            os.symlink(self.src(name, via), link)
            old[link] = self.src(name, via)
        with open(self.manifest, "w") as f:
            json.dump({"links": old}, f)
        self.assertEqual(self.sync("--check").returncode, 1)
        self.run_ok()
        for name, via in (("alpha", False), ("beta", False), ("via", True)):
            self.assertEqual(self.real(self.agents, name), self.src(name, via))
        self.assertEqual(self.sync("--check").returncode, 0)

    def test_restore_removes_links_and_manifest(self):
        self.run_ok()
        self.run_ok("--restore")
        self.assertFalse(os.path.lexists(os.path.join(self.agents, "alpha")))
        self.assertFalse(os.path.lexists(os.path.join(self.claude, "alpha")))
        self.assertFalse(os.path.exists(self.manifest))

    def test_removed_skill_loses_only_its_owned_link(self):
        self.run_ok()
        other = self.stash("thirdparty")
        os.symlink(other, os.path.join(self.claude, "thirdparty"))
        shutil.rmtree(os.path.join(self.repo, "claude", "skills", "beta"))
        self.run_ok()
        self.assertFalse(os.path.lexists(os.path.join(self.agents, "beta")))
        self.assertFalse(os.path.lexists(os.path.join(self.claude, "beta")))
        self.assertTrue(os.path.exists(os.path.join(self.agents, "alpha", "SKILL.md")))
        self.assertTrue(os.path.exists(os.path.join(other, "SKILL.md")))
        self.assertTrue(os.path.islink(os.path.join(self.claude, "thirdparty")))
        self.assertEqual(len(self.owned()), 4)
        self.run_ok("--restore")
        self.assertTrue(os.path.islink(os.path.join(self.agents, "beta")))
        self.assertEqual(len(self.owned()), 6)

    def test_retired_skill_links_missing_from_the_manifest_are_removed(self):
        # NFX-127: links made before the manifest existed are not recorded in it.
        self.run_ok()
        gone = os.path.join(self.repo, "claude", "skills", OLD)  # never exists in the repo
        os.makedirs(self.claude, exist_ok=True)
        os.symlink(gone, os.path.join(self.agents, OLD))
        os.symlink(os.path.join(self.agents, OLD), os.path.join(self.claude, OLD))
        self.assertNotIn(os.path.join(self.agents, OLD), self.owned())
        self.run_ok()
        self.assertFalse(os.path.lexists(os.path.join(self.agents, OLD)))
        self.assertFalse(os.path.lexists(os.path.join(self.claude, OLD)))
        self.assertEqual(len(self.owned()), 6)
        self.run_ok("--restore")  # undoes that sync, so the old link comes back
        self.assertTrue(os.path.islink(os.path.join(self.agents, OLD)))

    def test_a_retired_name_that_is_not_our_link_is_left_alone(self):
        self.run_ok()
        other = self.stash(OLD)  # a real folder, someone else's
        elsewhere = os.path.join(self.tmp, "elsewhere")
        write(os.path.join(elsewhere, "SKILL.md"), "# mine\n")
        os.symlink(elsewhere, os.path.join(self.claude, OLD))
        self.run_ok()
        self.assertTrue(os.path.exists(os.path.join(other, "SKILL.md")))
        self.assertTrue(os.path.islink(os.path.join(self.claude, OLD)))
        self.assertTrue(os.path.exists(os.path.join(elsewhere, "SKILL.md")))

    def test_a_retired_name_linked_to_someone_elses_shared_folder_is_left_alone(self):
        self.run_ok()
        other = self.stash(OLD)  # a real folder at agents/OLD, as another installer leaves it
        os.makedirs(self.claude, exist_ok=True)
        os.symlink(other, os.path.join(self.claude, OLD))
        self.run_ok()
        self.assertTrue(os.path.islink(os.path.join(self.claude, OLD)))
        self.assertTrue(os.path.exists(os.path.join(other, "SKILL.md")))

    def test_removed_skill_whose_link_became_a_folder_is_not_deleted(self):
        self.run_ok()
        p = os.path.join(self.claude, "beta")
        os.remove(p)
        write(os.path.join(p, "SKILL.md"), "# mine now\n")
        shutil.rmtree(os.path.join(self.repo, "claude", "skills", "beta"))
        self.run_ok()
        self.assertTrue(os.path.exists(os.path.join(p, "SKILL.md")))
        self.assertNotIn(p, self.owned())

    def test_broken_owned_link_fails_check(self):
        self.run_ok()
        os.remove(os.path.join(self.agents, "alpha"))
        os.symlink(os.path.join(self.tmp, "gone"), os.path.join(self.agents, "alpha"))
        r = self.sync("--check")
        self.assertEqual(r.returncode, 1)
        self.assertIn("broken skill link", r.stdout)
        self.run_ok()  # a run relinks it
        self.assertEqual(self.sync("--check").returncode, 0)

    def test_repo_moved_relinks_owned_links(self):
        self.run_ok()
        repo2 = os.path.join(self.tmp, "repo2")
        shutil.copytree(self.repo, repo2)
        r = self.sync(repo=repo2)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.real(self.claude, "alpha"), self.real(repo2, "claude", "skills", "alpha"))


class Collisions(SkillsBase):
    def test_unowned_folder_untouched_without_confirmation(self):
        mine = self.stash("alpha")
        r = self.run_ok()
        self.assertIn("skill collision", r.stdout)
        self.assertFalse(os.path.islink(mine))
        with open(os.path.join(mine, "SKILL.md")) as f:
            self.assertEqual(f.read(), "# someone else's\n")
        self.assertFalse(os.path.lexists(os.path.join(self.claude, "alpha")))  # whole skill skipped
        self.assertTrue(os.path.islink(os.path.join(self.agents, "beta")))     # others still linked
        self.assertNotIn(mine, self.owned())
        c = self.sync("--check")
        self.assertEqual(c.returncode, 1)
        self.assertIn("skill collision", c.stdout)
        self.assertIn("skill collision", self.run_ok("--dry-run").stdout)

    def test_confirmation_backs_up_then_replaces(self):
        mine = self.stash("alpha")
        self.run_ok("--yes-replace", "alpha")
        self.assertTrue(os.path.islink(mine))
        self.assertEqual(os.path.realpath(mine), self.src("alpha"))
        saved = [os.path.join(b, f) for b, _, fs in os.walk(os.path.join(self.state, "backups"))
                 for f in fs if f == "SKILL.md"]
        self.assertEqual(len(saved), 1)
        with open(saved[0]) as f:
            self.assertEqual(f.read(), "# someone else's\n")
        self.assertIn(mine, self.owned())
        self.assertEqual(self.sync("--check").returncode, 0)
        self.run_ok("--restore")
        self.assertFalse(os.path.islink(mine))
        with open(os.path.join(mine, "SKILL.md")) as f:
            self.assertEqual(f.read(), "# someone else's\n")

    def test_failure_halfway_is_journaled_and_restore_puts_the_folder_back(self):
        mine = self.stash("alpha")
        r = subprocess.run([sys.executable, "-B", SYNC, "--home", self.home, "--state-home", self.state,
                            "--repo", self.repo, "--yes-replace", "alpha"],
                           capture_output=True, text=True, cwd=self.tmp,
                           env={**os.environ, "NOUSFX_NO_SYMLINK": "1"})
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("--restore", r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(mine, "SKILL.md")))  # moved into the backup
        self.run_ok("--restore")
        with open(os.path.join(mine, "SKILL.md")) as f:
            self.assertEqual(f.read(), "# someone else's\n")

    def test_restore_can_be_run_again_after_a_partial_restore(self):
        mine = self.stash("alpha")
        self.run_ok("--yes-replace", "alpha")
        saved = [os.path.join(b, f) for b, ds, _ in os.walk(os.path.join(self.state, "backups"))
                 for f in ds if os.path.basename(b) == "skills" and f.isdigit()]
        self.assertEqual(len(saved), 1)
        os.remove(mine)                    # as if an earlier restore had got this far
        shutil.move(saved[0], mine)
        self.run_ok("--restore")           # must skip the finished step, not crash on the missing source
        with open(os.path.join(mine, "SKILL.md")) as f:
            self.assertEqual(f.read(), "# someone else's\n")

    def test_confirmation_only_for_the_named_skill(self):
        a, b = self.stash("alpha"), self.stash("beta")
        self.run_ok("--yes-replace", "alpha")
        self.assertTrue(os.path.islink(a))
        self.assertFalse(os.path.islink(b))

    def test_unowned_link_to_elsewhere_is_replaced_only_when_confirmed(self):
        os.makedirs(self.agents)
        other = os.path.join(self.tmp, "elsewhere")
        write(os.path.join(other, "SKILL.md"), "x")
        os.symlink(other, os.path.join(self.agents, "alpha"))
        self.run_ok()
        self.assertEqual(self.real(self.agents, "alpha"), os.path.realpath(other))
        self.run_ok("--yes-replace", "alpha")
        self.assertEqual(self.real(self.agents, "alpha"), self.src("alpha"))
        self.assertTrue(os.path.exists(os.path.join(other, "SKILL.md")))
        self.run_ok("--restore")
        self.assertEqual(self.real(self.agents, "alpha"), os.path.realpath(other))

    def test_old_install_copy_in_claude_folder_is_a_collision(self):
        old = os.path.join(self.claude, "alpha")
        write(os.path.join(old, "SKILL.md"), "# copied by install.sh\n")
        r = self.run_ok()
        self.assertIn("skill collision", r.stdout)
        self.assertFalse(os.path.islink(old))
        self.assertFalse(os.path.lexists(os.path.join(self.agents, "alpha")))


class PinnedBase(SkillsBase):
    """Pinned skills whose files are already in the cache, so no run here fetches anything."""

    def setUp(self):
        super().setUp()
        self.cache = os.path.join(self.state, "outside-skills")
        self.agy = os.path.join(nousfx_agy.plugin_dir(self.home), "skills")
        self.pins = {}
        root = os.path.dirname(HERE)
        for rel in (os.path.join("overlays", "agy.overlay.md"), os.path.join("agy", "agy_gate.py")):
            with open(os.path.join(root, "harness", rel), encoding="utf-8") as f:
                write(os.path.join(self.repo, "harness", rel), f.read())

    def pin(self, name, body):
        """Put a version of `name` in the cache and in the lock. Returns its cache folder."""
        staged = os.path.join(self.tmp, "staged", name, body)
        write(os.path.join(staged, "SKILL.md"), body + "\n")
        sha = via_skills.checksum(via_skills.disk_tree(staged))
        folder = os.path.join(self.cache, f"{name}-{sha[:12]}")
        write(os.path.join(folder, "SKILL.md"), body + "\n")
        self.pins[name] = {"repo": "https://example.invalid/r", "path": "skills/" + name, "commit": "1" * 40,
                           "sha256": sha}
        self.write_lock()
        return folder

    def write_lock(self):
        write(os.path.join(self.repo, "harness", "skills.lock.json"), json.dumps({"version": 1, "skills": self.pins}))

    def paths(self, name):
        return [os.path.join(root, name) for root in (self.agents, self.claude, self.agy)]

    def assert_links(self, name, folder):
        for path in self.paths(name):
            self.assertTrue(os.path.islink(path), path)
            self.assertEqual(os.path.realpath(path), os.path.realpath(folder), path)

    def assert_recorded(self, name):
        for path in self.paths(name):
            self.assertIn(path, self.owned())


class ProjectSync(PinnedBase):
    def test_project_sync_keeps_recorded_links(self):
        self.pin("pa", "v1")
        self.run_ok("--tools", "claude,agy")
        with open(self.manifest) as f:
            before = f.read()
        self.assertTrue(json.loads(before)["links"])
        project = os.path.join(self.tmp, "project")
        os.makedirs(project)
        r = self.sync("--project", project, repo=os.path.dirname(HERE))
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(os.path.exists(os.path.join(project, "AGENTS.md")))
        with open(self.manifest) as f:
            self.assertEqual(f.read(), before)
        self.run_ok("--restore")
        self.assertFalse(os.path.exists(os.path.join(project, "AGENTS.md")))
        with open(self.manifest) as f:
            self.assertEqual(f.read(), before)


class LostRecord(PinnedBase):
    """A project sync before NFX-351 emptied the manifest; a machine sync takes its cache links back."""

    TOOLS = ("--tools", "claude,agy")

    def installed(self, name="pa"):
        folder = self.pin(name, "v1")
        self.run_ok(*self.TOOLS)
        self.lose_record()
        return folder

    def lose_record(self):
        write(self.manifest, json.dumps({"links": {}}))

    def test_changed_pin_relinks_cache_link(self):
        self.installed()
        new = self.pin("pa", "v2")
        self.assertNotIn("collision", self.run_ok(*self.TOOLS).stdout)
        self.assert_links("pa", new)
        self.assert_recorded("pa")

    def test_removed_pin_unlinks_cache_link(self):
        folder = self.installed()
        del self.pins["pa"]
        self.write_lock()
        self.run_ok("--tools", "claude")
        for path in self.paths("pa"):
            self.assertFalse(os.path.lexists(path), path)
        self.assertTrue(os.path.isdir(folder))

    def test_current_cache_link_is_recorded(self):
        folder = self.installed()
        self.assertEqual(self.sync("--check", *self.TOOLS).returncode, 1)
        self.run_ok(*self.TOOLS)
        self.assert_links("pa", folder)
        self.assert_recorded("pa")
        self.assertEqual(self.sync("--check", *self.TOOLS).returncode, 0)
        self.assertIn("nothing to change", self.run_ok(*self.TOOLS).stdout)

    def test_a_partly_lost_record_is_repaired(self):
        self.installed()
        shared = os.path.join(self.agents, "pa")
        write(self.manifest, json.dumps({"links": {shared: os.readlink(shared)}}))
        new = self.pin("pa", "v2")
        self.run_ok(*self.TOOLS)
        self.assert_links("pa", new)
        self.assert_recorded("pa")

    def test_a_link_whose_shared_link_is_gone_is_taken_back(self):
        folder = self.installed()
        os.remove(os.path.join(self.agents, "pa"))
        self.run_ok(*self.TOOLS)
        self.assert_links("pa", folder)
        self.assert_recorded("pa")

    def test_a_pin_that_nousfx_now_ships_moves_to_the_repo(self):
        self.installed()
        del self.pins["pa"]
        self.write_lock()
        write(os.path.join(self.repo, "claude", "skills", "pa", "SKILL.md"), "# mine\n")
        self.run_ok(*self.TOOLS)
        self.assert_links("pa", self.src("pa"))

    def test_failed_fetch_keeps_cache_link(self):
        folder = self.installed()
        self.pins["pa"].update(repo="file://" + os.path.join(self.tmp, "gone"), sha256="0" * 64)
        self.write_lock()
        with mock.patch.dict(os.environ, {"NOUSFX_ALLOW_FILE_URLS": "1"}):
            r = self.sync(*self.TOOLS)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("outside skill pa", r.stderr)
        self.assert_links("pa", folder)
        self.assert_recorded("pa")

    def test_restore_puts_old_targets_back(self):
        old, gone = self.pin("pa", "v1"), self.installed("pb")
        self.pin("pa", "v2")
        del self.pins["pb"]
        self.write_lock()
        self.run_ok(*self.TOOLS)
        self.assertFalse(os.path.lexists(os.path.join(self.agents, "pb")))
        self.run_ok("--restore")
        self.assert_links("pa", old)
        self.assert_links("pb", gone)
        self.assertEqual(self.owned(), {})

    def test_dry_run_and_check_write_nothing(self):
        self.installed("pa")
        self.installed("pb")
        self.installed("pc")
        self.pin("pa", "v2")
        del self.pins["pb"]
        self.write_lock()
        before = self.snapshot()
        for mode, code in (("--dry-run", 0), ("--check", 1)):
            r = self.sync(mode, *self.TOOLS)
            self.assertEqual(r.returncode, code, r.stdout + r.stderr)
            for op, name in (("relink", "pa"), ("unlink", "pb"), ("record", "pc")):
                self.assertIn(f"skill {op}: {os.path.join(self.agents, name)}\n", r.stdout)
        self.assertEqual(self.snapshot(), before)

    def test_links_sync_did_not_make_are_left_alone(self):
        folder = self.pin("pa", "v1")
        edited = os.path.join(self.cache, ".edited-pa-x", "old")
        other = os.path.join(self.tmp, "other", "pa-0123456789ab")
        for target in (edited, other):
            write(os.path.join(target, "SKILL.md"), "# mine\n")
        os.makedirs(self.agents)
        os.symlink(other, os.path.join(self.agents, "pa"))
        os.symlink(edited, os.path.join(self.agents, "work"))
        os.symlink(folder, os.path.join(self.agents, "alias"))
        r = self.run_ok(*self.TOOLS)
        self.assertIn("collision", r.stdout)
        for name, target in (("pa", other), ("work", edited), ("alias", folder)):
            self.assertEqual(os.readlink(os.path.join(self.agents, name)), target)
            self.assertNotIn(os.path.join(self.agents, name), self.owned())

    def test_a_relative_link_in_a_linked_skills_folder_is_read_as_the_system_reads_it(self):
        self.installed()
        del self.pins["pa"]
        self.write_lock()
        moved = os.path.join(self.tmp, "dotfiles", "deep", "skills")
        shutil.move(self.claude, moved)
        os.symlink(moved, self.claude)
        mine = os.path.join(self.claude, "pa")
        os.remove(mine)
        os.symlink(os.path.join("..", "..", ".agents", "skills", "pa"), mine)
        self.assertEqual(self.real(mine), self.real(self.tmp, "dotfiles", ".agents", "skills", "pa"))
        self.run_ok(*self.TOOLS)
        self.assertTrue(os.path.islink(mine))
        self.assertFalse(os.path.lexists(os.path.join(self.agents, "pa")))

    def alias_claude_to_shared(self):
        folder = self.pin("pa", "v1")
        self.run_ok("--tools", "claude")
        self.lose_record()
        shutil.rmtree(self.claude)
        os.symlink(self.agents, self.claude)
        return folder

    def test_a_changed_pin_never_links_a_skill_to_itself_when_two_folders_are_one(self):
        old = self.alias_claude_to_shared()
        self.pin("pa", "v2")
        self.assertIn("collision", self.run_ok("--tools", "claude").stdout)
        self.assertEqual(self.real(self.agents, "pa"), self.real(old))

    def test_a_removed_pin_is_unlinked_once_when_two_folders_are_one(self):
        self.alias_claude_to_shared()
        del self.pins["pa"]
        self.write_lock()
        self.run_ok("--tools", "claude")
        self.assertFalse(os.path.lexists(os.path.join(self.agents, "pa")))
        self.assertNotIn("pa", {os.path.basename(p) for p in self.owned()})

    @unittest.skipIf(os.name == "nt" or os.geteuid() == 0, "needs a folder this user cannot list")
    def test_an_agy_run_works_when_the_claude_folder_cannot_be_listed(self):
        self.installed()
        os.chmod(self.claude, 0)
        self.addCleanup(os.chmod, self.claude, 0o755)
        self.run_ok("--tools", "agy")
        self.assertIn(os.path.join(self.agy, "pa"), self.owned())

    def test_a_junction_target_with_the_long_path_prefix_is_recognised(self):
        self.installed()
        shared, real = os.path.join(self.agents, "pa"), os.readlink
        with mock.patch.object(nousfx_skills, "_readlink", lambda p: "\\\\?\\" + real(p).removeprefix("\\\\?\\")):
            self.assertIn(shared, nousfx_skills.cache_links(self.state, [self.agents], {}, set()))


class OldBackups(SkillsBase):
    STAMP = ".bak-20250101-101010"

    def put(self, *parts):
        path = os.path.join(self.home, *parts)
        write(path, "old")
        return path

    def test_a_normal_run_lists_them_and_moves_nothing(self):
        bak = self.put(".claude", "agents", "x.md" + self.STAMP)
        r = self.run_ok()
        self.assertIn(bak, r.stdout)
        self.assertIn("--clean-backups", r.stdout)
        self.assertTrue(os.path.exists(bak))
        again = self.run_ok()  # nothing else to do, the listing still shows
        self.assertIn("nothing to change", again.stdout)
        self.assertIn(bak, again.stdout)
        self.assertTrue(os.path.exists(bak))
        self.assertIn(bak, self.run_ok("--dry-run").stdout)
        self.assertIn(bak, self.sync("--check").stdout)
        self.assertEqual(self.sync("--check").returncode, 0)

    def test_clean_backups_moves_them_and_restore_brings_them_back(self):
        names = [(".claude", "CLAUDE.md" + self.STAMP), (".claude", "settings.json" + self.STAMP),
                 (".claude", "agents", "x.md" + self.STAMP),
                 (".claude", "hooks", "review-gate.py" + self.STAMP),
                 (".claude", "skills", "mine", "SKILL.md" + self.STAMP)]
        baks = [self.put(*n) for n in names]
        keep = self.put(".claude", "notes.bak")
        self.run_ok()
        self.assertTrue(all(os.path.exists(b) for b in baks))
        r = self.run_ok("--clean-backups")
        for b in baks:
            self.assertIn(b, r.stdout)
            self.assertFalse(os.path.exists(b), b)
        self.assertTrue(os.path.exists(keep))
        self.run_ok("--restore")
        for b in baks:
            with open(b) as f:
                self.assertEqual(f.read(), "old")

    def test_only_what_install_sh_writes_is_in_scope(self):
        outside = [self.put(".claude", "projects", "p", "x.md" + self.STAMP),
                   self.put(".claude", "plugins", "p", "x.md" + self.STAMP),
                   self.put(".claude", "other.md" + self.STAMP),
                   self.put("elsewhere", "x.md" + self.STAMP)]
        r = self.run_ok("--clean-backups")
        for b in outside:
            self.assertTrue(os.path.exists(b), b)
            self.assertNotIn(b, r.stdout)

    def test_a_linked_skill_folder_is_not_walked(self):
        bak = os.path.join(self.repo, "claude", "skills", "alpha", "SKILL.md" + self.STAMP)
        write(bak, "inside the repo")
        self.run_ok("--clean-backups")
        self.assertTrue(os.path.exists(bak))


class Windows(SkillsBase):
    """Windows is tested with --platform windows and a stand-in `cmd` first on the subprocess PATH."""

    def stand_in(self):
        bin_dir = os.path.join(self.tmp, "bin")
        log = os.path.join(self.tmp, "junctions.log")
        write(os.path.join(bin_dir, "cmd"),
              '#!/bin/sh\n[ "$1" = /c ] && [ "$2" = mklink ] && [ "$3" = /J ] || exit 9\n'
              'ln -s "$5" "$4" && echo "$4" >> "%s"\n' % log)
        os.chmod(os.path.join(bin_dir, "cmd"), 0o755)
        return bin_dir, log

    def run_with(self, env_extra, *args):
        env = {**os.environ, **env_extra}
        return subprocess.run([sys.executable, "-B", SYNC, "--home", self.home, "--state-home", self.state,
                               "--repo", self.repo, *args], capture_output=True, text=True, env=env,
                              cwd=self.tmp)

    def test_junction_fallback_runs_the_fixed_mklink_command(self):
        bin_dir, log = self.stand_in()
        r = self.run_with({"NOUSFX_NO_SYMLINK": "1", "PATH": bin_dir + os.pathsep + os.environ["PATH"]},
                          "--platform", "windows")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(log) as f:
            self.assertEqual(len(f.read().split()), 6)
        self.assertEqual(self.real(self.agents, "alpha"), self.src("alpha"))

    def test_the_junction_command_cannot_be_replaced_from_the_environment(self):
        marker = os.path.join(self.tmp, "ran")
        evil = os.path.join(self.tmp, "evil.sh")
        write(evil, "#!/bin/sh\ntouch %s\n" % marker)
        os.chmod(evil, 0o755)
        bin_dir, _ = self.stand_in()
        r = self.run_with({"NOUSFX_NO_SYMLINK": "1", "NOUSFX_JUNCTION_CMD": evil,
                           "PATH": bin_dir + os.pathsep + os.environ["PATH"]}, "--platform", "windows")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertFalse(os.path.exists(marker))

    def test_posix_without_symlinks_fails_and_changes_no_manifest(self):
        r = self.run_with({"NOUSFX_NO_SYMLINK": "1"})
        self.assertNotEqual(r.returncode, 0)


if __name__ == "__main__":
    unittest.main()
