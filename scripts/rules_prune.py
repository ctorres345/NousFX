#!/usr/bin/env python3
"""List rule lines that may be outdated, for Cesar to approve or reject one by one (NFX-355).

    python3 -B scripts/rules_prune.py                    # report to ~/Releases/NousFX/rules-prune/<date>.md
    python3 -B scripts/rules_prune.py --out /tmp/r.md    # report somewhere else
    python3 -B scripts/rules_prune.py --skills 8         # read the 8 largest SKILL.md files (default 5)

Run by hand at a model release (docs/RUNBOOK.md, "Prune rules at a model release"). No skill calls it.
It reads harness/AGENTS.md, harness/overlays/*.md, harness/agents/*.md and the largest SKILL.md files, and lists
only deterministic candidates, each with file, line, reason and the bytes a cut would save:
  - hook/test: a hook or test enforces the line's rule (an [[enforced]] entry in harness/rules-protected.toml
    names the line and the hook or test, so a reworded line or a deleted hook stops the script);
  - duplicate: the same line, or a near copy, already stands in harness/AGENTS.md, which every session loads, and
    the copy is in an overlay or a skill. Agent prompts (harness/agents/) run in contexts of their own, so text they
    share with each other or with the rules is not redundant and is never listed.
It writes the report and changes no file in the repo. Cutting a line is never this script's job: each cut needs
Cesar's yes, word for word.

Protected lines are never listed, even when they are duplicates. A line is protected when it sits between
`<!-- protected -->` and `<!-- /protected -->` in its file, or in a range of harness/rules-protected.toml (the
sidecar, for files whose byte cap has no room for markers). An unclosed marker, or a sidecar anchor that matches no
line or several, is an error: the script stops and writes nothing, so a broken range never hides or exposes lines
silently. Exit 0 on a report, 2 on such an error.
"""
import argparse
import datetime
import difflib
import glob
import os
import re
import subprocess
import sys
import tomllib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.join(ROOT, "claude", "skills", "review-loop", "scripts"))
import session_report  # noqa: E402  (report_root: ~/Releases, or NOUSFX_REPORT_ROOT)
SIDECAR = os.path.join("harness", "rules-protected.toml")
SHARED_RULES = "harness/AGENTS.md"
AGENTS_DIR = "harness/agents/"
OPEN_RE = re.compile(r"^\s*<!--\s*protected\s*-->\s*$")
CLOSE_RE = re.compile(r"^\s*<!--\s*/protected\s*-->\s*$")
HEADING_RE = re.compile(r"^(#{1,6})\s")
MIN_DUPLICATE_CHARS = 40
NEAR_DUPLICATE_RATIO = 0.85
WORD_OVERLAP_PREFILTER = 0.6


class PruneError(Exception):
    """A broken protected range: stop and write nothing."""


def rel(path, root):
    return os.path.relpath(path, root).replace(os.sep, "/")


def source_files(root, skills):
    """Rules first (AGENTS.md, overlays, agents), then the `skills` largest SKILL.md files. The order decides which
    copy of a duplicate is the one kept: the earlier file wins."""
    files = [os.path.join(root, "harness", "AGENTS.md")]
    files += sorted(glob.glob(os.path.join(root, "harness", "overlays", "*.md")))
    files += sorted(glob.glob(os.path.join(root, "harness", "agents", "*.md")))
    skill_files = glob.glob(os.path.join(root, "claude", "skills", "*", "SKILL.md"))
    skill_files += glob.glob(os.path.join(root, "plugins", "*", "skills", "*", "SKILL.md"))
    skill_files.sort(key=lambda p: (-os.path.getsize(p), rel(p, root)))
    files += skill_files[:max(0, skills)]
    return [f for f in files if os.path.isfile(f)]


def read_lines(path):
    with open(path, encoding="utf-8") as f:
        return f.read().split("\n")


