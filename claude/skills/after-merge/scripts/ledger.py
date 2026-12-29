#!/usr/bin/env python3
"""ledger: one CSV row per merged PR, so harness costs can be judged per ticket (NFX-359).

Usage:
  ledger.py add --pr N [--key KEY] [--size S] [--pr-json FILE]
  ledger.py summary [--weeks 8] [--project NAME]

`add` (after-merge runs it once per merge, from the repo) writes one row to <root>/<project>/ledger.csv:
date merged, key, PR, size label, review tier, review rounds, high and med findings fixed, Gemini and Fable calls,
estimated cost and tokens, minutes from first commit to merge. A second `add` for the same PR replaces its row.
<root> is $NOUSFX_REPORT_ROOT or ~/Releases, and <project> is the folder holding the common git dir, as for
session_report.py, so the file never sits in a worktree.

Where each value comes from:
- merge date, first commit, branch, body: `gh pr view N` (or --pr-json FILE, the same JSON).
- key: --key, else the branch `<prefix>/<KEY>`. size: --size (the ticket's size label, `size-M` or `M`).
- tier: the PR body's `Review-Tier: N` line.
- rounds and findings fixed: findings.jsonl in the newest `<root>/<project>/reports/<date>-<KEY>/` folder.
- Gemini calls, Fable calls, cost, tokens: Claude Code transcripts ($NOUSFX_TRANSCRIPTS or ~/.claude/projects),
  every line whose gitBranch is the PR's branch, and the subagent files of those sessions. Cost uses the same
  list prices as scripts/usage-report.py: on a subscription plan it is a relative weight, not a bill.
A value that cannot be found stays empty, never guessed: a PR made in a cloud thread has no local transcript,
so its cost columns are empty. Each gap prints one `ledger: warning:` line on stderr; the row is still written.

`summary` prints medians per review tier and per size label for rows merged in the last N weeks.

Exit 0 done (warnings included), 1 the row could not be written, 2 refused input (nothing written).
after-merge treats any non-zero exit as a warning and goes on.
"""
import argparse
import csv
import datetime
import glob
import io
import json
import os
import re
import statistics
import subprocess
import sys
import time

KEY_RE = re.compile(r"^[A-Z][A-Z0-9]{0,9}-[1-9][0-9]{0,6}$")
TIER_RE = re.compile(r"^\s*Review-Tier:\s*([0-3])\b", re.M)
GEMINI_RE = re.compile(r"gemini-review/scripts/(argon_review|review)\.py")
COLUMNS = ("date_merged", "key", "pr", "size", "tier", "review_rounds", "high_fixed", "med_fixed",
           "gemini_calls", "fable_calls", "cost_usd", "tokens", "minutes_to_merge")

# Same table as scripts/usage-report.py (test_ledger.py checks they match): $/MTok input, output, cache read.
# Cache writes are estimated at 1.25x input. Each script ships alone, so both copies stay.
PRICES = {
    "fable": (10.0, 50.0, 0.25),
    "opus": (4.0, 20.0, 0.20),
    "sonnet": (2.0, 10.0, 0.10),
    "haiku": (0.10, 0.50, 0.01),
}


def warn(message):
    print("ledger: warning: " + message, file=sys.stderr)


def die(message, code=1):
    print("ledger: " + message, file=sys.stderr)
    sys.exit(code)


# ---- where things live ------------------------------------------------------------------------------------

def report_root():
    return os.path.realpath(os.path.expanduser(os.environ.get("NOUSFX_REPORT_ROOT") or "~/Releases"))


def git(*args):
    try:
        r = subprocess.run(["git", *args], capture_output=True, text=True)
    except OSError:
        return ""
    return r.stdout.strip() if r.returncode == 0 else ""


def repo_paths():
    """(top, common git dir), absolute; empty strings outside git."""
    top = git("rev-parse", "--show-toplevel")
    common = git("rev-parse", "--path-format=absolute", "--git-common-dir")
    return top, common


def project_name(repo):
    common = repo[1]
    return os.path.basename(os.path.dirname(common.rstrip("/"))) if common else os.path.basename(os.getcwd())


def inside_checkout(path, repo):
    target = os.path.realpath(path)
    top, common = repo
    for p in (top, common, os.path.dirname(common.rstrip("/")) if common else ""):
        if p:
            p = os.path.realpath(p)
            if target == p or target.startswith(p + os.sep):
                return True
    return False


# ---- facts from the PR ------------------------------------------------------------------------------------

