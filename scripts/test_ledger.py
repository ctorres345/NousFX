#!/usr/bin/env python3
"""NFX-359: tests for after-merge's ledger.py (one CSV row per merged PR). No network, no real ~/Releases.

Run: python3 -B scripts/test_ledger.py [ClassName]
"""
import contextlib
import csv
import datetime
import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
SCRIPT = os.path.join(ROOT, "claude", "skills", "after-merge", "scripts", "ledger.py")
SKILL = os.path.join(ROOT, "claude", "skills", "after-merge", "SKILL.md")
BRANCH = "cesar/NFX-359"
NOW = datetime.datetime.now(datetime.timezone.utc).replace(microsecond=0)
FIRST, MERGED = NOW - datetime.timedelta(hours=3), NOW + datetime.timedelta(minutes=-30)
TODAY = MERGED.date()


def load(path, name):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def checkout_project():
    common = subprocess.run(["git", "rev-parse", "--path-format=absolute", "--git-common-dir"], cwd=ROOT,
                            capture_output=True, text=True).stdout.strip()
    return os.path.basename(os.path.dirname(common.rstrip("/")))


def pr_json(number=401, branch=BRANCH, body="Review-Gate: x\nReview-Tier: 2 (hooks)\n", merged=None):
    def stamp(t):
        return t.strftime("%Y-%m-%dT%H:%M:%SZ")
    return {"number": number, "state": "MERGED", "mergedAt": merged or stamp(MERGED), "headRefName": branch,
            "body": body, "commits": [{"authoredDate": stamp(FIRST),
                                       "committedDate": stamp(FIRST + datetime.timedelta(hours=1))}]}


def assistant(model, usage, msg_id, branch=BRANCH, tools=()):
    return {"type": "assistant", "gitBranch": branch, "requestId": "r-" + msg_id,
            "message": {"id": msg_id, "model": model, "usage": usage, "content": list(tools)}}


def bash(cmd):
    return {"type": "tool_use", "name": "Bash", "input": {"command": cmd}}


FABLE_INPUT_PER_MTOK = 8.0

class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name
        self.root = os.path.join(self.tmp, "releases")
        self.transcripts = os.path.join(self.tmp, "projects")
        os.makedirs(self.transcripts)
        self.env = dict(os.environ, NOUSFX_REPORT_ROOT=self.root, NOUSFX_TRANSCRIPTS=self.transcripts)
        self.project_dir = os.path.join(self.root, checkout_project())
        self.ledger = os.path.join(self.project_dir, "ledger.csv")

    def write_jsonl(self, path, rows):
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            for r in rows:
                f.write((r if isinstance(r, str) else json.dumps(r)) + "\n")

    def findings(self, key="NFX-359", date=None):
        rows = [
            {"key": key, "round": 1, "kind": "full", "reviewer": "reviewer-high", "id": "H1", "severity": "high",
             "problem": "a", "outcome": "fixed", "reason": ""},
            {"key": key, "round": 1, "kind": "full", "reviewer": "reviewer-high", "id": "M1", "severity": "med",
             "problem": "b", "outcome": "rejected", "reason": "not real"},
            {"key": key, "round": 2, "kind": "full", "reviewer": "reviewer-high", "id": "M2", "severity": "med",
             "problem": "c", "outcome": "fixed", "reason": ""},
            {"key": key, "round": 1, "kind": "full", "reviewer": "reviewer-high", "id": "M1", "severity": "med",
             "problem": "b", "outcome": "fixed", "reason": "Correction: it was real"},
            {"key": key, "round": 3, "kind": "delta", "reviewer": "reviewer-high", "id": None, "severity": None,
             "problem": "", "outcome": "none", "reason": ""},
        ]
        folder = "%s-%s" % (date or TODAY.isoformat(), key)
        self.write_jsonl(os.path.join(self.project_dir, "reports", folder, "findings.jsonl"), rows)

    def session(self, sid="s1", project="-Users-me-repo"):
        main = [
            {"type": "user", "gitBranch": BRANCH, "message": {"content": "go"}},
            assistant("claude-opus-5-6", {"input_tokens": 1000, "output_tokens": 500}, "m1",
                      tools=[bash("python3 -I -B ~/.agents/skills/gemini-review/scripts/review.py --allow-list abc")]),
            assistant("claude-opus-5-6", {"input_tokens": 1000, "output_tokens": 500}, "m1"),
            assistant("claude-opus-5-6", {"input_tokens": 0, "output_tokens": 0}, "m2",
                      tools=[bash("python3 -I -B ~/.agents/skills/gemini-review/scripts/argon_review.py --check")]),
            assistant("claude-opus-5-6", {"input_tokens": 9999999, "output_tokens": 0}, "other", branch="cesar/NFX-1"),
            "not json",
        ]
        self.write_jsonl(os.path.join(self.transcripts, project, sid + ".jsonl"), main)
        fable = [{"type": "assistant", "requestId": "rf", "message": {"id": "f1", "model": "claude-fable-5-2",
                                                                         "usage": {"input_tokens": 100000}}}]
        self.write_jsonl(os.path.join(self.transcripts, project, sid, "subagents", "agent-a.jsonl"), fable)

    def add(self, pr=None, *extra):
        path = os.path.join(self.tmp, "pr.json")
        with open(path, "w") as f:
            json.dump(pr or pr_json(), f)
        return subprocess.run([sys.executable, "-B", SCRIPT, "add", "--pr", str((pr or pr_json())["number"]),
                               "--pr-json", path, *extra], cwd=ROOT, env=self.env, capture_output=True, text=True)

    def rows(self):
        with open(self.ledger, newline="", encoding="utf-8") as f:
            return list(csv.DictReader(f))