def marker_protected(lines, name):
    """Line numbers (1-based) inside inline markers, markers included. Unclosed, nested or stray markers raise.
    A marker inside a code fence is an example, not a marker."""
    out, start, fence = set(), None, False
    for n, line in enumerate(lines, 1):
        if line.lstrip().startswith("```"):
            fence = not fence
        elif fence:
            continue
        elif OPEN_RE.match(line):
            if start is not None:
                raise PruneError(f"{name}:{n}: protected marker opened again before the one at line {start} closed")
            start = n
        elif CLOSE_RE.match(line):
            if start is None:
                raise PruneError(f"{name}:{n}: closing protected marker with no opening one")
            out.update(range(start, n + 1))
            start = None
    if start is not None:
        raise PruneError(f"{name}:{start}: protected marker is never closed")
    return out


def find_one(lines, text, name, what):
    hits = [n for n, line in enumerate(lines, 1) if text in line]
    if len(hits) != 1:
        found = "no line" if not hits else f"{len(hits)} lines ({', '.join(map(str, hits))})"
        raise PruneError(f"{name}: sidecar {what} {text!r} matches {found}; it must match exactly one")
    return hits[0]


def section_end(lines, start, name):
    """Last line of the section whose heading is at `start`: up to the next heading of the same or a higher level.
    A `#` line inside a code fence is a shell comment, not a heading."""
    m = HEADING_RE.match(lines[start - 1])
    if not m:
        raise PruneError(f"{name}:{start}: sidecar section {lines[start - 1].strip()!r} is not a heading")
    level, fence = len(m.group(1)), False
    for n in range(start + 1, len(lines) + 1):
        if lines[n - 1].lstrip().startswith("```"):
            fence = not fence
            continue
        h = None if fence else HEADING_RE.match(lines[n - 1])
        if h and len(h.group(1)) <= level:
            return n - 1
    return len(lines)


def item_end(lines, start):
    """Last line of the paragraph or list item that starts at `start`: a rule wrapped over two lines stays protected
    whole. It ends before a blank line, a heading or the next list item."""
    for n in range(start + 1, len(lines) + 1):
        text = lines[n - 1]
        if not text.strip() or HEADING_RE.match(text) or re.match(r"^\s*(?:[-*+]|\d+\.)\s", text):
            return n - 1
    return len(lines)


def load_sidecar(root, path=None):
    path = path or os.path.join(root, SIDECAR)
    if not os.path.isfile(path):
        return {"protect": [], "enforced": []}
    with open(path, "rb") as f:
        try:
            data = tomllib.load(f)
        except tomllib.TOMLDecodeError as e:
            raise PruneError(f"{rel(path, root)}: {e}") from e
    return {"protect": data.get("protect", []), "enforced": data.get("enforced", [])}


def sidecar_protected(root, sidecar):
    """{relative path: set of protected line numbers} from the [[protect]] ranges. Every listed file must exist and
    every anchor must match one line, also for a file this run does not read, so the list never goes stale quietly."""
    out = {}
    for entry in sidecar["protect"]:
        name = entry.get("file", "")
        path = os.path.join(root, name)
        if not os.path.isfile(path):
            raise PruneError(f"sidecar names {name!r}, which does not exist")
        lines = read_lines(path)
        if "section" in entry:
            start = find_one(lines, entry["section"], name, "section")
            end = section_end(lines, start, name)
            want, got = HEADING_RE.match(entry["section"]), HEADING_RE.match(lines[start - 1])
            if not want or len(want.group(1)) != len(got.group(1)):
                raise PruneError(f"{name}:{start}: sidecar section {entry['section']!r} matches a heading of "
                                 "another level")
        elif "start" in entry:
            start = find_one(lines, entry["start"], name, "start")
            end = find_one(lines, entry["end"], name, "end") if "end" in entry else item_end(lines, start)
            if end < start:
                raise PruneError(f"{name}: sidecar end (line {end}) comes before its start (line {start})")
        else:
            raise PruneError(f"{name}: a [[protect]] entry needs `section` or `start`")
        out.setdefault(name, set()).update(range(start, end + 1))
    return out


