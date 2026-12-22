#!/usr/bin/env python3
"""NFX-191: tests for session_report.py (decision log and report). No network, no real ~/Releases.

Run: python3 -B scripts/test_session_report.py
"""
import datetime
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCRIPT = os.path.join(ROOT, "claude", "skills", "review-loop", "scripts", "session_report.py")
VIA_RUN = os.path.join(ROOT, "plugins", "via", "scripts", "via_run.py")
GH_SECRET = "ghp_" + "a1B2c3D4e5" * 3 + "a1B2c3"  # 36 chars after the prefix


def checkout_project():
    """This checkout's project name as session_report.py derives it: the folder holding the common git dir."""
    common = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=ROOT,
                            capture_output=True, text=True).stdout.strip()
    return os.path.basename(os.path.dirname(common.rstrip("/")))


def git_status():
    return subprocess.run(["git", "status", "--porcelain"], cwd=ROOT, capture_output=True, text=True).stdout


class SessionReport(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "releases")
        self.env = dict(os.environ, NOUSFX_REPORT_ROOT=self.root)

    def run_cli(self, *args, env=None):
        return subprocess.run([sys.executable, "-B", SCRIPT, *args], cwd=ROOT, env=env or self.env,
                              capture_output=True, text=True)

    def decide(self, *extra, key="NFX-191", decision="Use JSONL", why="Appending is crash safe",
               rejected="One JSON file", evidence="scripts/test_session_report.py:1", result="tests green"):
        return self.run_cli("decide", key, "--decision", decision, "--why", why, "--rejected", rejected,
                            "--evidence", evidence, "--result", result, "--date", "2026-11-19", "--name", "t", "--new", *extra)

    def render(self, *extra):
        return self.run_cli("render", "--date", "2026-11-19", "--name", "t", *extra)

    def report_path(self):
        for base, _dirs, files in os.walk(self.root):
            if "report.md" in files:
                return os.path.join(base, "report.md")
        return None

    def read_report(self):
        with open(self.report_path(), encoding="utf-8") as f:
            return f.read()

    def prs_file(self):
        path = os.path.join(self.tmp.name, "prs.json")
        with open(path, "w") as f:
            json.dump([{"number": 7, "url": "https://example.test/pull/7", "title": "NFX-191: report", "state": "OPEN"}], f)
        return path

    def test_decide_then_render_lists_each_decision_with_why_and_rejected(self):
        self.assertEqual(self.decide().returncode, 0)
        self.assertEqual(self.decide(key="NFX-193", decision="Keep it small", why="Scope is fixed", rejected="Wave collection").returncode, 0)
        r = self.render("--prs", self.prs_file())
        self.assertEqual(r.returncode, 0, r.stderr)
        text = self.read_report()
        for heading in ("## What shipped", "## Decisions", "## Held for Cesar", "## Not verified", "## What to learn"):
            self.assertIn(heading, text)
        self.assertIn("| 1 | NFX-191 | Use JSONL | Appending is crash safe | One JSON file | `scripts/test_session_report.py:1` | tests green |", text)
        self.assertIn("| 2 | NFX-193 | Keep it small | Scope is fixed | Wave collection | `scripts/test_session_report.py:1` | tests green |", text)
        self.assertIn("https://example.test/pull/7", text)

    def test_empty_why_is_refused_with_exit_2(self):
        self.refused(self.decide(why="   "))
        self.assertFalse(os.path.exists(self.root))

    def refused(self, r, msg=None):
        """Exit 2 from the script's own refusal, not from argparse or a missing script."""
        self.assertEqual(r.returncode, 2, msg or r.stderr)
        self.assertIn("Stopped:", r.stderr, msg)

    def test_bad_ticket_key_is_refused(self):
        self.refused(self.decide(key="nfx-191"))

    def test_files_land_outside_the_repo_and_the_tree_is_unchanged(self):
        before = git_status()
        self.decide()
        self.render("--prs", self.prs_file())
        self.assertEqual(git_status(), before)
        self.assertTrue(self.report_path().startswith(self.root))
        self.assertFalse(os.path.realpath(self.root).startswith(os.path.realpath(ROOT) + os.sep))

    def test_a_root_inside_the_repo_is_refused(self):
        env = dict(self.env, NOUSFX_REPORT_ROOT=os.path.join(ROOT, "scratch-reports"))
        r = self.run_cli("decide", "NFX-191", "--decision", "d", "--why", "w", "--rejected", "r",
                         "--evidence", "#1", "--result", "open", env=env)
        self.refused(r)
        self.assertFalse(os.path.exists(os.path.join(ROOT, "scratch-reports")))

    def test_a_root_that_holds_the_checkout_is_refused(self):
        # The project folder under such a root would be the main checkout itself.
        main = os.path.dirname(os.path.realpath(subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=ROOT,
            capture_output=True, text=True).stdout.strip()))
        env = dict(self.env, NOUSFX_REPORT_ROOT=os.path.dirname(main))
        r = self.run_cli("decide", "NFX-191", "--decision", "d", "--why", "w", "--rejected", "r",
                         "--evidence", "#1", "--result", "open", env=env)
        self.refused(r)
        self.assertFalse(os.path.exists(os.path.join(main, "reports")))

    def test_held_one_way_door_has_its_own_section_with_the_reason(self):
        self.decide("--held", "Publishing cannot be undone", decision="Publish the report",
                    why="Cesar wants it shared", rejected="Keep private")
        self.render("--prs", self.prs_file())
        text = self.read_report()
        section = text.split("## Held for Cesar", 1)[1].split("\n## ", 1)[0]
        self.assertIn("Publish the report", section)
        self.assertIn("Publishing cannot be undone", section)

    def test_secret_shaped_text_is_refused_in_any_field(self):
        for flag in ("--decision", "--why", "--rejected", "--lesson", "--held", "--unverified", "--term", "--result"):
            args = {"--decision": "d", "--why": "w", "--rejected": "r", "--evidence": "#1", "--result": "open"}
            args[flag] = "token " + GH_SECRET
            argv = ["decide", "NFX-191"] + [x for k, v in args.items() for x in (k, v)]
            self.refused(self.run_cli(*argv), flag)
        self.assertFalse(os.path.exists(self.root))

    def test_secret_pattern_matches_via_run(self):
        sys.path.insert(0, os.path.dirname(VIA_RUN))
        try:
            import importlib.util
            spec = importlib.util.spec_from_file_location("via_run_copy", VIA_RUN)
            mod = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(mod)
            spec2 = importlib.util.spec_from_file_location("session_report_copy", SCRIPT)
            mine = importlib.util.module_from_spec(spec2)
            spec2.loader.exec_module(mine)
        finally:
            sys.path.pop(0)
        self.assertEqual(mine.SECRET_RE.pattern, mod.SECRET_RE.pattern)

    def test_render_with_no_decisions_says_so(self):
        r = self.render("--prs", self.prs_file())
        self.assertEqual(r.returncode, 0, r.stderr)
        text = self.read_report()
        self.assertIn("No decisions logged.", text)
        self.assertNotIn("NFX-", text.split("## Decisions", 1)[1].split("\n## ", 1)[0])
        self.assertIn("no decisions", r.stderr.lower())

    def test_not_verified_terms_and_lessons_are_rendered(self):
        self.decide("--lesson", "Log as you go", "--unverified", "Windows path", "--term", "JSONL: one JSON per line")
        self.render("--prs", self.prs_file())
        text = self.read_report()
        self.assertIn("Windows path", text.split("## Not verified", 1)[1].split("\n## ", 1)[0])
        learn = text.split("## What to learn", 1)[1]
        self.assertIn("Log as you go", learn)
        self.assertIn("JSONL: one JSON per line", learn)

    def test_proofs_file_is_included_verbatim(self):
        self.decide()
        proofs = os.path.join(self.tmp.name, "proofs.md")
        with open(proofs, "w") as f:
            f.write("| criterion | result |\n| a | pass |\n")
        self.render("--prs", self.prs_file(), "--proofs", proofs)
        self.assertIn("| a | pass |", self.read_report())

    # --- pstack ideas (show-me-your-work), NFX-191 ---

    def test_evidence_and_result_are_required_and_evidence_is_a_pointer_not_prose(self):
        for flag in ("--evidence", "--result"):
            argv = ["decide", "NFX-191", "--decision", "d", "--why", "w", "--rejected", "r",
                    "--evidence", "#1", "--result", "open"]
            i = argv.index(flag)
            self.assertEqual(self.run_cli(*argv[:i], flag, "  ", *argv[i + 2:]).returncode, 2, flag)
            self.assertEqual(self.run_cli(*argv[:i], *argv[i + 2:]).returncode, 2, flag + " missing")
        self.assertEqual(self.decide(evidence="the tests all passed").returncode, 2)
        for ok in ("#12", "scripts/test_session_report.py:40", "scripts", "https://github.com/cursor/plugins"):
            self.assertEqual(self.decide(evidence=ok).returncode, 0, ok)

    # --- one refusal names every bad field, NFX-219 ---

    def test_decide_names_every_missing_field(self):
        r = self.run_cli("decide", "NFX-219", "--decision", "d", "--why", "w", "--date", "2026-11-19", "--name", "t")
        self.refused(r)
        self.assertEqual(r.stderr.count("Stopped:"), 1, r.stderr)
        for flag in ("--rejected", "--evidence", "--result"):
            self.assertIn(flag + " is empty", r.stderr)
        for flag in ("--decision", "--why"):
            self.assertNotIn(flag + " is empty", r.stderr)
        self.assertFalse(os.path.exists(self.root))

    def test_decide_names_every_bad_field(self):
        r = self.run_cli("decide", "nfx-219", "--decision", "d", "--why", "w", "--rejected", "r",
                         "--evidence", "the tests all passed", "--date", "2026-11-19", "--name", "t")
        self.refused(r)
        self.assertEqual(r.stderr.count("Stopped:"), 1, r.stderr)
        self.assertIn("--result is empty", r.stderr)
        self.assertIn("--evidence is a pointer, not prose", r.stderr)
        self.assertIn("'nfx-219' is not a ticket key", r.stderr)
        self.assertFalse(os.path.exists(self.root))

    def test_each_required_field_alone_is_still_refused(self):
        full = {"--decision": "d", "--why": "w", "--rejected": "r", "--evidence": "#1", "--result": "open"}
        for flag in full:
            for value in (None, "   "):
                argv = ["decide", "NFX-219", "--date", "2026-11-19", "--name", "t"]
                for f, v in full.items():
                    if f != flag:
                        argv += [f, v]
                    elif value is not None:
                        argv += [f, value]
                r = self.run_cli(*argv)
                self.refused(r, "%s %r" % (flag, value))
                self.assertIn(flag + " is empty", r.stderr)
                self.assertEqual(r.stderr.count(" is empty"), 1, r.stderr)
        self.assertFalse(os.path.exists(self.root))

    def test_a_refusal_never_echoes_a_secret_value(self):
        r = self.decide(evidence="prose and " + GH_SECRET, result="")
        self.refused(r)
        self.assertNotIn(GH_SECRET, r.stderr)
        self.assertIn("--result is empty", r.stderr)
        self.assertIn("a value looks like a secret", r.stderr)
        r = self.decide(key=GH_SECRET)
        self.refused(r)
        self.assertNotIn(GH_SECRET, r.stderr)
        self.assertIn("not a ticket key", r.stderr)
        self.assertFalse(os.path.exists(self.root))

    def test_the_refusal_example_is_a_valid_decide_call(self):
        r = self.run_cli("decide", "NFX-219", "--date", "2026-11-19", "--name", "t")
        self.refused(r)
        examples = [line for line in r.stderr.splitlines() if line.startswith("Example: ")]
        self.assertEqual(len(examples), 1, r.stderr)
        argv = shlex.split(examples[0][len("Example: "):])
        self.assertEqual(argv[:2], ["session_report.py", "decide"])
        ok = self.run_cli(*argv[1:], "--date", "2026-11-19", "--name", "t", "--new")
        self.assertEqual(ok.returncode, 0, ok.stderr)
        h = self.run_cli("decide", "--help")
        self.assertIn(examples[0][len("Example: "):], " ".join(h.stdout.split()))

    FULL = ("--decision", "d", "--why", "w", "--rejected", "r", "--evidence", "#1", "--result", "ok")

    def folders(self):
        return sorted(d for _b, ds, _f in os.walk(self.root) for d in ds)

    def test_decide_refuses_an_unknown_name_and_lists_the_key_reports(self):
        self.assertEqual(self.run_cli("decide", "NFX-214", *self.FULL, "--date", "2026-11-20").returncode, 0)
        before = self.folders()
        r = self.run_cli("decide", "NFX-214", *self.FULL, "--name", "checkout-rule")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("2026-11-20-NFX-214", r.stderr)
        self.assertIn("--new", r.stderr)
        self.assertEqual(self.folders(), before)
        self.assertFalse([d for d in self.folders() if d.endswith("-checkout-rule")])

    def test_decide_refuses_an_unknown_name_when_no_report_exists_for_the_key(self):
        r = self.run_cli("decide", "NFX-214", *self.FULL, "--name", "checkout-rule")
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("--new", r.stderr)
        self.assertIn("No report folders exist for NFX-214", r.stderr)
        self.assertFalse(os.path.exists(self.root))

    def test_new_starts_a_named_report_and_later_calls_reuse_it(self):
        days = {datetime.date.today().isoformat()}
        first = self.run_cli("decide", "NFX-214", *self.FULL, "--name", "wave-1", "--new")
        days.add(datetime.date.today().isoformat())  # a run that crosses midnight may use either day
        self.assertEqual(first.returncode, 0, first.stderr)
        made = os.path.basename(os.path.dirname(first.stdout.strip()))
        self.assertIn(made, {d + "-wave-1" for d in days})
        r = self.run_cli("decide", "NFX-214", *self.FULL, "--name", "wave-1")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), first.stdout.strip())
        with open(r.stdout.strip(), encoding="utf-8") as f:
            self.assertEqual(len(f.read().splitlines()), 2)

    def test_a_name_found_on_another_date_needs_no_new(self):
        self.assertEqual(self.run_cli("decide", "NFX-214", *self.FULL, "--name", "wave-2", "--new",
                                      "--date", "2026-11-18").returncode, 0)
        r = self.run_cli("decide", "NFX-214", *self.FULL, "--name", "wave-2", "--date", "2026-11-19")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.run_cli("decide", "NFX-214", *self.FULL, "--name", "wave-2")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(os.path.basename(os.path.dirname(r.stdout.strip())), "2026-11-19-wave-2")

    def test_a_name_on_an_older_date_is_reused_without_new(self):
        self.assertEqual(self.run_cli("decide", "NFX-214", *self.FULL, "--name", "wave-3", "--new",
                                      "--date", "2026-11-18").returncode, 0)
        r = self.run_cli("decide", "NFX-214", *self.FULL, "--name", "wave-3")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(os.path.basename(os.path.dirname(r.stdout.strip())), "2026-11-18-wave-3")

    def test_a_secret_shaped_name_is_refused_and_never_echoed(self):
        r = self.run_cli("decide", "NFX-214", *self.FULL, "--name", GH_SECRET)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertNotIn(GH_SECRET, r.stderr + r.stdout)
        self.assertFalse(os.path.exists(self.root))

    def test_a_name_equal_to_the_key_or_no_name_needs_no_new(self):
        self.assertEqual(self.run_cli("decide", "NFX-214", *self.FULL).returncode, 0)
        self.assertEqual(self.run_cli("decide", "NFX-215", *self.FULL, "--name", "NFX-215").returncode, 0)

    def test_decide_help_names_the_required_fields_and_evidence_forms(self):
        h = self.run_cli("decide", "--help")
        self.assertEqual(h.returncode, 0, h.stderr)
        text = " ".join(h.stdout.split())
        self.assertIn("Required: --decision, --why, --rejected, --evidence, --result", text)
        for form in ("commit SHA", "#PR", "file:line", "URL"):
            self.assertIn(form, text)

    def test_render_shows_the_evidence_and_result_columns(self):
        self.decide(evidence="#12", result="INCONCLUSIVE")
        self.render("--prs", self.prs_file())
        text = self.read_report()
        self.assertIn("| evidence | result |", text)
        self.assertIn("| `#12` | INCONCLUSIVE |", text)

    def test_the_log_is_append_only_and_a_correction_names_the_entry_it_replaces(self):
        self.decide()
        log = os.path.join(self.root, os.listdir(self.root)[0], "reports", "2026-11-19-t", "decisions.jsonl")
        with open(log, "rb") as f:
            first = f.read()
        self.assertEqual(self.decide("--supersedes", "1", decision="Use JSONL, one file per day", result="open").returncode, 0)
        with open(log, "rb") as f:
            after = f.read()
        self.assertTrue(after.startswith(first), "an earlier line changed")
        self.assertEqual(len(after.splitlines()), 2)
        self.assertEqual(self.decide("--supersedes", "9").returncode, 2)  # no such entry
        self.assertNotEqual(self.run_cli("edit", "1").returncode, 0)  # no edit or delete command
        self.assertNotEqual(self.run_cli("delete", "1").returncode, 0)
        self.render("--prs", self.prs_file())
        text = self.read_report()
        self.assertIn("superseded by 2", text)
        self.assertIn("replaces 1", text)

    def test_render_without_a_name_uses_the_one_report_of_that_date(self):
        def add(key):
            return self.run_cli("decide", key, "--decision", "d", "--why", "w", "--rejected", "r",
                                "--evidence", "#1", "--result", "open", "--date", "2026-11-19")
        add("NFX-191")
        r = self.run_cli("render", "--date", "2026-11-19", "--prs", self.prs_file())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("2026-11-19-NFX-191", r.stdout)
        add("NFX-193")
        self.assertEqual(self.run_cli("render", "--date", "2026-11-19", "--prs", self.prs_file()).returncode, 2)

    def test_a_ticket_keeps_one_log_across_days_and_render_finds_it(self):
        def add(*extra):
            return self.run_cli("decide", "NFX-191", "--decision", "d", "--why", "w", "--rejected", "r",
                                "--evidence", "#1", "--result", "open", *extra)
        self.assertEqual(add("--date", "2026-11-18").returncode, 0)
        self.assertEqual(add().returncode, 0)  # a later day, no --date: same folder
        r = self.run_cli("render", "--name", "NFX-191", "--prs", self.prs_file())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("2026-11-18-NFX-191", r.stdout)
        self.assertIn("| 2 | NFX-191 |", self.read_report())

    def test_a_superseded_entry_leaves_the_held_unverified_and_learn_sections(self):
        self.decide("--held", "Cannot be undone", "--unverified", "old gap", "--lesson", "old lesson")
        self.decide("--supersedes", "1", "--lesson", "new lesson")
        self.render("--prs", self.prs_file())
        text = self.read_report()
        tail = text.split("## Held for Cesar", 1)[1]
        for stale in ("old gap", "old lesson"):  # a held door is carried forward instead (next test)
            self.assertNotIn(stale, tail)
        self.assertEqual(tail.count("Cannot be undone"), 1)
        self.assertIn("new lesson", tail)

    def test_a_correction_carries_a_held_door_forward(self):
        self.decide("--held", "Cannot be undone", decision="Publish")
        self.assertEqual(self.decide("--supersedes", "1", decision="Publish, typo fixed").returncode, 0)
        self.render("--prs", self.prs_file())
        held = self.read_report().split("## Held for Cesar", 1)[1].split("\n## ", 1)[0]
        self.assertIn("Publish, typo fixed", held)
        self.assertIn("Cannot be undone", held)
        self.assertNotIn("None.", held)

    def test_corrections_stay_one_chain(self):
        self.decide("--held", "Cannot be undone", decision="Publish")
        self.decide("--supersedes", "1", decision="fix A")
        r = self.decide("--supersedes", "1", decision="fix B")  # 1 is already corrected by 2
        self.refused(r)
        self.assertIn("entry 2", r.stderr)
        self.assertEqual(self.decide("--supersedes", "2", decision="fix B").returncode, 0)
        self.render("--prs", self.prs_file())
        held = self.read_report().split("## Held for Cesar", 1)[1].split("\n## ", 1)[0]
        self.assertEqual(held.count("Cannot be undone"), 1)

    def test_a_carried_held_value_is_secret_checked(self):
        self.decide()
        log = os.path.join(self.root, os.listdir(self.root)[0], "reports", "2026-11-19-t", "decisions.jsonl")
        bad = {"key": "NFX-191", "id": 2, "decision": "d", "why": "w", "rejected": "r", "evidence": "#1",
               "result": "open", "held": "token " + GH_SECRET}  # a hand-edited line
        with open(log, "a") as f:
            f.write(json.dumps(bad) + "\n")
        with open(log, "rb") as f:
            before = f.read()
        self.refused(self.decide("--supersedes", "2"))
        with open(log, "rb") as f:
            self.assertEqual(f.read(), before)

    # NFX-199: render redacts a secret-shaped value a hand edit put in the log.
    REDACTED = "[redacted: looks like a secret]"
    LOG_FIELDS = ("key", "decision", "why", "rejected", "evidence", "result", "lesson", "held", "unverified", "term",
                  "adr")

    def hand_edit(self, **values):
        """Append one line to the log as a hand edit would, past `decide`'s checks."""
        log = os.path.join(self.root, os.listdir(self.root)[0], "reports", "2026-11-19-t", "decisions.jsonl")
        entry = {"key": "NFX-191", "id": 2, "decision": "d", "why": "w", "rejected": "r", "evidence": "#1",
                 "result": "open"}
        with open(log, "a") as f:
            f.write(json.dumps(dict(entry, **values)) + "\n")

    def test_render_redacts_a_secret_shaped_value_in_every_log_field(self):
        self.decide()
        for i, field in enumerate(self.LOG_FIELDS, 2):
            self.hand_edit(**{"id": i, field: "token %s tail-%s-end" % (GH_SECRET, field)})
        r = self.render("--prs", self.prs_file())
        self.assertEqual(r.returncode, 0, r.stderr)
        text = self.read_report()
        self.assertNotIn(GH_SECRET, text + r.stderr + r.stdout)
        warnings = r.stderr.splitlines()
        for i, field in enumerate(self.LOG_FIELDS, 2):
            self.assertNotIn("tail-%s-end" % field, text + r.stderr, "only the match was redacted")
            self.assertTrue(any("entry %d" % i in w and "`%s`" % field in w and "redacted" in w for w in warnings),
                            "no warning names entry %d `%s`: %s" % (i, field, r.stderr))
        table_cells, held, unverified, lesson_list, term = 7, 1, 1, 1, 1
        self.assertEqual(text.count(self.REDACTED), table_cells + held + unverified + lesson_list + term)
        self.assertIn("Use JSONL", text, "the clean entry was changed")

    def test_render_redacts_a_whole_private_key_not_only_its_header(self):
        self.decide()
        body = "MIIinventedKeyBody"
        self.hand_edit(why="-----BEGIN " + "PRIVATE KEY-----\n%s\n-----END PRIVATE KEY-----" % body)
        self.hand_edit(id=3, why="-----BEGIN RSA\n" + "PRIVATE KEY-----\n%s" % body)
        r = self.render("--prs", self.prs_file())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn(body, self.read_report() + r.stderr)
        self.assertIn(self.REDACTED, self.read_report())

    def test_render_redacts_a_superseded_entry_and_leaves_the_log_alone(self):
        self.decide()
        self.hand_edit(decision="token " + GH_SECRET)
        self.hand_edit(id=3, supersedes=2)
        log = os.path.join(self.root, os.listdir(self.root)[0], "reports", "2026-11-19-t", "decisions.jsonl")
        with open(log, "rb") as f:
            before = f.read()
        self.assertEqual(self.render("--prs", self.prs_file()).returncode, 0)
        self.assertNotIn(GH_SECRET, self.read_report())
        with open(log, "rb") as f:
            self.assertEqual(f.read(), before)

    @unittest.skipIf(os.name == "nt", "a fake gh on PATH is a shell script")
    def test_a_secret_shaped_key_never_reaches_the_pr_search(self):
        self.decide()
        self.hand_edit(key="NFX-" + GH_SECRET)
        bin_dir = os.path.join(self.tmp.name, "bin")
        os.makedirs(bin_dir)
        calls = os.path.join(self.tmp.name, "calls")
        gh = os.path.join(bin_dir, "gh")
        with open(gh, "w") as f:
            f.write("#!/bin/sh\necho \"$@\" >> %s\necho '[]'\n" % shlex.quote(calls))
        os.chmod(gh, 0o755)
        env = dict(self.env, PATH=bin_dir + os.pathsep + os.environ["PATH"])
        r = self.run_cli("render", "--date", "2026-11-19", "--name", "t", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(calls) as f:
            searched = f.read()
        self.assertIn("--search NFX-191 ", searched)
        self.assertEqual(len(searched.splitlines()), 1, "the redacted key was searched")

    def test_a_clean_log_with_hashes_renders_byte_for_byte_as_before(self):
        self.decide()
        sha1, sha256 = "0a1b2c3d4e" * 4, "0a1b2c3d" * 8
        self.hand_edit(decision="tree " + sha1, why="task-" + sha1, rejected="sha256:" + sha256, evidence=sha1,
                       result="AC-Proof: 2/2 manual:0 %s %s" % (sha1, sha256), lesson="short 0a1b2c3",
                       held="commit " + sha1, unverified="blob " + sha256, term="oid: " + sha1)
        r = self.render("--prs", self.prs_file())
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertNotIn("redacted", r.stderr)
        main_wrote = """# Session report: 2026-11-19-t

## What shipped
| PR | title | state |
| --- | --- | --- |
| [#7](https://example.test/pull/7) | NFX-191: report | OPEN |

## Decisions
| id | ticket | decision | why | rejected alternative | evidence | result | lesson |
| --- | --- | --- | --- | --- | --- | --- | --- |
| 1 | NFX-191 | Use JSONL | Appending is crash safe | One JSON file | `scripts/test_session_report.py:1` | tests green |  |
| 2 | NFX-191 | tree {h} | task-{h} | sha256:{s} | `{h}` (unresolved) | AC-Proof: 2/2 manual:0 {h} {s} | short 0a1b2c3 |

## Held for Cesar (one-way doors)
- NFX-191: tree {h}. Held because: commit {h}

## Not verified
- NFX-191: blob {s}

## What to learn
- NFX-191: short 0a1b2c3
- oid: {h}
""".format(h=sha1, s=sha256)
        with open(self.report_path(), "rb") as f:
            self.assertEqual(f.read().decode("utf-8"), main_wrote.replace("\n", os.linesep))

    def test_render_without_gh_still_writes_the_report(self):
        self.decide()
        bin_dir = os.path.join(self.tmp.name, "bin")
        os.makedirs(bin_dir)
        os.symlink(shutil.which("git"), os.path.join(bin_dir, "git"))
        env = dict(self.env, PATH=bin_dir)
        r = self.run_cli("render", "--date", "2026-11-19", "--name", "t", env=env)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("PR list unavailable", self.read_report())

    def test_render_without_a_name_uses_the_branch_key_across_days(self):
        repo = os.path.join(self.tmp.name, "proj")
        subprocess.run(["git", "init", "-q", "-b", "cesar/NFX-7", repo], check=True)

        def cli(*args):
            return subprocess.run([sys.executable, "-B", SCRIPT, *args], cwd=repo, env=self.env,
                                  capture_output=True, text=True)
        cli("decide", "NFX-7", "--decision", "d", "--why", "w", "--rejected", "r", "--evidence", "#1",
            "--result", "open", "--date", "2026-11-18")
        cli("decide", "NFX-8", "--decision", "d", "--why", "w", "--rejected", "r", "--evidence", "#1",
            "--result", "open")  # another ticket today
        r = cli("render", "--prs", self.prs_file())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("2026-11-18-NFX-7", r.stdout)

    def test_bad_optional_fields_and_backtick_evidence(self):
        self.refused(self.decide(evidence="a`b"))
        self.decide()
        log = os.path.join(self.root, os.listdir(self.root)[0], "reports", "2026-11-19-t", "decisions.jsonl")
        bad = {"key": "NFX-191", "id": 5, "decision": "d", "why": "w", "rejected": "r", "evidence": "#1",
               "result": "open", "lesson": ["x"], "supersedes": [1]}
        with open(log, "a") as f:
            f.write(json.dumps(bad) + "\n")
        r = self.render("--prs", self.prs_file())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("1 unreadable log lines", self.read_report())

    def test_a_bad_log_line_is_skipped_and_reported_not_fatal(self):
        self.decide()
        log = os.path.join(self.root, os.listdir(self.root)[0], "reports", "2026-11-19-t", "decisions.jsonl")
        with open(log, "a") as f:
            f.write("{}\n{\"torn")  # a bad entry, then a torn last line with no newline
        r = self.decide(decision="After the tear")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.render("--prs", self.prs_file())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Traceback", r.stderr)
        self.assertIn("unreadable", r.stderr)
        text = self.read_report()
        self.assertIn("2 unreadable log lines", text)
        self.assertIn("| 4 | NFX-191 | After the tear |", text)  # ids never repeat a bad line's place

    def test_gh_pr_match_respects_the_key_boundary(self):
        bin_dir = os.path.join(self.tmp.name, "bin")
        os.makedirs(bin_dir)
        os.symlink(shutil.which("git"), os.path.join(bin_dir, "git"))
        with open(os.path.join(bin_dir, "gh"), "w") as f:
            f.write("#!/bin/sh\necho '%s'\n" % json.dumps([
                {"number": 1, "url": "u1", "title": "NFX-19: mine", "state": "MERGED", "headRefName": "cesar/NFX-19"},
                {"number": 2, "url": "u2", "title": "NFX-191: other", "state": "OPEN", "headRefName": "cesar/NFX-191"},
                {"number": 3, "url": "u3", "title": "fix", "state": "OPEN", "headRefName": "cesar/NFX-19"}]))
        os.chmod(os.path.join(bin_dir, "gh"), 0o755)
        self.decide(key="NFX-19")
        r = self.run_cli("render", "--date", "2026-11-19", "--name", "t", env=dict(self.env, PATH=bin_dir))
        self.assertEqual(r.returncode, 0, r.stderr)
        shipped = self.read_report().split("## What shipped", 1)[1].split("\n## ", 1)[0]
        self.assertIn("[#1]", shipped)
        self.assertIn("[#3]", shipped)
        self.assertNotIn("[#2]", shipped)

    def test_a_root_in_the_main_checkout_beside_git_is_refused(self):
        main = os.path.join(self.tmp.name, "main")
        subprocess.run(["git", "init", "-q", main], check=True)
        subprocess.run(["git", "-C", main, "-c", "user.email=t@t", "-c", "user.name=t", "commit", "-q",
                        "--allow-empty", "-m", "x"], check=True)
        wt = os.path.join(self.tmp.name, "wt")
        subprocess.run(["git", "-C", main, "worktree", "add", "-q", wt], check=True)
        env = dict(self.env, NOUSFX_REPORT_ROOT=os.path.join(main, "reports"))
        r = subprocess.run([sys.executable, "-B", SCRIPT, "decide", "NFX-191", "--decision", "d", "--why", "w",
                            "--rejected", "r", "--evidence", "#1", "--result", "open"], cwd=wt, env=env,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertFalse(os.path.exists(os.path.join(main, "reports")))

    def test_a_bad_or_secret_prs_file_is_refused(self):
        self.decide()
        path = os.path.join(self.tmp.name, "bad.json")
        for body in ({"items": []}, ["x"], [{"number": 1, "title": "leak " + GH_SECRET}]):
            with open(path, "w") as f:
                json.dump(body, f)
            self.assertEqual(self.render("--prs", path).returncode, 2, body)
        self.assertIsNone(self.report_path())

    def test_render_exits_3_and_names_each_unresolved_evidence(self):
        # NFX-202: it only warned, so a wave's reports held dead pointers nobody saw.
        head = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
        for evidence in (head, "0" * 40, "no/such/file.py:3", "scripts/test_reviewer_format.py:HabitLine",
                         "scripts/test_session_report.py:3", "#7", "https://example.test/pull/7"):
            self.decide()
            self.hand_edit(evidence=evidence)
        r = self.render("--prs", self.prs_file())
        self.assertEqual(r.returncode, 3, r.stderr)
        for dead in ("0" * 40, "no/such/file.py:3", "scripts/test_reviewer_format.py:HabitLine"):
            self.assertIn("evidence does not resolve: " + dead, r.stderr)
        self.assertEqual(r.stderr.count("does not resolve"), 3)
        self.assertIn("--supersedes", r.stderr)
        self.assertEqual(self.read_report().count("(unresolved)"), 3)

    def test_a_superseded_entry_with_dead_evidence_does_not_fail_render(self):
        self.decide()
        self.hand_edit(evidence="0" * 40)
        self.assertEqual(self.render("--prs", self.prs_file()).returncode, 3)
        self.assertEqual(self.decide("--supersedes", "2").returncode, 0)
        r = self.render("--prs", self.prs_file())
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.read_report().count("(unresolved)"), 1)

    def test_the_error_names_the_flags_a_correction_must_repeat(self):
        self.decide()
        self.hand_edit(evidence="gone.md", lesson="l", unverified="u", held="h")
        r = self.render("--prs", self.prs_file())
        self.assertIn("gone.md (no such file). Its correction must repeat --lesson --unverified\n", r.stderr)

    def test_evidence_under_the_home_folder_resolves(self):
        home = os.path.join(self.tmp.name, "home")
        os.makedirs(home)
        open(os.path.join(home, "comments.md"), "w").close()
        self.env.update(HOME=home, USERPROFILE=home)
        r = self.decide(evidence="~/comments.md")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.render("--prs", self.prs_file()).returncode, 0)
        self.refused(self.decide(evidence="~/gone.md"), "~/gone.md")

    def test_decide_refuses_evidence_render_could_not_resolve(self):
        tree = subprocess.run(["git", "rev-parse", "HEAD^{tree}"], cwd=ROOT, capture_output=True, text=True).stdout.strip()
        for evidence, says in ((tree, "is a tree"), ("0" * 40, "no such commit"), ("AiProviderCard.kt:55", "no such file"),
                               ("VIA-settings-default-a0ccbb60", "no such file"), (":40", "no such file")):
            with self.subTest(evidence=evidence):
                r = self.decide(evidence=evidence)
                self.refused(r)
                self.assertIn(evidence, r.stderr)
                self.assertIn(says, r.stderr)
                self.assertIn("file:line", r.stderr)
        self.assertIsNone(self.report_path())

    def test_decide_takes_only_a_commit_on_a_remote_branch(self):
        # NFX-202, ANI-219: an unpushed commit is gone after an amend.
        repo, bare = os.path.join(self.tmp.name, "repo"), os.path.join(self.tmp.name, "bare")

        def git(*args):
            r = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.test", "-c",
                                "commit.gpgsign=false", *args], cwd=repo, capture_output=True, text=True)
            self.assertEqual(r.returncode, 0, r.stderr)
            return r.stdout.strip()

        def decide(evidence):
            return subprocess.run([sys.executable, "-B", SCRIPT, "decide", "NFX-191", "--decision", "d", "--why", "w",
                                   "--rejected", "r", "--evidence", evidence, "--result", "ok"], cwd=repo, env=self.env,
                                  capture_output=True, text=True)
        os.makedirs(repo)
        git("init", "-q", "-b", "main")
        git("commit", "-q", "--allow-empty", "-m", "one")
        first = git("rev-parse", "HEAD")
        self.assertEqual(decide(first).returncode, 0, "a repo with no remote has nowhere to push")
        subprocess.run(["git", "init", "-q", "--bare", bare], check=True)
        git("remote", "add", "origin", bare)
        r = decide(first)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("no remote branch this clone tracks has the commit", r.stderr)
        git("push", "-q", "origin", "main")
        self.assertEqual(decide(first).returncode, 0)
        self.assertEqual(decide(first[:9]).returncode, 0)

    def log_entries(self):
        log = os.path.join(self.root, os.listdir(self.root)[0], "reports", "2026-11-19-t", "decisions.jsonl")
        with open(log, encoding="utf-8") as f:
            return [json.loads(line) for line in f if line.strip()]

    def test_adr_flag_stores_the_title(self):
        r = self.decide("--adr", "  Decisions live outside the repo  ")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.decide()
        entries = self.log_entries()
        self.assertEqual(entries[0]["adr"], "Decisions live outside the repo")
        self.assertEqual(entries[1].get("adr", ""), "")

    def test_a_blank_adr_title_is_refused(self):
        self.refused(self.decide("--adr", "   "))
        self.assertFalse(os.path.exists(self.root))

    def test_held_with_adr_is_refused_once_with_the_other_problems(self):
        r = self.decide("--held", "Cannot be undone", "--adr", "Publish reports", why=" ")
        self.refused(r)
        self.assertIn("--why is empty", r.stderr)
        self.assertIn("--held with --adr", r.stderr)

    def test_held_with_adr_is_refused(self):
        r = self.decide("--held", "Cannot be undone", "--adr", "Publish reports")
        self.refused(r)
        self.assertIn("--adr", r.stderr)
        self.assertFalse(os.path.exists(self.root))

    def test_adr_on_a_correction_of_a_held_entry_is_refused(self):
        self.decide("--held", "Cannot be undone")
        r = self.decide("--supersedes", "1", "--adr", "Publish reports")
        self.refused(r)
        self.assertIn("held", r.stderr)
        self.assertEqual(len(self.log_entries()), 1)


