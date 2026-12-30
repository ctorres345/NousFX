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
- rounds and findings fixed: findings.jsonl in the newest `<root>/<project>/reports/<date>-<KEY>/` folder. It is
  per ticket, so every PR of a ticket with several PRs shows the ticket's numbers.
- tier: the PR body's `Review-Tier: N` line, read as claude/hooks/review-gate.py's body_tiers reads it (first readable line; test_ledger.py checks).
- Gemini calls, Fable calls, cost, tokens: Claude Code transcripts ($NOUSFX_TRANSCRIPTS or ~/.claude/projects),
  every line whose gitBranch is the PR's branch, and the subagent files of those sessions. Only lines that hold the
  branch are decoded, and only files written since the first commit (or 30 days before the merge when the PR has
  no commit dates), and only lines stamped from a day before the first commit to the merge, so a second PR on the
  same branch does not count the first one's work. A reply split over several lines counts once, and so does a
  Gemini call. A subagent line that names another branch is skipped even in a session that touched this one, so
  a subagent run in its own worktree (another branch) is not counted. Cost uses the list prices in
  harness/models.toml, as scripts/usage-report.py does (cache writes at 1.25x input): on a subscription plan it is a relative weight, not a bill.
- The report folder rules (root, project, dated folders, corrections) come from review-loop's session_report.py.
A value that cannot be found stays empty, never guessed: a PR made in a cloud thread has no local transcript,
so its cost columns are empty. Each gap prints one `ledger: warning:` line on stderr; the row is still written,
also when a transcript format change breaks the parsing. An unexpected error prints one line, never a traceback.

`summary` prints medians per review tier and per size label for rows merged in the last N weeks.