def body_lines(lines):
    """(line number, text) of lines worth judging: no front matter, code fences, blank lines or markers."""
    out, fence, n = [], False, 0
    if lines and lines[0].strip() == "---":
        for i in range(1, len(lines)):
            if lines[i].strip() == "---":
                n = i + 1
                break
    for i in range(n, len(lines)):
        text = lines[i]
        if text.lstrip().startswith("```"):
            fence = not fence
            continue
        if fence or not text.strip() or OPEN_RE.match(text) or CLOSE_RE.match(text):
            continue
        out.append((i + 1, text))
    return out


def normalize(text):
    text = re.sub(r"^\s*(?:[-*+]|\d+\.)\s+", "", text.lower())
    text = re.sub(r"[`*_>#|\[\]()\"']", "", text)
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s/.<>-]", " ", text)).strip(" .")


def line_bytes(text):
    """Bytes a cut saves: the line and its newline."""
    return len(text.encode("utf-8")) + 1


def collect(root, skills, sidecar_path=None):
    """Scan the sources and return (candidates, stats). A candidate is a dict with file, line, text, bytes, reasons.
    Protected lines are never listed, so an [[enforced]] line that is protected (or in a file this run does not
    read) stays out; a protected AGENTS.md line still counts as the kept copy of a duplicate elsewhere. A duplicate is a copy of a SHARED_RULES line outside the agent prompts; lines shorter than MIN_DUPLICATE_CHARS are too
    generic to call duplicates. A near copy has a difflib ratio of NEAR_DUPLICATE_RATIO or more, and only pairs whose
    word sets overlap by WORD_OVERLAP_PREFILTER reach difflib."""
    sidecar = load_sidecar(root, sidecar_path)
    side = sidecar_protected(root, sidecar)
    files = source_files(root, skills)
    entries, stats = [], []
    for path in files:
        name = rel(path, root)
        lines = read_lines(path)
        protected = marker_protected(lines, name) | side.get(name, set())
        stats.append((name, len(lines), len(protected)))
        for n, text in body_lines(lines):
            entries.append({"file": name, "line": n, "text": text, "norm": normalize(text), "reasons": [],
                            "protected": n in protected})

    by_line = {(e["file"], e["line"]): e for e in entries}
    for rule in sidecar["enforced"]:
        name, by, start = rule.get("file", ""), rule.get("by", ""), rule.get("start", "")
        if not (name and by and start):
            raise PruneError("an [[enforced]] entry needs `file`, `start` and `by`")
        for path in (name, by):
            if not os.path.isfile(os.path.join(root, path)):
                raise PruneError(f"[[enforced]] names {path!r}, which does not exist: the claim is stale")
        n = find_one(read_lines(os.path.join(root, name)), start, name, "enforced start")
        why, how = rule.get("why", ""), "partly enforced" if rule.get("partial") else "enforced"
        if (name, n) in by_line:
            by_line[(name, n)]["reasons"].append(f"{how} by `{by}`" + (f": {why}" if why else ""))

    judged = [e for e in entries if len(e["norm"]) >= MIN_DUPLICATE_CHARS and not HEADING_RE.match(e["text"])]
    for e in judged:
        e["words"] = set(e["norm"].split())
    shared = [e for e in judged if e["file"] == SHARED_RULES]
    exact = {e["norm"]: e for e in reversed(shared)}
    for b in judged:
        if b["protected"] or b["file"] == SHARED_RULES or b["file"].startswith(AGENTS_DIR):
            continue
        if b["norm"] in exact:
            k = exact[b["norm"]]
            b["reasons"].append(f"duplicate of {k['file']}:{k['line']}")
            continue
        for a in shared:
            if len(a["words"] & b["words"]) / len(a["words"] | b["words"]) < WORD_OVERLAP_PREFILTER:
                continue
            ratio = difflib.SequenceMatcher(None, a["norm"], b["norm"]).ratio()
            if ratio >= NEAR_DUPLICATE_RATIO:
                b["reasons"].append(f"near-duplicate ({round(ratio * 100)}%) of {a['file']}:{a['line']}")
                break

    candidates = [{"file": e["file"], "line": e["line"], "text": e["text"], "bytes": line_bytes(e["text"]),
                   "reasons": e["reasons"]} for e in entries if e["reasons"] and not e["protected"]]
    return candidates, stats


