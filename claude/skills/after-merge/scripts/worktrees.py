#!/usr/bin/env python3
"""worktrees: remove ticket worktrees that hold nothing that lives only there, so the disk does not fill up (NFX-365).

Usage:
  worktrees.py sweep [--root DIR]... [--repo DIR]... [--apply] [--idle-days 7] [--no-fetch] [--no-gh]
  worktrees.py remove --worktree PATH [--no-fetch] [--no-gh]

`sweep` looks at every linked worktree (`git worktree add`) of each repo: the repos given with --repo, and every main
checkout (a folder with a `.git` folder) directly inside each --root. With neither, the repo holding the current
folder. It prints one line per worktree: `remove` or `keep`, its size, path, branch and why. It removes nothing
unless --apply is given; with --apply it removes the `remove` ones and runs `git worktree prune` in each repo, which
clears entries whose folder is already gone.

`remove` checks one worktree with the same rules. --merged-head (after-merge passes the merged PR's head commit)
makes a worktree at exactly that commit count as merged, so a squash merge is seen without gh. It never removes the folder the command runs in.

A worktree is removed only when all of these hold:
- it is a linked worktree, not the main checkout, and not in the desktop app's pool (`<repo>/.claude/worktrees/`,
  which the app recycles and clears itself);
- it is not locked (`git worktree lock`) and the current folder is not inside it;
- `git status --porcelain` is empty, so no change and no untracked file that is not ignored;
- every folder in it can be read, and no file git does not track looks like a secret (.env*, *.jks, *.keystore,
  keystore.properties, *.p12, *.pem, *.key, any case), also inside ignored folders such as build/;
- its commits are safe: HEAD is reachable from origin's default branch, or `gh` shows a merged PR whose head is
  this branch at this very commit (a squash merge), or every commit of HEAD is on some remote branch;
- it is at the merged head --merged-head names, or merged (reachable, or a merged PR at this commit) and nothing in
  it changed for a day, or unmerged and nothing changed for --idle-days days.
  "Changed" is the newest mtime of any file or folder in it (build output included) and of its HEAD, index and
  reflog. The day matters: a worktree made a minute ago, with no commit yet, is reachable from main too. Lock a
  worktree (`git worktree lock`) that a long run uses without writing to it.
Removing a worktree deletes its folder, build output included, and keeps the local branch.

Without `gh` (or with --no-gh) only reachability counts as merged, so squash-merged branches wait for the idle rule
and, once their remote branch is deleted, are kept as unpushed. Each repo is fetched first (--no-fetch skips it); a
failed fetch is a warning. Pure Python and git, so it runs on macOS and Windows.

Exit: 0 done, 1 a removal failed, 2 refused input, 3 (`remove`) the worktree was kept; the line says why.
"""
import argparse
import fnmatch
import os
import shutil
import stat
import subprocess
import sys
import time

SECRET_GLOBS = (".env*", "*.jks", "*.keystore", "keystore.properties", "*.p12", "*.pem", "*.key")  # lowercased names
APP_POOL = os.path.join(".claude", "worktrees")
GIT_TIMEOUT = 60
GH_TIMEOUT = 30
NAME_SURROGATE = 0x20000000  # Windows reparse tags for links; cloud placeholders (OneDrive) are real files
MERGED_GRACE_DAYS = 1.0  # a worktree made a minute ago, with no commit yet, is also "reachable from main"


def git(cwd, *args, timeout=GIT_TIMEOUT):
    """(returncode, stdout) of a git command; a missing git or a timeout counts as a failure."""
    try:
        r = subprocess.run(["git", "--no-optional-locks", "-c", "core.quotepath=off", *args], cwd=cwd, capture_output=True, text=True,
                           timeout=timeout, stdin=subprocess.DEVNULL)
        return r.returncode, r.stdout
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""


def real(path):
    return os.path.normcase(os.path.realpath(path))


def inside(child, parent):
    child, parent = real(child), real(parent)
    return child == parent or child.startswith(parent.rstrip(os.sep) + os.sep)