class WatchLedger(unittest.TestCase):
    """NFX-272: `watch add` / `watch list`, a ledger of watch items so a retro counts a mistake across tickets."""

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "releases")
        self.env = dict(os.environ, NOUSFX_REPORT_ROOT=self.root)

    def watch(self, *args, cwd=ROOT):
        return subprocess.run([sys.executable, "-B", SCRIPT, "watch", *args], cwd=cwd, env=self.env,
                              capture_output=True, text=True)

    def add(self, slug, ticket, *extra, cwd=ROOT, evidence="#37", note="seen in the retro", date=None):
        dated = ("--date", date) if date else ()
        return self.watch("add", "--slug", slug, "--ticket", ticket, "--evidence", evidence, "--note", note,
                          *dated, *extra, cwd=cwd)

    def project(self, name):
        """A fixture project repo outside NousFX (no scripts/nousfx_sync.py)."""
        path = os.path.join(self.tmp.name, name)
        subprocess.run(["git", "init", "-q", path], check=True)
        return path

    def line_for(self, out, slug):
        found = [l for l in out.splitlines() if l.split(" | ")[0].replace("[harness] ", "") == slug]
        self.assertEqual(len(found), 1, out)
        return found[0]

    def ledger(self, *parts):
        path = os.path.join(self.root, *parts)
        with open(path, encoding="utf-8") as f:
            return [json.loads(l) for l in f if l.strip()]

    def refused(self, r, msg=None):
        self.assertEqual(r.returncode, 2, msg or (r.stdout + r.stderr))
        self.assertIn("Stopped:", r.stderr, msg)

    def test_watch_counts(self):
        self.assertEqual(self.add("testfail-voided-by-edit", "NFX-214", "--new").returncode, 0)
        r = self.watch("list")
        self.assertEqual(r.returncode, 0, r.stderr)
        line = self.line_for(r.stdout, "testfail-voided-by-edit")
        self.assertIn("1 ticket", line)
        self.assertNotIn("class", line)
        self.assertEqual(self.add("testfail-voided-by-edit", "NFX-218").returncode, 0)
        line = self.line_for(self.watch("list").stdout, "testfail-voided-by-edit")
        self.assertIn("2 tickets", line)
        self.assertIn("class", line)
        self.assertIn("NFX-214@%s" % checkout_project(), line)
        self.assertIn("NFX-218@%s" % checkout_project(), line)
        self.assertIn("last 20", line)

    def test_watch_new_slug_is_refused_and_lists_both_ledgers(self):
        pap = self.project("pawlypaint")
        self.assertEqual(self.add("tier-synced-silent", "PAP-70", "--harness", "--new", cwd=pap,
                                  note="tier --synced returned nothing").returncode, 0)
        self.assertEqual(self.add("flaky-snapshot", "PAP-12", "--project", "--new", cwd=pap,
                                  note="snapshot drifted on CI").returncode, 0)
        r = self.add("tier-sync-silent", "PAP-71", "--harness", cwd=pap)
        self.refused(r)
        self.assertIn("--slug tier-sync-silent is new", r.stderr)
        self.assertIn("[harness] tier-synced-silent: tier --synced returned nothing", r.stderr)
        self.assertIn("flaky-snapshot: snapshot drifted on CI", r.stderr)
        self.assertIn("--new", r.stderr)
        self.assertEqual(self.add("tier-sync-silent", "PAP-71", "--harness", "--new", cwd=pap).returncode, 0)

    def test_watch_refuses_bad_fields_in_one_refusal(self):
        self.assertEqual(self.add("testfail-voided-by-edit", "NFX-214", "--new").returncode, 0)
        r = self.add("testfail-voided-by-edit", "NFX-214", evidence="see the retro", note="token " + GH_SECRET)
        self.refused(r)
        for part in ("--evidence is a pointer", "a repeat", "looks like a secret"):
            self.assertIn(part, r.stderr)
        self.assertNotIn(GH_SECRET, r.stderr + r.stdout)
        r = self.add("testfail-voided-by-edit", "nfx-9", evidence="  ", note="")
        self.refused(r)
        for part in ("--evidence is empty", "--note is empty", "--ticket is not a ticket key"):
            self.assertIn(part, r.stderr)
        self.refused(self.add("Not_Kebab", "NFX-9", "--new"))
        self.refused(self.add("testfail-voided-by-edit", "NFX-9", note="two\nlines"))
        r = self.add("testfail-voided-by-edit", "NFX-9", note="hidden \x1b[2Ktext")
        self.refused(r)
        self.assertIn("no control characters", r.stderr)
        self.assertEqual(len(self.ledger("NousFX", "watch.jsonl")), 1)

    def test_watch_ledger_choice(self):
        pap = self.project("pawlypaint")
        r = self.add("flaky-snapshot", "PAP-12", "--new", cwd=pap)
        self.refused(r)
        self.assertIn("--harness", r.stderr)
        self.assertIn("--project", r.stderr)
        self.refused(self.add("flaky-snapshot", "PAP-12", "--new", "--harness", "--project", cwd=pap))
        self.assertFalse(os.path.exists(self.root))
        self.assertEqual(self.add("flaky-snapshot", "PAP-12", "--new", "--project", cwd=pap).returncode, 0)
        self.assertEqual(self.ledger("pawlypaint", "watch.jsonl")[0]["project"], "pawlypaint")

    def test_watch_ledger_choice_inside_nousfx_is_harness(self):
        self.assertEqual(self.add("decide-refusals", "NFX-219", "--new").returncode, 0)
        rows = self.ledger("NousFX", "watch.jsonl")
        self.assertEqual([(r["slug"], r["ticket"]) for r in rows], [("decide-refusals", "NFX-219")])
        self.refused(self.add("decide-refusals", "NFX-220", "--project"))
        listed = self.watch("list").stdout
        self.assertEqual(listed.count("decide-refusals"), 1, listed)
        self.assertIn("[harness] decide-refusals", listed)

    def test_watch_ledger_choice_marker_not_folder_name(self):
        clone = self.project("harness-clone")
        os.makedirs(os.path.join(clone, "scripts"))
        open(os.path.join(clone, "scripts", "nousfx_sync.py"), "w").close()
        self.assertEqual(self.add("decide-refusals", "NFX-219", "--new", cwd=clone).returncode, 0)
        self.assertEqual(self.ledger("NousFX", "watch.jsonl")[0]["project"], "harness-clone")
        self.assertFalse(os.path.exists(os.path.join(self.root, "harness-clone")))

    def test_watch_cross_ledger_refusals(self):
        pap = self.project("pawlypaint")
        self.assertEqual(self.add("tier-synced-silent", "PAP-70", "--harness", "--new", cwd=pap).returncode, 0)
        r = self.add("tier-synced-silent", "PAP-71", "--project", "--new", cwd=pap)
        self.refused(r)
        self.assertIn("already a harness slug", r.stderr)
        self.assertEqual(self.add("flaky-snapshot", "PAP-12", "--project", "--new", cwd=pap).returncode, 0)
        self.refused(self.add("flaky-snapshot", "PAP-13", "--harness", "--new", cwd=pap))
        r = self.watch("add", "--merge", "flaky-snapshot", "--into", "tier-synced-silent", cwd=pap)
        self.refused(r)
        self.assertIn("across the two ledgers", r.stderr)
        self.assertEqual(len(self.ledger("NousFX", "watch.jsonl")), 1)
        self.assertEqual(len(self.ledger("pawlypaint", "watch.jsonl")), 1)

    def test_watch_merge_folds_tickets_without_rewriting(self):
        self.add("testfail-edit", "NFX-214", "--new")
        self.add("testfail-voided-by-edit", "NFX-218", "--new")
        before = self.ledger("NousFX", "watch.jsonl")
        r = self.watch("add", "--merge", "testfail-edit", "--into", "testfail-voided-by-edit")
        self.assertEqual(r.returncode, 0, r.stderr)
        after = self.ledger("NousFX", "watch.jsonl")
        self.assertEqual(after[:2], before)
        self.assertEqual((after[2]["merge"], after[2]["into"]), ("testfail-edit", "testfail-voided-by-edit"))
        out = self.watch("list").stdout
        line = self.line_for(out, "testfail-voided-by-edit")
        self.assertIn("2 tickets, class", line)
        self.assertIn("NFX-214@%s" % checkout_project(), line)
        self.assertNotIn("testfail-edit |", out)

    def test_watch_merge_keeps_the_new_slugs_meaning_and_a_repeated_merge_is_not_unreadable(self):
        self.add("testfail-edit", "NFX-214", "--new", note="an early name for it")
        self.add("testfail-voided-by-edit", "NFX-218", "--new", note="an edit during the run voided testfail")
        path = os.path.join(self.root, "NousFX", "watch.jsonl")
        merge = {"v": 1, "project": "NousFX", "merge": "testfail-edit", "into": "testfail-voided-by-edit",
                 "date": "2026-11-27"}
        with open(path, "a") as f:
            f.write(json.dumps(merge) + "\n" + json.dumps(merge) + "\n")
        r = self.watch("list")
        self.assertEqual(r.stderr, "")
        line = self.line_for(r.stdout, "testfail-voided-by-edit")
        self.assertTrue(line.endswith("| an edit during the run voided testfail"), line)

    def test_watch_merge_refuses_repeats_loops_self_and_unknown(self):
        self.add("testfail-edit", "NFX-214", "--new")
        self.add("testfail-voided-by-edit", "NFX-218", "--new")
        self.watch("add", "--merge", "testfail-edit", "--into", "testfail-voided-by-edit")
        self.refused(self.add("testfail-edit", "NFX-218"))
        self.refused(self.watch("add", "--merge", "testfail-voided-by-edit", "--into", "testfail-edit"))
        self.refused(self.watch("add", "--merge", "testfail-edit", "--into", "testfail-edit"))
        self.refused(self.watch("add", "--merge", "no-such-slug", "--into", "testfail-voided-by-edit"))
        self.refused(self.watch("add", "--merge", "testfail-edit", "--into", "testfail-voided-by-edit", "--project"))
        self.assertEqual(len(self.ledger("NousFX", "watch.jsonl")), 3)

    def test_watch_replay_testfail(self):
        # NFX-214, 218, 216 and 236: each retro logged "seen once"; the ledger makes it a class.
        self.add("testfail-voided-by-edit", "NFX-214", "--new", date="2026-11-20")
        line = self.line_for(self.watch("list").stdout, "testfail-voided-by-edit")
        self.assertIn("1 ticket |", line)
        self.assertNotIn("class", line)
        for key, day in (("NFX-218", "2026-11-20"), ("NFX-216", "2026-11-21"), ("NFX-236", "2026-11-21")):
            self.assertEqual(self.add("testfail-voided-by-edit", key, date=day).returncode, 0)
        line = self.line_for(self.watch("list", "--min", "2").stdout, "testfail-voided-by-edit")
        self.assertIn("[harness] testfail-voided-by-edit | 4 tickets, class |", line)
        self.assertIn("last 2026-11-21", line)

    def test_watch_harness_cross_project(self):
        pap, hem = self.project("pawlypaint"), self.project("hemisphere")
        slug = "tier-synced-silent-in-project-copy"
        self.assertEqual(self.add(slug, "PAP-70", "--harness", "--new", cwd=pap).returncode, 0)
        for cwd in (pap, hem):
            line = self.line_for(self.watch("list", cwd=cwd).stdout, slug)
            self.assertIn("1 ticket |", line)
            self.assertNotIn("class", line)
        self.assertEqual(self.add(slug, "HEM-87", "--harness", cwd=hem).returncode, 0)
        for cwd in (pap, hem, ROOT):
            line = self.line_for(self.watch("list", "--min", "2", cwd=cwd).stdout, slug)
            self.assertIn("[harness] %s | 2 tickets, class | HEM-87@hemisphere PAP-70@pawlypaint |" % slug, line)

    def test_watch_list_shows_the_first_note_as_the_meaning(self):
        self.add("shared-tmpdir", "NFX-231", "--new", note="sibling sessions clobbered one TMPDIR file")
        self.add("shared-tmpdir", "NFX-232", note="again, in the wave")
        line = self.line_for(self.watch("list").stdout, "shared-tmpdir")
        self.assertTrue(line.endswith("| sibling sessions clobbered one TMPDIR file"), line)

    def test_watch_cross_ledger_refusals_see_other_projects(self):
        pap, hem = self.project("pawlypaint"), self.project("hemisphere")
        self.assertEqual(self.add("glob-matches-nothing", "PAP-60", "--project", "--new", cwd=pap).returncode, 0)
        r = self.add("glob-matches-nothing", "HEM-86", "--harness", "--new", cwd=hem)
        self.refused(r)
        self.assertIn("project slug in pawlypaint", r.stderr)
        self.refused(self.add("glob-matches-nothing", "NFX-300", "--new"))

    def test_watch_cross_ledger_refusals_free_a_project_slug_once_merged(self):
        pap, hem = self.project("pawlypaint"), self.project("hemisphere")
        self.assertEqual(self.add("glob-matches-nothing", "PAP-60", "--project", "--new", cwd=pap).returncode, 0)
        self.add("no-test-glob-match", "PAP-61", "--project", "--new", cwd=pap)
        self.assertEqual(self.watch("add", "--merge", "glob-matches-nothing", "--into", "no-test-glob-match",
                                    cwd=pap).returncode, 0)
        self.assertEqual(self.add("glob-matches-nothing", "HEM-86", "--harness", "--new", cwd=hem).returncode, 0)
        self.assertEqual(self.add("glob-matches-nothing", "PAP-62", "--harness", cwd=pap).returncode, 0)

    def test_watch_cross_ledger_refusals_skip_other_projects_for_a_known_harness_slug(self):
        pap, hem = self.project("pawlypaint"), self.project("hemisphere")
        self.assertEqual(self.add("glob-matches-nothing", "HEM-86", "--harness", "--new", cwd=hem).returncode, 0)
        os.makedirs(os.path.join(self.root, "pawlypaint"))
        with open(os.path.join(self.root, "pawlypaint", "watch.jsonl"), "w") as f:
            f.write(json.dumps({"v": 1, "project": "pawlypaint", "slug": "glob-matches-nothing", "ticket": "PAP-60",
                                "evidence": "#3", "note": "raced in", "date": "2026-11-27"}) + "\n")
        self.assertEqual(self.add("glob-matches-nothing", "ANI-219", "--harness", cwd=self.project("anima")).returncode, 0)

    def test_watch_rows_carry_a_version_and_newer_rows_are_reported(self):
        self.add("decide-refusals", "NFX-219", "--new")
        self.assertEqual(self.ledger("NousFX", "watch.jsonl")[0]["v"], 1)
        with open(os.path.join(self.root, "NousFX", "watch.jsonl"), "a") as f:
            f.write(json.dumps({"v": 2, "project": "x", "move": "decide-refusals", "to": "y", "date": "2027-01-01"})
                    + "\n")
        r = self.watch("list")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("1 rows in", r.stderr)
        self.assertIn("need a newer session_report.py", r.stderr)
        self.assertIn("decide-refusals | 1 ticket |", r.stdout)

    def test_watch_merge_rows_that_close_a_loop_are_skipped(self):
        self.add("a-slug", "NFX-1", "--new")
        self.add("b-slug", "NFX-2", "--new")
        path = os.path.join(self.root, "NousFX", "watch.jsonl")
        merges_from_two_sessions_at_once = (("a-slug", "b-slug"), ("b-slug", "a-slug"))
        with open(path, "a") as f:
            for old, new in merges_from_two_sessions_at_once:
                f.write(json.dumps({"v": 1, "project": "NousFX", "merge": old, "into": new, "date": "2026-11-27"})
                        + "\n")
        r = self.watch("list")
        self.assertIn("1 unreadable lines", r.stderr)
        self.assertIn("b-slug | 2 tickets, class", r.stdout)

    def test_watch_list_without_a_ledger_says_so(self):
        r = self.watch("list")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("no ledger yet", r.stdout)

    def test_watch_list_skips_a_bad_line_and_filters_by_min(self):
        self.add("decide-refusals", "NFX-219", "--new")
        with open(os.path.join(self.root, "NousFX", "watch.jsonl"), "a") as f:
            f.write('{"torn": ')
        self.add("decide-refusals", "NFX-223")
        self.add("shared-tmpdir", "NFX-231", "--new")
        r = self.watch("list", "--min", "2")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("1 unreadable lines", r.stderr)
        self.assertIn("decide-refusals | 2 tickets, class", r.stdout)
        self.assertNotIn("shared-tmpdir", r.stdout)
        out = self.watch("list").stdout.splitlines()
        self.assertTrue(out[0].startswith("[harness] decide-refusals"), out)

    def test_watch_parallel_appends_stay_whole_lines(self):
        self.add("shared-tmpdir", "NFX-100", "--new")
        argv = [sys.executable, "-B", SCRIPT, "watch", "add", "--slug", "shared-tmpdir", "--evidence", "#37",
                "--note", "x" * 290]
        procs = [subprocess.Popen(argv + ["--ticket", "NFX-%d" % n], cwd=ROOT, env=self.env,
                                  stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL) for n in range(101, 113)]
        self.assertEqual([p.wait() for p in procs], [0] * 12)
        rows = self.ledger("NousFX", "watch.jsonl")
        self.assertEqual(sorted(r["ticket"] for r in rows), sorted("NFX-%d" % n for n in range(100, 113)))
        r = self.watch("list")
        self.assertEqual(r.stderr, "")
        self.assertIn("shared-tmpdir | 13 tickets, class", r.stdout)

    def test_watch_files_land_outside_the_repo(self):
        before = git_status()
        self.add("decide-refusals", "NFX-219", "--new")
        self.watch("list")
        self.assertEqual(git_status(), before)
        env = dict(self.env, NOUSFX_REPORT_ROOT=os.path.join(ROOT, "releases-inside"))
        r = subprocess.run([sys.executable, "-B", SCRIPT, "watch", "list"], cwd=ROOT, env=env,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertFalse(os.path.exists(os.path.join(ROOT, "releases-inside")))


class FindingLog(unittest.TestCase):
    """NFX-344: `finding` logs what became of each review finding, and each round that found nothing."""

    FULL = {"--round": "2", "--kind": "full", "--reviewer": "reviewer-high", "--id": "H1", "--severity": "high",
            "--confidence": "85", "--class": "missing-guard", "--problem": "An empty list crashes the parser",
            "--outcome": "rejected", "--reason": "The caller already checks it"}
    KEYS = ["key", "time", "round", "kind", "reviewer", "id", "severity", "confidence", "class", "problem",
            "outcome", "reason"]

    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.root = os.path.join(self.tmp.name, "releases")
        self.env = dict(os.environ, NOUSFX_REPORT_ROOT=self.root)

    def cli(self, *args, env=None):
        return subprocess.run([sys.executable, "-B", SCRIPT, *args], cwd=ROOT, env=env or self.env,
                              capture_output=True, text=True)

    def finding(self, *extra, key="NFX-344", **change):
        """A valid call with some flags changed; a value of None leaves the flag out."""
        flags = dict(self.FULL, **{"--" + k: v for k, v in change.items()})
        return self.cli("finding", *([key] if key else []),
                        *[a for f, v in flags.items() if v is not None for a in (f, v)], *extra)

    def none(self, *extra):
        return self.cli("finding", "NFX-344", "--round", "3", "--kind", "delta", "--reviewer", "reviewer", "--none", *extra)

    def rows(self):
        found = [os.path.join(b, "findings.jsonl") for b, _d, fs in os.walk(self.root) if "findings.jsonl" in fs]
        self.assertEqual(len(found), 1)
        with open(found[0], encoding="utf-8") as f:
            return [json.loads(line) for line in f]

    def refused(self, r, *phrases):
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("Stopped:", r.stderr)
        for phrase in phrases:
            self.assertIn(phrase, r.stderr)
        self.assertFalse(os.path.exists(self.root), "something was written")

    def test_finding_writes_one_entry_with_every_field(self):
        r = self.finding()
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual(list(rows[0]), self.KEYS)
        datetime.datetime.fromisoformat(rows[0].pop("time"))
        self.assertEqual(rows[0], {"key": "NFX-344", "round": 2, "kind": "full", "reviewer": "reviewer-high",
                                   "id": "H1", "severity": "high", "confidence": 85, "class": "missing-guard",
                                   "problem": "An empty list crashes the parser", "outcome": "rejected",
                                   "reason": "The caller already checks it"})
        self.assertTrue(r.stdout.strip().endswith(os.path.join("-NFX-344", "findings.jsonl")), r.stdout)

    def test_every_outcome_is_accepted_and_only_fixed_needs_no_reason(self):
        self.assertEqual(self.finding(outcome="fixed", reason=None).returncode, 0)
        for outcome in ("rejected", "follow-up", "note", "open"):
            r = self.finding(outcome=outcome, reason=None)
            self.assertEqual(r.returncode, 2, outcome)
            self.assertIn("--reason", r.stderr)
            self.assertEqual(self.finding(outcome=outcome).returncode, 0, outcome)
        self.assertEqual([r["outcome"] for r in self.rows()], ["fixed", "rejected", "follow-up", "note", "open"])

    def test_a_round_with_no_findings_is_logged(self):
        self.assertEqual(self.none().returncode, 0)
        row = self.rows()[0]
        self.assertEqual(list(row), self.KEYS)
        self.assertEqual((row["round"], row["kind"], row["reviewer"], row["outcome"]), (3, "delta", "reviewer", "none"))
        self.assertEqual((row["id"], row["severity"], row["confidence"], row["reason"]), (None, None, None, ""))

    def test_none_with_a_finding_field_is_refused(self):
        self.refused(self.none("--id", "H1", "--outcome", "fixed"), "--none", "--id", "--outcome")

    def test_a_source_without_confidence_logs_none(self):
        self.assertEqual(self.finding(reviewer="argon", id="A1", confidence="none").returncode, 0)
        self.assertIsNone(self.rows()[0]["confidence"])

    def test_ids_built_from_file_names_are_kept_as_reported(self):
        ids = ["__init__.py-missing-check", ".gitignore-leak", "[id].tsx-null", "app/a.kt-null", "x" * 128]
        for one in ids:
            with self.subTest(id=one):
                self.assertEqual(self.finding(id=one).returncode, 0)
        self.assertEqual([e["id"] for e in self.rows()], ids)

    def test_a_value_may_start_with_a_dash_after_an_equals_sign(self):
        r = self.finding("--id=-x", "--reason=--mark runs later", id=None, reason=None)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.rows()[0]["id"], self.rows()[0]["reason"]), ("-x", "--mark runs later"))

    def test_every_bad_field_is_named_in_one_message(self):
        self.refused(self.cli("finding"), "ticket key", "--round", "--kind", "--reviewer", "--id", "--severity",
                     "--confidence", "--outcome")
        self.refused(self.finding(key="nfx-1", round="0", kind="partial", reviewer="The Reviewer", id="a b",
                                  severity="critical", confidence="101", outcome="done"),
                     "ticket key", "--round", "--kind", "--reviewer", "--id", "--severity", "--confidence", "--outcome")

    def test_a_flag_with_no_value_is_named_with_the_other_bad_fields(self):
        r = self.cli("finding", "NFX-344", "--round", "0", "--kind", "full", "--reviewer", "r", "--id", "--severity",
                     "--confidence", "5", "--outcome", "fixed")
        self.refused(r, "--round", "--id", "--severity")

    def test_each_bad_value_alone_is_refused(self):
        for flag, values in (("round", (None, "", "x", "-1", "1.5")), ("kind", (None, "Full")), ("reviewer", (None, " ")),
                             ("id", (None, "a`b", "x" * 129)), ("severity", (None, "HIGH")),
                             ("class", (None, "Missing Guard", "x" * 65)),
                             ("problem", (None, "  ", "x" * 301, "two\nlines", "`os.remove(path)` runs")), ("confidence", (None, "-1", "abc")),
                             ("outcome", (None, "none")), ("reason", ("   ", "x" * 301, "two\nlines"))):
            for value in values:
                with self.subTest(flag=flag, value=value):
                    self.refused(self.finding(**{flag: value}), "--" + flag)

    def test_a_findings_folder_never_hides_the_report_render_would_pick(self):
        self.assertEqual(self.cli("decide", "NFX-344", "--decision", "d", "--why", "w", "--rejected", "r", "--evidence",
                                  "scripts/test_session_report.py:1", "--result", "ok", "--name", "wave", "--new").returncode, 0)
        r = self.finding()
        self.assertEqual(r.returncode, 0)
        open(os.path.join(os.path.dirname(r.stdout.strip()), ".DS_Store"), "w").close()
        r = self.cli("render")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("-wave", r.stdout)

    def test_a_reason_that_cannot_be_encoded_is_refused(self):
        self.refused(self.finding(reason="bad \udcff byte"), "--reason")

    def test_quoted_code_is_refused(self):
        self.refused(self.finding(reason="`os.remove(path)` is safe"), "--reason", "never quote code")

    def test_a_secret_is_refused_and_never_echoed(self):
        for flag in ("round", "kind", "reviewer", "id", "severity", "confidence", "class", "problem", "outcome", "reason"):
            with self.subTest(flag=flag):
                r = self.finding(**{flag: GH_SECRET})
                self.refused(r, "looks like a secret")
                self.assertNotIn(GH_SECRET, r.stderr)
        r = self.finding(key=GH_SECRET)
        self.refused(r, "looks like a secret")
        self.assertNotIn(GH_SECRET, r.stderr)

    def test_the_refusal_example_is_a_valid_call(self):
        r = self.cli("finding", "NFX-344")
        self.refused(r)
        example = [line for line in r.stderr.splitlines() if line.startswith("Example: ")][0]
        argv = shlex.split(example[len("Example: "):])
        self.assertEqual(self.cli(*argv[1:]).returncode, 0)

    def test_the_same_id_twice_stays_two_entries(self):
        self.finding(round="1", outcome="fixed", reason=None)
        self.finding(round="2", outcome="open", reason="Its fix was reverted")
        self.assertEqual([(r["round"], r["id"], r["outcome"]) for r in self.rows()], [(1, "H1", "fixed"), (2, "H1", "open")])

    def test_entries_join_the_tickets_decision_folder(self):
        self.cli("decide", "NFX-344", "--decision", "d", "--why", "w", "--rejected", "r", "--evidence", "#1",
                 "--result", "ok", "--date", "2026-11-19")
        r = self.finding()
        self.assertTrue(r.stdout.strip().endswith(os.path.join("2026-11-19-NFX-344", "findings.jsonl")), r.stdout)

    def test_an_unwritable_folder_is_a_plain_error(self):
        with open(self.root, "w") as f:
            f.write("a file where the folder should be")
        r = self.finding()
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("Stopped: the finding was not logged", r.stderr)
        self.assertNotIn("Traceback", r.stderr)

    def test_a_root_inside_the_repo_is_refused(self):
        inside = os.path.join(ROOT, "scratch-findings")
        r = self.cli("finding", "NFX-344", *[a for i in self.FULL.items() for a in i],
                     env=dict(self.env, NOUSFX_REPORT_ROOT=inside))
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("inside a git checkout", r.stderr)
        self.assertFalse(os.path.exists(inside))

    def table(self, key="NFX-344"):
        return self.cli("findings-table", key)

    def test_the_table_has_one_row_per_finding_and_only_the_fixed_columns(self):
        self.finding()
        self.none()
        self.finding(id="M2", severity="med", outcome="fixed", reason=None, problem="The log is read twice")
        r = self.table()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, """## Review findings
| ID | severity | class | problem | disposition |
| --- | --- | --- | --- | --- |
| `H1` | high | missing-guard | `An empty list crashes the parser` | rejected |
| `M2` | med | missing-guard | `The log is read twice` | fixed |
""")

    def test_a_correction_replaces_only_the_entry_it_corrects(self):
        self.finding(round="1", outcome="fixed", reason=None, problem="first")
        self.finding(round="2", outcome="fixed", reason=None, problem="second")
        self.finding(round="1", outcome="open", reason="Correction: its fix was reverted", problem="first")
        rows = [l for l in self.table().stdout.splitlines() if l.startswith("| `")]
        self.assertEqual(rows, ["| `H1` | high | missing-guard | `first` | open |",
                                "| `H1` | high | missing-guard | `second` | fixed |"])

    def test_a_correction_finds_its_own_bug_when_two_share_an_id(self):
        self.finding(outcome="open", problem="first bug")
        self.finding(outcome="open", problem="second bug")
        self.finding(outcome="fixed", reason="Correction: fixed after all", problem="first bug")
        rows = [l for l in self.table().stdout.splitlines() if l.startswith("| `")]
        self.assertEqual(rows, ["| `H1` | high | missing-guard | `first bug` | fixed |",
                                "| `H1` | high | missing-guard | `second bug` | open |"])

    def test_a_correction_that_matches_nothing_keeps_its_own_row(self):
        self.finding(id="H1")
        self.finding(id="H2", outcome="open", reason="Correction: its fix was reverted")
        self.assertEqual(self.table().stdout.count("| `H"), 2)

    def test_hostile_text_stays_inside_its_cell(self):
        self.finding(id="<!--|@bob", problem="Fixes #12 | <img src=x> @bob [a](http://x.test)")
        path = os.path.join(self.root, checkout_project(), "reports")
        log = os.path.join(path, os.listdir(path)[0], "findings.jsonl")
        with open(log, encoding="utf-8") as f:
            row = json.loads(f.readline())
        with open(log, "a", encoding="utf-8") as f:
            f.write(json.dumps(dict(row, id="H9", problem="a` b\n## Heading \\| c", outcome="x | y", severity=GH_SECRET)) + "\n")
        r = self.table()
        lines = r.stdout.splitlines()
        self.assertEqual(lines[3], "| `<!--\\|@bob` | high | missing-guard | "
                                   "`Fixes #12 \\| <img src=x> @bob [a](http://x.test)` | rejected |")
        self.assertEqual(len(lines), 5)
        self.assertIn("| `a' b ## Heading \\ \\| c` |", lines[4])
        self.assertIn("x \\| y", lines[4])
        self.assertNotIn(GH_SECRET, r.stdout + r.stderr)

    def test_rounds_with_no_findings_say_so_and_a_missing_log_fails(self):
        r = self.table()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("no findings log", r.stderr)
        self.none()
        r = self.table()
        self.assertEqual((r.returncode, r.stdout), (0, "## Review findings\nNo findings in 1 logged reviewer call.\n"))

    def test_a_log_from_before_the_new_fields_and_a_torn_line_still_give_a_table(self):
        self.finding()
        path = os.path.join(self.root, checkout_project(), "reports")
        log = os.path.join(path, os.listdir(path)[0], "findings.jsonl")
        with open(log, encoding="utf-8") as f:
            row = json.loads(f.readline())
        del row["class"], row["problem"]
        with open(log, "w", encoding="utf-8") as f:
            f.write(json.dumps(row) + "\n{torn\n")
        r = self.table()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("| `H1` | high | - | - | rejected |", r.stdout)
        self.assertIn("1 unreadable log line was skipped", r.stdout)

    def test_the_table_is_utf8_whatever_the_console_encoding_is(self):
        self.finding(problem="a \u2192 b")
        r = subprocess.run([sys.executable, "-B", SCRIPT, "findings-table", "NFX-344"], cwd=ROOT,
                           env=dict(self.env, PYTHONIOENCODING="cp1252"), capture_output=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("a \u2192 b", r.stdout.decode("utf-8"))

    def test_a_bad_key_is_refused(self):
        self.assertEqual(self.table("nfx").returncode, 2)


if __name__ == "__main__":
    unittest.main()