def load_pr(args):
    if args.pr_json:
        with open(args.pr_json, encoding="utf-8") as f:
            return json.load(f)
    r = subprocess.run(["gh", "pr", "view", str(args.pr), "--json", "number,state,mergedAt,headRefName,body,commits"],
                       capture_output=True, text=True)
    if r.returncode != 0:
        die("gh pr view %s failed: %s" % (args.pr, (r.stderr or "").strip()[:300]))
    return json.loads(r.stdout)


def parse_time(value):
    if not value:
        return None
    try:
        return datetime.datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def first_commit_time(pr):
    times = []
    for c in pr.get("commits") or []:
        for field in ("authoredDate", "committedDate"):
            t = parse_time(c.get(field))
            if t:
                times.append(t)
    return min(times) if times else None


def tier_from_body(body):
    found = TIER_RE.findall(body or "")
    return found[-1] if found else ""


def key_from_branch(branch):
    tail = (branch or "").rsplit("/", 1)[-1]
    return tail if KEY_RE.match(tail) else ""


def size_label(value):
    value = (value or "").strip()
    value = value[5:] if value.lower().startswith("size-") else value
    return value.upper() if re.fullmatch(r"[A-Za-z]{1,4}", value) else ""


# ---- facts from the review log -----------------------------------------------------------------------------

def final_findings(rows):
    """Each `Correction:` entry in the place of the one it corrects (same rule as session_report.py)."""
    def same(row):
        return tuple(row.get(f) for f in ("round", "kind", "reviewer", "id"))
    out = []
    for row in rows:
        at = [i for i, old in enumerate(out) if same(old) == same(row)]
        at = [i for i in at if out[i].get("problem") == row.get("problem")] or at
        if at and str(row.get("reason")).startswith("Correction:"):
            out[at[-1]] = row
        else:
            out.append(row)
    return out


def review_facts(project_dir, key):
    """{review_rounds, high_fixed, med_fixed} from the newest report folder for KEY; empty values when none."""
    empty = {"review_rounds": "", "high_fixed": "", "med_fixed": ""}
    pattern = re.compile(r"^\d{4}-\d{2}-\d{2}-%s$" % re.escape(key))
    parent = os.path.join(project_dir, "reports")
    folders = sorted(d for d in os.listdir(parent) if pattern.match(d)) if os.path.isdir(parent) else []
    paths = [os.path.join(parent, d, "findings.jsonl") for d in reversed(folders)]
    path = next((p for p in paths if os.path.isfile(p)), None)
    if not path:
        warn("no findings.jsonl for %s: review rounds and findings fixed stay empty." % key)
        return empty
    rows = []
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                row = json.loads(line)
            except ValueError:
                continue
            if isinstance(row, dict) and isinstance(row.get("round"), int):
                rows.append(row)
    full = [r["round"] for r in rows if r.get("kind") == "full"]
    if not rows:
        warn("findings.jsonl for %s holds no readable rounds: its columns stay empty." % key)
        return empty
    fixed = [r for r in final_findings(rows) if r.get("outcome") == "fixed"]
    return {"review_rounds": str(max(full)) if full else "0",
            "high_fixed": str(sum(r.get("severity") == "high" for r in fixed)),
            "med_fixed": str(sum(r.get("severity") == "med" for r in fixed))}


# ---- facts from the transcripts ----------------------------------------------------------------------------

def family(model):
    for name in PRICES:
        if name in (model or ""):
            return name
    return "other"


def cost(fam, u):
    p = PRICES.get(fam)
    if not p:
        return 0.0
    return (u.get("input_tokens", 0) * p[0] + u.get("output_tokens", 0) * p[1]
            + u.get("cache_read_input_tokens", 0) * p[2] + u.get("cache_creation_input_tokens", 0) * p[0] * 1.25) / 1e6


def read_lines(path):
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict):
                yield d