Exit 0 done (warnings included), 1 the row could not be written, 2 refused input (nothing written).
after-merge treats any non-zero exit as a warning and goes on.
"""
import argparse
import csv
import datetime
import glob
import json
import os
import re
import statistics
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
try:
    sys.path.insert(0, os.path.join(HERE, "..", "..", "review-loop", "scripts"))
    import session_report as sr  # noqa: E402  (review-loop's folder is put on sys.path just above)
except Exception as e:
    print("ledger: cannot import review-loop's scripts/session_report.py (%s); run from the NousFX skill link" % e,
          file=sys.stderr)
    sys.exit(1)

KEY_RE = sr.KEY_RE
TIER_LINE = re.compile(r"^[ \t]*Review-Tier:(.*)$", re.I | re.M)
TIER_VALUE = re.compile(r"[ \t]+([0-3])(?=[ \t]|$)")
GEMINI_RE = re.compile(r"gemini-review/scripts/(argon_review|review)\.py")
COLUMNS = ("date_merged", "key", "pr", "size", "tier", "review_rounds", "high_fixed", "med_fixed",
           "gemini_calls", "fable_calls", "cost_usd", "tokens", "minutes_to_merge")



def load_prices():
    """$/MTok per family from the [prices.*] record in harness/models.toml (NFX-354). The skill folder is a link
    into the NousFX clone, so the real path of this file leads to it. {} (and a warning) when it cannot be read:
    costs then stay empty, never guessed."""
    path = os.path.join(os.path.dirname(os.path.realpath(__file__)), "..", "..", "..", "..", "harness", "models.toml")
    try:
        import tomllib
        with open(path, "rb") as f:
            rows = tomllib.load(f).get("prices") or {}
        return {fam: (float(r["input"]), float(r["output"]), float(r["cache_read"])) for fam, r in rows.items()}
    except (ImportError, OSError, ValueError, KeyError, TypeError, AttributeError) as e:
        print("ledger: warning: cannot read the prices in %s (%s): cost stays empty." % (os.path.normpath(path), e),
              file=sys.stderr)
        return {}


PRICES = load_prices()
FAMILIES_COUNTED_WITHOUT_PRICES = ("fable", "opus", "sonnet", "haiku")


def warn(message):
    print("ledger: warning: " + message, file=sys.stderr)


def die(message, code=1):
    print("ledger: " + message, file=sys.stderr)
    sys.exit(code)


def inside_checkout(path, repo):
    target = os.path.realpath(path)
    top, common = repo
    for p in (top, common, os.path.dirname(common.rstrip("/")) if common else ""):
        if p and (target == os.path.realpath(p) or target.startswith(os.path.realpath(p) + os.sep)):
            return True
    return False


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
    """The first readable `Review-Tier:` line's tier, as CI reads it (CI reads the body in text mode, so CRLF
    counts as a line end); empty when none."""
    body = (body or "").replace("\r\n", "\n").replace("\r", "\n")
    for m in TIER_LINE.finditer(body):
        v = TIER_VALUE.match(m.group(1))
        if v:
            return v.group(1)
    return ""


def key_from_branch(branch):
    tail = (branch or "").rsplit("/", 1)[-1]
    return tail if KEY_RE.match(tail) else ""


def size_label(value):
    value = (value or "").strip()
    value = value[5:] if value.lower().startswith("size-") else value
    return value.upper() if re.fullmatch(r"[A-Za-z]{1,4}", value) else ""


def review_facts(project_dir, key):
    """{review_rounds, high_fixed, med_fixed} from the newest report folder for KEY; empty values when none."""
    empty = {"review_rounds": "", "high_fixed": "", "med_fixed": ""}
    if not key:
        return empty
    parent = os.path.join(project_dir, "reports")
    paths = [os.path.join(parent, d, "findings.jsonl") for d in reversed(sr.dated_folders(parent, key))]
    path = next((p for p in paths if os.path.isfile(p)), None)
    if not path:
        warn("no findings.jsonl for %s: review rounds and findings fixed stay empty." % key)
        return empty
    rows = [r for r in sr.read_jsonl(path) if isinstance(r, dict) and isinstance(r.get("round"), int)]
    if not rows:
        warn("findings.jsonl for %s holds no readable rounds: its columns stay empty." % key)
        return empty
    full = [r["round"] for r in rows if r.get("kind") == "full"]
    fixed = [r for r in sr.final_findings(rows) if r.get("outcome") == "fixed"]
    return {"review_rounds": str(max(full)) if full else "0",
            "high_fixed": str(sum(r.get("severity") == "high" for r in fixed)),
            "med_fixed": str(sum(r.get("severity") == "med" for r in fixed))}


def family(model):
    for name in FAMILIES_COUNTED_WITHOUT_PRICES:
        if name in (model or ""):
            return name
    return "other"


USAGE_KEYS = ("input_tokens", "output_tokens", "cache_read_input_tokens", "cache_creation_input_tokens")


def tokens(u):
    """The four known usage counts as ints (a null or non-number is 0), or None when none of them is a number:
    renamed keys must leave the cost empty, not read as 0."""
    known = [u.get(k) for k in USAGE_KEYS]
    if not any(isinstance(v, int) and not isinstance(v, bool) for v in known):
        return None
    return [v if isinstance(v, int) and not isinstance(v, bool) else 0 for v in known]


def cost(fam, u):
    p = PRICES.get(fam)
    t = tokens(u)
    if not p or t is None:
        return 0.0
    return (t[0] * p[0] + t[1] * p[1] + t[2] * p[2] + t[3] * p[0] * 1.25) / 1e6


def read_lines(path, needle=None):
    """Each JSON object line of a transcript. With a needle, only lines holding it are decoded: most lines of most
    files belong to other branches, and decoding them all would make after-merge slow."""
    with open(path, encoding="utf-8", errors="replace") as f:
        for line in f:
            if needle and needle not in line:
                continue
            try:
                d = json.loads(line)
            except ValueError:
                continue
            if isinstance(d, dict):
                yield d


class Totals:
    def __init__(self, start=None, end=None):
        self.lines = self.usage = self.gemini = self.fable_agents = self.tokens = 0
        self.cost = 0.0
        self.seen = set()
        self.tools = set()
        self.start, self.end = start, end

    def in_window(self, d):
        """False for a line stamped outside [start, end]: an earlier PR on the same branch, or work after the merge.
        A line with no readable timestamp counts."""
        t = parse_time(d.get("timestamp"))
        if not t or t.tzinfo is None:
            return True
        return not ((self.start and t < self.start) or (self.end and t > self.end))

    def count(self, d):
        """Add one transcript line. True when it is a Fable reply."""
        if not self.in_window(d):
            return False
        self.lines += 1
        msg = d.get("message") if isinstance(d.get("message"), dict) else {}
        if d.get("type") != "assistant":
            return False
        content = msg.get("content")
        for b in content if isinstance(content, list) else ():
            if isinstance(b, dict) and b.get("type") == "tool_use" and b.get("name") == "Bash":
                cmd = str((b.get("input") or {}).get("command") or "").replace("\\", "/")
                if GEMINI_RE.search(cmd) and "--check" not in cmd and b.get("id") not in self.tools:
                    if b.get("id"):
                        self.tools.add(b.get("id"))
                    self.gemini += 1
        u = msg.get("usage")
        counts = tokens(u) if isinstance(u, dict) else None
        if counts is None:
            return False
        key = (msg.get("id"), d.get("requestId"))
        if msg.get("id"):
            if key in self.seen:
                return False
            self.seen.add(key)
        fam = family(msg.get("model"))
        self.usage += 1
        self.cost += cost(fam, u)
        self.tokens += sum(counts)
        return fam == "fable"


def transcript_facts(branch, since, until=None):
    """{gemini_calls, fable_calls, cost_usd, tokens} for the lines on BRANCH; empty values when none are found.

    A main session counts line by line (its gitBranch); a subagent file counts whole when its session touched the
    branch, or line by line otherwise; either way a line that names another branch is skipped. Files last written
    before `since`, less a day, are skipped, and so are lines stamped before then or after `until` (the merge)."""
    empty = {"gemini_calls": "", "fable_calls": "", "cost_usd": "", "tokens": ""}
    root = os.path.expanduser(os.environ.get("NOUSFX_TRANSCRIPTS") or "~/.claude/projects")
    if not branch or not os.path.isdir(root):
        warn("no local transcripts (%s): cost and call columns stay empty." % ("no branch" if not branch else root))
        return empty
    start = since - datetime.timedelta(days=1) if since else None
    cutoff = start.timestamp() if start else 0

    def recent(paths):
        return [p for p in paths if os.path.getmtime(p) >= cutoff]
    mains = recent(glob.glob(os.path.join(root, "*", "*.jsonl")))
    subs = recent(glob.glob(os.path.join(root, "*", "*", "subagents", "**", "*.jsonl"), recursive=True))
    needle = json.dumps(branch)
    totals, matched = Totals(start, until), set()
    for path in mains:
        for d in read_lines(path, needle):
            if d.get("gitBranch") == branch:
                matched.add(os.path.splitext(path)[0])
                totals.count(d)
    for path in subs:
        session = path[:path.rindex(os.sep + "subagents" + os.sep)]
        whole = session in matched
        fable = False
        for d in read_lines(path, None if whole else needle):
            own = d.get("gitBranch")
            if own == branch or (whole and not own):
                fable = totals.count(d) or fable
        totals.fable_agents += fable
    if not totals.lines:
        warn("no local transcript for branch %s (a cloud thread?): cost and call columns stay empty." % branch)
        return empty
    calls = {"gemini_calls": str(totals.gemini), "fable_calls": str(totals.fable_agents)}
    if not totals.usage:
        warn("transcript lines for %s carry no usage (format changed?): cost columns stay empty." % branch)
        return dict(empty, **calls)
    return dict(calls, cost_usd="%.2f" % totals.cost if PRICES else "", tokens=str(totals.tokens))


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
        tmp = "%s.%d.tmp" % (path, os.getpid())
        with open(tmp, "w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=COLUMNS, extrasaction="ignore", lineterminator="\n")
            w.writeheader()
            w.writerows(rows)
        os.replace(tmp, path)


def cmd_add(args):
    if args.key and not KEY_RE.match(args.key):
        die("--key must look like NFX-359.", 2)
    repo = sr.repo_paths()
    project_dir = os.path.join(sr.report_root(), sr.project_name(repo))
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
    try:
        row.update(review_facts(project_dir, key))
    except (OSError, ValueError, TypeError, AttributeError) as e:
        warn("could not read the review log (%s): review columns stay empty." % e)
        row.update(review_rounds="", high_fixed="", med_fixed="")
    try:
        since = first or (merged - datetime.timedelta(days=30) if merged else None)
        row.update(transcript_facts(branch, since, merged))
    except (OSError, ValueError, TypeError, AttributeError) as e:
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
    project = args.project or sr.project_name(sr.repo_paths())
    path = os.path.join(sr.report_root(), project, "ledger.csv")
    rows = read_rows(path)
    since = (datetime.date.today() - datetime.timedelta(weeks=args.weeks)).isoformat()
    rows = [r for r in rows if (r.get("date_merged") or "") >= since]
    print("Ledger %s: %d PRs merged since %s" % (path, len(rows), since))
    if not rows:
        return 0
    stats = ("review_rounds", "high_fixed", "med_fixed", "gemini_calls", "fable_calls", "cost_usd", "minutes_to_merge")
    names = " | ".join(s.replace("_", " ") for s in stats)
    for field in ("tier", "size"):
        print("\nMedians by %s:" % field)
        print("| %s | PRs | %s |" % (field, names))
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
    except Exception as e:
        die("unexpected error, no row written: %s: %s" % (type(e).__name__, e))