def list_worktrees(repo):
    """Entries of `git worktree list --porcelain`: dicts with path, head, branch, locked, prunable. First is main."""
    rc, out = git(repo, "worktree", "list", "--porcelain")
    if rc:
        return []
    entries, cur = [], None
    for line in out.splitlines():
        if line.startswith("worktree "):
            cur = {"path": line[9:], "head": "", "branch": "", "locked": False, "prunable": False}
            entries.append(cur)
        elif cur is None:
            continue
        elif line.startswith("HEAD "):
            cur["head"] = line[5:]
        elif line.startswith("branch "):
            cur["branch"] = line[7:].removeprefix("refs/heads/")
        elif line == "locked" or line.startswith("locked "):
            cur["locked"] = True
        elif line == "prunable" or line.startswith("prunable "):
            cur["prunable"] = True
    return entries


def default_ref(repo):
    rc, out = git(repo, "symbolic-ref", "-q", "refs/remotes/origin/HEAD")
    if not rc and out.strip():
        return out.strip().removeprefix("refs/remotes/")
    for name in ("origin/main", "origin/master"):
        if not git(repo, "rev-parse", "-q", "--verify", name + "^{commit}")[0]:
            return name
    return ""


class Scan:
    """One walk of a worktree, skipping links, Windows junctions and `.git`: bytes on disk, newest mtime of any entry,
    secret-like file names (relative paths) and whether any folder could not be read."""

    def __init__(self, path):
        self.size, self.newest, self.secrets, self.errors = 0, 0.0, [], 0
        stack = [path]
        while stack:
            top = stack.pop()
            try:
                with os.scandir(top) as it:
                    for e in it:
                        if e.name == ".git" and top == path:
                            continue
                        try:
                            st = e.stat(follow_symlinks=False)
                            link = e.is_symlink() or getattr(e, "is_junction", lambda: False)()
                        except OSError:
                            self.errors += 1
                            continue
                        if link or getattr(st, "st_reparse_tag", 0) & NAME_SURROGATE:
                            continue  # a link or Windows junction points outside: removing the worktree keeps its target
                        self.newest = max(self.newest, st.st_mtime)
                        if stat.S_ISDIR(st.st_mode):
                            stack.append(e.path)
                            continue
                        blocks = getattr(st, "st_blocks", None)
                        self.size += blocks * 512 if blocks is not None else st.st_size
                        if is_secret_name(e.name):
                            self.secrets.append(os.path.relpath(e.path, path).replace(os.sep, "/"))
            except OSError:
                self.errors += 1


def is_secret_name(name):
    low = name.lower()
    return any(fnmatch.fnmatchcase(low, g) for g in SECRET_GLOBS)


def human(n):
    for unit in ("B", "K", "M", "G"):
        if n < 1024 or unit == "G":
            return ("%.1f%s" % (n, unit)) if unit in ("M", "G") else ("%d%s" % (n, unit))
        n /= 1024.0
    return str(n)


def git_activity(wt):
    """Newest mtime of the worktree's own HEAD, index and HEAD reflog; 0 when none can be read."""
    rc, out = git(wt, "rev-parse", "--absolute-git-dir")
    if rc:
        return 0.0
    times = []
    for name in ("HEAD", "index", os.path.join("logs", "HEAD")):
        try:
            times.append(os.stat(os.path.join(out.strip(), name)).st_mtime)
        except OSError:
            pass
    return max(times) if times else 0.0


def untracked_secrets(wt, names):
    """The secret-like names git does not track (a tracked one is on the remote already). None if git fails."""
    if not names:
        return []
    rc, out = git(wt, "ls-files", "-z")
    if rc:
        return None
    tracked = set(out.split("\0"))
    return [n for n in names if n not in tracked]


class Gh:
    """Merged-PR heads per branch, asked once per repo and branch. None when gh is missing or fails."""

    def __init__(self, enabled):
        self.exe = (os.environ.get("NOUSFX_GH") or shutil.which("gh")) if enabled else None
        self.cache = {}

    def merged_heads(self, repo, branch):
        if not self.exe or not branch:
            return None
        key = (real(repo), branch)
        if key not in self.cache:
            try:
                r = subprocess.run([self.exe, "pr", "list", "--head", branch, "--state", "merged", "--limit", "20",
                                    "--json", "headRefOid", "-q", ".[].headRefOid"], cwd=repo, capture_output=True,
                                   text=True, timeout=GH_TIMEOUT, stdin=subprocess.DEVNULL)
                self.cache[key] = set(r.stdout.split()) if r.returncode == 0 else None
            except (OSError, subprocess.TimeoutExpired):
                self.cache[key] = None
        return self.cache[key]