def transcript_facts(branch, since):
    """{gemini_calls, fable_calls, cost_usd, tokens} for the lines on BRANCH; empty values when none are found.

    A main session counts line by line (its gitBranch); a subagent file counts whole when its session touched the
    branch, or line by line otherwise. Files last written before `since` (the first commit, less a day) are skipped."""
    empty = {"gemini_calls": "", "fable_calls": "", "cost_usd": "", "tokens": ""}
    root = os.path.expanduser(os.environ.get("NOUSFX_TRANSCRIPTS") or "~/.claude/projects")
    if not branch or not os.path.isdir(root):
        warn("no local transcripts (%s): cost and call columns stay empty." % ("no branch" if not branch else root))
        return empty
    cutoff = since.timestamp() - 86400 if since else 0
    files = [p for p in glob.glob(os.path.join(root, "*", "**", "*.jsonl"), recursive=True)
             if os.path.getmtime(p) >= cutoff]
    mains = [p for p in files if os.sep + "subagents" + os.sep not in p]
    subs = [p for p in files if os.sep + "subagents" + os.sep in p]
    seen, matched_sessions = set(), set()
    totals = {"lines": 0, "usage": 0, "gemini": 0, "fable_agents": 0, "cost": 0.0, "tokens": 0}

    def count(d, fable_hit):
        msg = d.get("message") if isinstance(d.get("message"), dict) else {}
        totals["lines"] += 1
        if d.get("type") != "assistant":
            return fable_hit
        content = msg.get("content")
        if isinstance(content, list):
            for b in content:
                if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "Bash":
                    cmd = str((b.get("input") or {}).get("command") or "")
                    if GEMINI_RE.search(cmd) and "--check" not in cmd:
                        totals["gemini"] += 1
        u = msg.get("usage")
        if not isinstance(u, dict):
            return fable_hit
        key = (msg.get("id"), d.get("requestId"))
        if msg.get("id") and key in seen:
            return fable_hit
        if msg.get("id"):
            seen.add(key)
        fam = family(msg.get("model"))
        totals["usage"] += 1
        totals["cost"] += cost(fam, u)
        totals["tokens"] += sum(int(u.get(k, 0) or 0) for k in ("input_tokens", "output_tokens",
                                                               "cache_read_input_tokens", "cache_creation_input_tokens"))
        return fable_hit or fam == "fable"

    for path in mains:
        sid = os.path.splitext(os.path.basename(path))[0]
        for d in read_lines(path):
            if d.get("gitBranch") == branch:
                matched_sessions.add((os.path.dirname(path), sid))
                count(d, False)
    for path in subs:
        session_dir = os.path.dirname(os.path.dirname(path))  # <project>/<sid>/subagents/x.jsonl
        whole = (os.path.dirname(session_dir), os.path.basename(session_dir)) in matched_sessions
        fable_hit = False
        for d in read_lines(path):
            if whole or d.get("gitBranch") == branch:
                fable_hit = count(d, fable_hit)
        totals["fable_agents"] += fable_hit
    if not totals["lines"]:
        warn("no local transcript for branch %s (a cloud thread?): cost and call columns stay empty." % branch)
        return empty
    gemini, fable = str(totals["gemini"]), str(totals["fable_agents"])
    if not totals["usage"]:
        warn("transcript lines for %s carry no usage (format changed?): cost columns stay empty." % branch)
        return dict(empty, gemini_calls=gemini, fable_calls=fable)
    return {"gemini_calls": gemini, "fable_calls": fable,
            "cost_usd": "%.2f" % totals["cost"], "tokens": str(totals["tokens"])}


# ---- the ledger file ---------------------------------------------------------------------------------------