class Add(Base):
    def test_a_stubbed_merge_writes_every_column_and_a_rerun_replaces_it(self):
        self.findings()
        self.session()
        r = self.add(None, "--size", "size-M")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, "")
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        row = rows[0]
        mod = load(SCRIPT, "ledger")
        self.assertEqual(tuple(row), mod.COLUMNS)
        for col in mod.COLUMNS:
            self.assertNotEqual(row[col], "", col)
        opus, fable = (1000 * 4.0 + 500 * 20.0) / 1e6, 100000 * FABLE_INPUT_PER_MTOK / 1e6
        self.assertEqual(row, {"date_merged": TODAY.isoformat(), "key": "NFX-359", "pr": "401", "size": "M",
                               "tier": "2", "review_rounds": "2", "high_fixed": "1", "med_fixed": "2",
                               "gemini_calls": "1", "fable_calls": "1", "cost_usd": "%.2f" % (opus + fable), "tokens": "101500",
                               "minutes_to_merge": "150"})
        r = self.add(pr_json(body="Review-Tier: 3 (gate)"), "--size", "L")
        self.assertEqual(r.returncode, 0, r.stderr)
        rows = self.rows()
        self.assertEqual(len(rows), 1)
        self.assertEqual((rows[0]["tier"], rows[0]["size"]), ("3", "L"))

    def test_a_held_lock_makes_add_wait(self):
        mod = load(SCRIPT, "ledger")
        os.makedirs(self.project_dir)
        path = os.path.join(self.tmp, "pr.json")
        with open(path, "w") as f:
            json.dump(pr_json(), f)
        with mod.Lock(self.ledger):
            proc = subprocess.Popen([sys.executable, "-B", SCRIPT, "add", "--pr", "401", "--pr-json", path],
                                    cwd=ROOT, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                pass
            self.assertIsNone(proc.poll(), "add finished while another run held the lock")
            self.assertFalse(os.path.exists(self.ledger))
        out, err = proc.communicate(timeout=30)
        self.assertEqual(proc.returncode, 0, err)
        self.assertEqual([r["pr"] for r in self.rows()], ["401"])

    def test_another_pr_adds_a_row(self):
        self.add()
        self.add(pr_json(number=402, branch="cesar/NFX-360"))
        self.assertEqual([r["pr"] for r in self.rows()], ["401", "402"])

    def test_an_unmerged_pr_is_refused(self):
        pr = pr_json()
        pr["state"] = "OPEN"
        r = self.add(pr)
        self.assertEqual(r.returncode, 2)
        self.assertFalse(os.path.exists(self.ledger))

    def test_two_merges_at_once_keep_both_rows(self):
        results = []

        def run(n):
            path = os.path.join(self.tmp, "pr%d.json" % n)
            with open(path, "w") as f:
                json.dump(pr_json(number=n, branch="cesar/NFX-%d" % n), f)
            results.append(subprocess.run([sys.executable, "-B", SCRIPT, "add", "--pr", str(n), "--pr-json", path],
                                          cwd=ROOT, env=self.env, capture_output=True, text=True))
        threads = [threading.Thread(target=run, args=(n,)) for n in range(500, 508)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertTrue(all(r.returncode == 0 for r in results), [r.stderr for r in results])
        self.assertEqual(sorted(int(r["pr"]) for r in self.rows()), list(range(500, 508)))

    def test_the_ledger_never_goes_inside_the_checkout(self):
        env = dict(self.env, NOUSFX_REPORT_ROOT=os.path.join(ROOT, "tmp-ledger"))
        path = os.path.join(self.tmp, "pr.json")
        with open(path, "w") as f:
            json.dump(pr_json(), f)
        r = subprocess.run([sys.executable, "-B", SCRIPT, "add", "--pr", "401", "--pr-json", path],
                           cwd=ROOT, env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 2)
        self.assertFalse(os.path.exists(os.path.join(ROOT, "tmp-ledger")))

    def test_fable_calls_count_without_a_price_record(self):
        ledger = load(SCRIPT, "ledger")
        ledger.PRICES = {}
        self.assertEqual(ledger.family("claude-fable-5-2"), "fable")

    def test_prices_and_cost_match_usage_report(self):
        usage = load(os.path.join(ROOT, "scripts", "usage-report.py"), "usage_report")
        ledger = load(SCRIPT, "ledger")
        self.assertEqual(ledger.PRICES, usage.PRICES)
        u = {"input_tokens": 123, "output_tokens": 456, "cache_read_input_tokens": 789,
             "cache_creation_input_tokens": 1011}
        for model in ("claude-fable-5-2", "claude-opus-5-6", "claude-haiku-5-5", "gpt-x"):
            self.assertEqual(ledger.cost(ledger.family(model), u), usage.cost(usage.family(model), u), model)

    def test_tier_is_read_like_the_gate_reads_it(self):
        gate = load(os.path.join(ROOT, "claude", "hooks", "review-gate.py"), "review_gate")
        ledger = load(SCRIPT, "ledger")
        for body in ("Review-Tier: 2 (hooks)", "Summary\r\nReview-Tier: 3\r\n", "a\rReview-Tier: 1\r", "  review-tier: 3", "x\nReview-Tier: 1 override: computed 2, why\n",
                     "Review-Tier: 0\nReview-Tier: 3", "no line"):
            tiers = gate.body_tiers(body.replace("\r\n", "\n").replace("\r", "\n"))
            self.assertEqual(ledger.tier_from_body(body), str(tiers[0][1]) if tiers else "", body)

    def test_after_merge_runs_it_and_never_blocks_on_it(self):
        with open(SKILL, encoding="utf-8") as f:
            text = f.read()
        self.assertIn("~/.agents/skills/after-merge/scripts/ledger.py add --pr <n>", text)
        self.assertIn("any non-zero exit is a warning: report it and go on", text)


class Transcripts(Base):
    def facts(self, since=None, until=None):
        mod = load(SCRIPT, "ledger")
        old = os.environ.get("NOUSFX_TRANSCRIPTS")
        os.environ["NOUSFX_TRANSCRIPTS"] = self.transcripts
        try:
            return mod.transcript_facts(BRANCH, since, until)
        finally:
            os.environ.pop("NOUSFX_TRANSCRIPTS") if old is None else os.environ.__setitem__("NOUSFX_TRANSCRIPTS", old)

    def test_a_subagent_on_another_branch_is_not_counted(self):
        self.write_jsonl(os.path.join(self.transcripts, "p", "s1.jsonl"), [
            assistant("claude-opus-5-6", {"input_tokens": 1000}, "a1"),
            assistant("claude-opus-5-6", {"input_tokens": 1000}, "a2", branch="cesar/NFX-360")])
        self.write_jsonl(os.path.join(self.transcripts, "p", "s1", "subagents", "agent-x.jsonl"), [
            assistant("claude-fable-5-2", {"input_tokens": 1000000}, "x1", branch="cesar/NFX-360")])
        facts = self.facts()
        self.assertEqual((facts["fable_calls"], facts["tokens"]), ("0", "1000"))

    def test_lines_outside_the_pr_window_are_not_counted(self):
        def at(day, msg_id):
            d = assistant("claude-opus-5-6", {"input_tokens": 1000}, msg_id)
            d["timestamp"] = "2026-12-%02dT12:00:00.000Z" % day
            return d
        self.write_jsonl(os.path.join(self.transcripts, "p", "s.jsonl"), [at(1, "old"), at(10, "in"), at(20, "after")])
        start = datetime.datetime(2026, 12, 9, tzinfo=datetime.timezone.utc)
        end = datetime.datetime(2026, 12, 11, tzinfo=datetime.timezone.utc)
        os.utime(os.path.join(self.transcripts, "p", "s.jsonl"), (end.timestamp(), end.timestamp()))
        self.assertEqual(self.facts(start, end)["tokens"], "1000")

    def test_a_gemini_call_seen_twice_counts_once(self):
        call = dict(bash("python -I -B C:\\Users\\me\\.agents\\skills\\gemini-review\\scripts\\review.py x"), id="tu1")
        line = assistant("claude-opus-5-6", {"input_tokens": 1}, "g1", tools=[call])
        self.write_jsonl(os.path.join(self.transcripts, "p", "s.jsonl"), [line])
        self.write_jsonl(os.path.join(self.transcripts, "p", "s2.jsonl"), [line])
        self.assertEqual(self.facts()["gemini_calls"], "1")


class NoTranscript(Base):
    def test_a_pr_with_no_local_transcript_writes_empty_cost_columns(self):
        self.findings()
        r = self.add(None, "--size", "S")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("no local transcript", r.stderr)
        row = self.rows()[0]
        for col in ("gemini_calls", "fable_calls", "cost_usd", "tokens"):
            self.assertEqual(row[col], "", col)
        self.assertEqual((row["tier"], row["review_rounds"], row["size"]), ("2", "2", "S"))

    def test_a_changed_transcript_format_empties_cost_and_keeps_the_row(self):
        self.write_jsonl(os.path.join(self.transcripts, "p", "s.jsonl"),
                         [{"type": "assistant", "gitBranch": BRANCH, "message": {"tokens": 5}}])
        r = self.add()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("carry no usage", r.stderr)
        row = self.rows()[0]
        self.assertEqual((row["cost_usd"], row["tokens"]), ("", ""))

    def test_renamed_usage_keys_empty_cost_and_keep_the_row(self):
        self.write_jsonl(os.path.join(self.transcripts, "p", "s.jsonl"), [
            assistant("claude-opus-5-6", {"inputTokens": 1000, "outputTokens": 5}, "m1"),
            assistant("claude-opus-5-6", {"input_tokens": None}, "m2")])
        r = self.add()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("carry no usage", r.stderr)
        row = self.rows()[0]
        self.assertEqual((row["cost_usd"], row["tokens"], row["gemini_calls"]), ("", "", "0"))

    def test_an_unreadable_review_log_keeps_the_row(self):
        mod = load(SCRIPT, "ledger")

        def broken(*_args):
            raise PermissionError("denied")
        mod.review_facts = broken
        path = os.path.join(self.tmp, "pr.json")
        with open(path, "w") as f:
            json.dump(pr_json(), f)
        args = mod.argparse.Namespace(pr=401, key=None, size=None, pr_json=path)
        old = dict(os.environ)
        os.environ.update(NOUSFX_REPORT_ROOT=self.root, NOUSFX_TRANSCRIPTS=self.transcripts)
        err = io.StringIO()
        try:
            with contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                self.assertEqual(mod.cmd_add(args), 0)
        finally:
            os.environ.clear()
            os.environ.update(old)
        self.assertIn("could not read the review log", err.getvalue())
        self.assertEqual(self.rows()[0]["review_rounds"], "")

    def test_missing_review_facts_stay_empty(self):
        r = self.add(pr_json(body="no tier here"))
        self.assertEqual(r.returncode, 0, r.stderr)
        row = self.rows()[0]
        for col in ("tier", "review_rounds", "high_fixed", "med_fixed", "size"):
            self.assertEqual(row[col], "", col)


class Summary(Base):
    def test_summary_prints_medians_by_tier_and_size(self):
        rows = [
            ("2", "M", "2", "1.00", "60"),
            ("2", "M", "4", "3.00", "120"),
            ("3", "L", "5", "10.00", "600"),
            ("3", "M", "3", "", "300"),
        ]
        os.makedirs(self.project_dir)
        mod = load(SCRIPT, "ledger")
        with open(self.ledger, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=mod.COLUMNS)
            w.writeheader()
            for i, (tier, size, rounds, cost, minutes) in enumerate(rows):
                w.writerow({"date_merged": TODAY.isoformat(), "key": "NFX-%d" % (i + 1), "pr": str(i + 1),
                            "size": size, "tier": tier, "review_rounds": rounds, "cost_usd": cost,
                            "minutes_to_merge": minutes})
            w.writerow({"date_merged": (TODAY - datetime.timedelta(weeks=20)).isoformat(), "key": "NFX-99",
                        "pr": "99", "size": "M", "tier": "2", "review_rounds": "50", "cost_usd": "99"})
        r = subprocess.run([sys.executable, "-B", SCRIPT, "summary", "--weeks", "8"], cwd=ROOT, env=self.env,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        out = r.stdout
        self.assertIn("4 PRs merged", out)
        tier_part, size_part = out.split("Medians by size:")
        self.assertIn("| 2 | 2 | 3 | - | - | - | - | 2 | 90 |", tier_part)
        self.assertIn("| 3 | 2 | 4 | - | - | - | - | 10 | 450 |", tier_part)
        self.assertIn("| M | 3 | 3 | - | - | - | - | 2 | 120 |", size_part)
        self.assertIn("| L | 1 | 5 | - | - | - | - | 10 | 600 |", size_part)

    def test_an_empty_ledger_says_so(self):
        r = subprocess.run([sys.executable, "-B", SCRIPT, "summary"], cwd=ROOT, env=self.env,
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("0 PRs merged", r.stdout)


if __name__ == "__main__":
    unittest.main()