def judge(repo, entry, base, gh, idle_days, now, cwd, merged_head=""):
    """(verdict, reason, size) for one linked worktree; verdict is 'remove' or 'keep', size None when not walked.
    `merged_head` is a commit the caller knows was merged (after-merge passes the PR's head)."""
    wt, head, branch = entry["path"], entry["head"], entry["branch"]
    if inside(wt, os.path.join(repo, APP_POOL)):
        return "keep", "desktop app pool (the app clears it)", None
    if entry["prunable"] or not os.path.isdir(wt):
        return "keep", "folder is gone (prune clears the entry)", None
    if entry["locked"]:
        return "keep", "locked", None
    if inside(cwd, wt):
        return "keep", "current folder is inside it", None
    scan = Scan(wt)
    idle = (now - max(git_activity(wt), scan.newest)) / 86400.0
    if scan.errors:
        return "keep", "could not read %d entries, so it may hold work" % scan.errors, scan.size
    rc, out = git(wt, "status", "--porcelain", "--untracked-files=normal")
    if rc:
        return "keep", "git status failed", scan.size
    if out.strip():
        return "keep", "uncommitted or untracked changes (%d)" % len(out.splitlines()), scan.size
    secrets = untracked_secrets(wt, scan.secrets)
    if secrets is None:
        return "keep", "secret check failed (git ls-files)", scan.size
    if secrets:
        return "keep", "ignored secret-like file: " + ", ".join(secrets[:3]), scan.size
    merged, grace = "", 0.0
    if merged_head and head == merged_head:
        merged = "the merged PR's head"
    elif base and head and not git(repo, "merge-base", "--is-ancestor", head, base)[0]:
        merged, grace = "merged into " + base, min(MERGED_GRACE_DAYS, idle_days)
    else:
        heads = gh.merged_heads(repo, branch)
        if heads and head in heads:
            merged, grace = "merged PR at this commit", min(MERGED_GRACE_DAYS, idle_days)
    if merged:
        if idle >= grace:
            return "remove", merged, scan.size
        return "keep", "%s, but active in the last day (a new worktree looks merged too)" % merged, scan.size
    rc, out = git(repo, "rev-list", "--count", head, "--not", "--remotes")
    if rc or out.strip() != "0":
        return "keep", "commits not on any remote (%s)" % (out.strip() or "?"), scan.size
    if idle >= idle_days:
        return "remove", "pushed, idle %d days" % idle, scan.size
    return "keep", "not merged, idle %d of %g days" % (idle, idle_days), scan.size


def find_repos(roots, repos):
    found = []
    for r in repos:
        rc, out = git(r, "rev-parse", "--path-format=absolute", "--git-common-dir")
        if rc:
            print("worktrees: warning: not a git repo: %s" % r, file=sys.stderr)
            continue
        found.append(os.path.dirname(out.strip()))
    for root in roots:
        try:
            names = sorted(os.listdir(root))
        except OSError as e:
            print("worktrees: warning: cannot list %s (%s)" % (root, e), file=sys.stderr)
            continue
        for name in names:
            path = os.path.join(root, name)
            if os.path.isdir(os.path.join(path, ".git")):
                found.append(path)
    seen, out = set(), []
    for r in found:
        if real(r) not in seen:
            seen.add(real(r))
            out.append(os.path.realpath(r))
    return out


def fetch(repo):
    if git(repo, "fetch", "-q", "--prune", "origin", timeout=120)[0]:
        print("worktrees: warning: fetch failed in %s; using the refs it has" % repo, file=sys.stderr)


def show(verdict, size, path, branch, reason):
    print("%-6s %7s  %s  %s  %s" % (verdict, human(size) if size is not None else "-", path, branch or "(detached)",
                                    reason))