class Lock:
    """An exclusive lock on <ledger>.lock, so two merges at once never drop a row. Waits up to 30 s."""

    def __init__(self, path):
        self.path = path + ".lock"
        self.fd = None

    def __enter__(self):
        self.fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o644)
        deadline = time.monotonic() + 30
        while True:
            try:
                if os.name == "nt":
                    import msvcrt
                    os.lseek(self.fd, 0, os.SEEK_SET)
                    msvcrt.locking(self.fd, msvcrt.LK_NBLCK, 1)
                else:
                    import fcntl
                    fcntl.flock(self.fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                return self
            except OSError:
                if time.monotonic() > deadline:
                    os.close(self.fd)
                    raise OSError("the ledger is locked by another run: %s" % self.path)
                time.sleep(0.1)

    def __exit__(self, *exc):
        try:
            if os.name == "nt":
                import msvcrt
                os.lseek(self.fd, 0, os.SEEK_SET)
                msvcrt.locking(self.fd, msvcrt.LK_UNLCK, 1)
            else:
                import fcntl
                fcntl.flock(self.fd, fcntl.LOCK_UN)
        finally:
            os.close(self.fd)


def read_rows(path):
    if not os.path.isfile(path):
        return []
    with open(path, newline="", encoding="utf-8") as f:
        return [r for r in csv.DictReader(f) if r.get("pr")]


def write_row(path, row):
    """Replace the row with the same PR number, or append; written beside the file, then swapped in."""
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with Lock(path):
        rows = [r for r in read_rows(path) if r.get("pr") != row["pr"]] + [row]
        rows.sort(key=lambda r: (r.get("date_merged") or "", r.get("pr") or ""))
        buf = io.StringIO()
        w = csv.DictWriter(buf, fieldnames=COLUMNS, extrasaction="ignore", lineterminator="\n")
        w.writeheader()
        for r in rows:
            w.writerow({c: r.get(c) or "" for c in COLUMNS})
        tmp = "%s.%d.tmp" % (path, os.getpid())
        with open(tmp, "w", newline="", encoding="utf-8") as f:
            f.write(buf.getvalue())
        os.replace(tmp, path)


# ---- commands ----------------------------------------------------------------------------------------------

def cmd_add(args):
    if args.key and not KEY_RE.match(args.key):
        die("--key must look like NFX-359.", 2)
    repo = repo_paths()
    project_dir = os.path.join(report_root(), project_name(repo))
    if inside_checkout(project_dir, repo):
        die("the ledger folder %s is inside a git checkout. Set NOUSFX_REPORT_ROOT outside it." % project_dir, 2)
    pr = load_pr(args)
    if pr.get("state") and pr.get("state") != "MERGED":
        die("PR %s is %s, not merged: nothing written." % (args.pr, pr.get("state")), 2)
    branch = pr.get("headRefName") or ""
    key = args.key or key_from_branch(branch)
    if not key:
        warn("no ticket key in branch %r: pass --key. Review columns stay empty." % branch)
    merged = parse_time(pr.get("mergedAt"))
    first = first_commit_time(pr)
    row = {"date_merged": merged.date().isoformat() if merged else "", "key": key,
           "pr": str(pr.get("number") or args.pr), "size": size_label(args.size),
           "tier": tier_from_body(pr.get("body")),
           "minutes_to_merge": str(max(0, round((merged - first).total_seconds() / 60))) if merged and first else ""}
    if args.size and not row["size"]:
        warn("--size %r is not a size label like size-M: the size stays empty." % args.size)
    if not row["tier"]:
        warn("no Review-Tier line in the PR body: the tier stays empty.")
    if not merged:
        warn("no merge time: the date and minutes stay empty.")
    row.update(review_facts(project_dir, key) if key else {"review_rounds": "", "high_fixed": "", "med_fixed": ""})
    try:
        row.update(transcript_facts(branch, first))
    except (OSError, ValueError, TypeError, AttributeError) as e:  # a format change must not lose the row
        warn("could not read the transcripts (%s): cost and call columns stay empty." % e)
    path = os.path.join(project_dir, "ledger.csv")
    try:
        write_row(path, row)
    except OSError as e:
        die("the row was not written: %s" % e)
    print(path)
    print(",".join(row.get(c, "") for c in COLUMNS))
    return 0


def median(values):
    nums = []
    for v in values:
        try:
            nums.append(float(v))
        except (TypeError, ValueError):
            continue
    if not nums:
        return "-"
    m = statistics.median(nums)
    return ("%.2f" % m) if m != int(m) else str(int(m))


def cmd_summary(args):
    project = args.project or project_name(repo_paths())
    path = os.path.join(report_root(), project, "ledger.csv")
    rows = read_rows(path)
    since = (datetime.date.today() - datetime.timedelta(weeks=args.weeks)).isoformat()
    rows = [r for r in rows if (r.get("date_merged") or "") >= since]
    print("Ledger %s: %d PRs merged since %s" % (path, len(rows), since))
    if not rows:
        return 0
    stats = ("review_rounds", "high_fixed", "med_fixed", "gemini_calls", "fable_calls", "cost_usd", "minutes_to_merge")
    head = "| %s | PRs | %s |" % ("{}", " | ".join(s.replace("_", " ") for s in stats))
    for label, field in (("tier", "tier"), ("size", "size")):
        print("\nMedians by %s:" % label)
        print(head.format(label))
        print("|" + "---|" * (len(stats) + 2))
        groups = {}
        for r in rows:
            groups.setdefault(r.get(field) or "unknown", []).append(r)
        for name in sorted(groups):
            g = groups[name]
            print("| %s | %d | %s |" % (name, len(g), " | ".join(median(r.get(s) for r in g) for s in stats)))
    return 0


def main(argv):
    ap = argparse.ArgumentParser(description="Per-ticket ledger of merged PRs (NFX-359).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="write the row for one merged PR")
    a.add_argument("--pr", type=int, required=True)
    a.add_argument("--key")
    a.add_argument("--size")
    a.add_argument("--pr-json", help="gh pr view JSON from a file (tests)")
    s = sub.add_parser("summary", help="medians per tier and size")
    s.add_argument("--weeks", type=int, default=8)
    s.add_argument("--project")
    args = ap.parse_args(argv[1:])
    return cmd_add(args) if args.cmd == "add" else cmd_summary(args)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv))
    except SystemExit:
        raise
    except Exception as e:  # never a traceback in after-merge: one warning line, exit 1
        die("unexpected error, no row written: %s: %s" % (type(e).__name__, e))