def head_commit(root):
    try:
        r = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=root, capture_output=True, text=True)
        return r.stdout.strip() if r.returncode == 0 else "unknown"
    except OSError:
        return "unknown"


def cell(text, limit=110):
    text = text.strip().replace("|", "\\|")
    return text if len(text) <= limit else text[:limit - 1] + "…"


def render(candidates, stats, root, today):
    total = sum(c["bytes"] for c in candidates)
    out = [f"# Rules prune report, {today}", "",
           f"Commit `{head_commit(root)}`. {len(candidates)} candidate lines, {total} bytes if every one were cut.",
           "", "Nothing was cut. Each cut needs Cesar's yes, line by line (docs/RUNBOOK.md, \"Prune rules at a "
           "model release\"). Protected lines are never listed.", "",
           "## Files read", "", "| File | Lines | Protected lines |", "|---|---|---|"]
    out += [f"| `{name}` | {lines} | {prot} |" for name, lines, prot in stats]
    bare = [name for name, _, prot in stats if prot == 0 and name.endswith("SKILL.md")]
    if bare:
        out += ["", "Skills read with no protected range (check them for gate, secret or approval lines before "
                "trusting their candidates): " + ", ".join(f"`{n}`" for n in bare) + "."]
    out += ["", "## Deterministic candidates", ""]
    if candidates:
        out += ["| # | File:line | Reason | Bytes saved | Line |", "|---|---|---|---|---|"]
        for i, c in enumerate(candidates, 1):
            out.append(f"| {i} | `{c['file']}:{c['line']}` | {cell('; '.join(c['reasons']), 200)} | {c['bytes']} | "
                       f"{cell(c['text'])} |")
    else:
        out.append("None.")
    out += ["", "## Judgment candidates", "",
            "Added by the session after the script (RUNBOOK step 3): \"the model now does this by default\" or "
            "\"never triggered in recent transcripts\", each with a doc link or a transcript count. Same table: "
            "file:line, reason with its evidence, bytes saved, line.", "",
            "## Decisions", "", "Cesar's yes or no per line, in his words. Only a line marked yes is cut, in a "
            "ticket of its own.", ""]
    return "\n".join(out)


def default_out(today):
    """A dated path under the report root that does not exist yet: never overwrite a report a session may already
    have added judgment candidates or decisions to."""
    base = os.path.join(session_report.report_root(), "NousFX", "rules-prune")
    path, n = os.path.join(base, f"{today}.md"), 2
    while os.path.exists(path):
        path, n = os.path.join(base, f"{today}-{n}.md"), n + 1
    return path


def main(argv=None):
    parser = argparse.ArgumentParser(description="List rule lines that may be outdated. Changes no file.")
    parser.add_argument("--root", default=ROOT, help="repo to read (default: this clone)")
    parser.add_argument("--out", help="report path (default: ~/Releases/NousFX/rules-prune/<date>.md; "
                        "NOUSFX_REPORT_ROOT replaces ~/Releases)")
    parser.add_argument("--skills", type=int, default=5, help="how many of the largest SKILL.md files to read")
    parser.add_argument("--sidecar", help=f"protected-ranges file (default: <root>/{SIDECAR})")
    args = parser.parse_args(argv)
    root = os.path.abspath(args.root)
    today = datetime.date.today().isoformat()
    try:
        candidates, stats = collect(root, args.skills, args.sidecar)
    except PruneError as e:
        print(f"rules_prune: {e}", file=sys.stderr)
        return 2
    out = os.path.realpath(args.out) if args.out else default_out(today)
    if os.path.commonpath([out, os.path.realpath(root)]) == os.path.realpath(root):
        print(f"rules_prune: the report must go outside the repo, not {out}", file=sys.stderr)
        return 2
    os.makedirs(os.path.dirname(out), exist_ok=True)
    with open(out, "w", encoding="utf-8") as f:
        f.write(render(candidates, stats, root, today))
    print(f"{len(candidates)} candidates, {sum(c['bytes'] for c in candidates)} bytes. Report: {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