def remove_one(repo, path):
    rc, _ = git(repo, "worktree", "remove", path, timeout=600)
    if rc:
        print("worktrees: error: git worktree remove failed for %s" % path, file=sys.stderr)
    return rc == 0


def cmd_sweep(args):
    repos = find_repos(args.root, args.repo or ([] if args.root else ["."]))
    if not repos:
        print("worktrees: no repos found", file=sys.stderr)
        return 2
    gh, now, cwd = Gh(not args.no_gh), time.time(), os.getcwd()
    failed, n_remove, n_keep, freed = False, 0, 0, 0
    for repo in repos:
        entries = list_worktrees(repo)[1:]
        if not entries:
            continue
        if not args.no_fetch:
            fetch(repo)
        base = default_ref(repo)
        for entry in entries:
            verdict, reason, size = judge(repo, entry, base, gh, args.idle_days, now, cwd)
            if verdict == "remove":
                n_remove += 1
                if args.apply:
                    if remove_one(repo, entry["path"]):
                        verdict, freed = "removed", freed + (size or 0)
                    else:
                        verdict, failed = "failed", True
                else:
                    freed += size or 0
            else:
                n_keep += 1
            show(verdict, size, entry["path"], entry["branch"], reason)
        if args.apply:
            git(repo, "worktree", "prune")
    print("worktrees: %d %s (%s), %d kept%s" % (
        n_remove, "removed" if args.apply else "to remove", human(freed), n_keep,
        "" if args.apply else "; run again with --apply to remove them"))
    return 1 if failed else 0


def cmd_remove(args):
    wt = os.path.realpath(args.worktree)
    rc, out = git(wt, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if rc or not os.path.isdir(wt):
        print("worktrees: not a git worktree: %s" % args.worktree, file=sys.stderr)
        return 2
    repo = os.path.dirname(out.strip())
    entries = list_worktrees(repo)
    entry = next((e for e in entries[1:] if real(e["path"]) == real(wt)), None)
    if entry is None:
        print("worktrees: keep %s: it is the main checkout or not a linked worktree of %s" % (wt, repo))
        return 3
    if not args.no_fetch:
        fetch(repo)
    verdict, reason, size = judge(repo, entry, default_ref(repo), Gh(not args.no_gh), args.idle_days,
                                  time.time(), os.getcwd(), merged_head=args.merged_head)
    if verdict != "remove":
        show("keep", size, wt, entry["branch"], reason)
        return 3
    if not remove_one(repo, wt):
        return 1
    git(repo, "worktree", "prune")
    show("removed", size, wt, entry["branch"], reason)
    return 0


def main(argv=None):
    p = argparse.ArgumentParser(prog="worktrees.py", description="Remove stale git worktrees safely (NFX-365).")
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sweep", help="list (and with --apply remove) stale linked worktrees")
    s.add_argument("--root", action="append", default=[], help="folder whose child repos are swept (repeatable)")
    s.add_argument("--repo", action="append", default=[], help="a repo to sweep (repeatable)")
    s.add_argument("--apply", action="store_true", help="remove the worktrees marked remove")
    s.add_argument("--idle-days", type=float, default=7.0, help="days without git activity before an unmerged, "
                                                                  "fully pushed worktree is removed (default 7)")
    r = sub.add_parser("remove", help="remove one worktree if it is safe")
    r.add_argument("--worktree", required=True)
    r.add_argument("--merged-head", default="", help="the merged PR's head commit (gh pr view --json headRefOid): "
                                                     "a worktree at exactly this commit counts as merged")
    r.add_argument("--idle-days", type=float, default=7.0, help="as for sweep, for an unmerged worktree")
    for q in (s, r):
        q.add_argument("--no-fetch", action="store_true", help="do not fetch origin first")
        q.add_argument("--no-gh", action="store_true", help="do not ask gh about merged PRs")
    args = p.parse_args(argv)
    if args.idle_days < 0:
        p.error("--idle-days must be 0 or more")
    try:
        return cmd_sweep(args) if args.cmd == "sweep" else cmd_remove(args)
    except KeyboardInterrupt:
        return 1
    except Exception as e:  # one line, never a traceback
        print("worktrees: error: %s" % e, file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
