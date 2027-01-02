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

`remove` checks one worktree with the same rules, except that it needs no idle days (after-merge calls it for a
merged ticket). It never removes the folder the command runs in.

A worktree is removed only when all of these hold:
- it is a linked worktree, not the main checkout, and not in the desktop app's pool (`<repo>/.claude/worktrees/`,
  which the app recycles and clears itself);
- it is not locked (`git worktree lock`) and the current folder is not inside it;
- `git status --porcelain` is empty, so no change and no untracked file that is not ignored;
- no ignored file looks like a secret (.env*, *.jks, *.keystore, keystore.properties, *.p12, *.pem, *.key);
- its commits are safe: HEAD is reachable from origin's default branch, or `gh` shows a merged PR whose head is
  this branch at this very commit (a squash merge), or every commit of HEAD is on some remote branch;
- it is merged and has had no git activity (HEAD, index, reflog) for a day, or it is unmerged and has had none for
  --idle-days days. The day matters: a worktree made a minute ago, with no commit yet, is reachable from main too.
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

SECRET_GLOBS = (".env", ".env.*", "*.jks", "*.keystore", "keystore.properties", "*.p12", "*.pem", "*.key")
APP_POOL = os.path.join(".claude", "worktrees")
GIT_TIMEOUT = 60
GH_TIMEOUT = 30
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


def folder_size(path):
    """Bytes on disk under path, not following links; unreadable entries count as 0."""
    total, stack = 0, [path]
    while stack:
        try:
            with os.scandir(stack.pop()) as it:
                for e in it:
                    try:
                        st = e.stat(follow_symlinks=False)
                    except OSError:
                        continue
                    if stat.S_ISDIR(st.st_mode):
                        stack.append(e.path)
                    else:
                        blocks = getattr(st, "st_blocks", None)
                        total += blocks * 512 if blocks is not None else st.st_size
        except OSError:
            continue
    return total


def human(n):
    for unit in ("B", "K", "M", "G"):
        if n < 1024 or unit == "G":
            return ("%.1f%s" % (n, unit)) if unit in ("M", "G") else ("%d%s" % (n, unit))
        n /= 1024.0
    return str(n)


def last_activity(wt):
    """Newest mtime of the worktree's HEAD, index and HEAD reflog (its own git dir), or of the folder itself."""
    rc, out = git(wt, "rev-parse", "--absolute-git-dir")
    gitdir = out.strip() if not rc else ""
    times = []
    for p in ([os.path.join(gitdir, n) for n in ("HEAD", "index", os.path.join("logs", "HEAD"))] if gitdir else []) + [wt]:
        try:
            times.append(os.stat(p).st_mtime)
        except OSError:
            pass
    return max(times) if times else 0.0


def secret_files(wt):
    rc, out = git(wt, "ls-files", "--others", "--ignored", "--exclude-standard", "--directory")
    found = []
    for line in out.splitlines() if not rc else []:
        if line.endswith("/"):
            continue
        base = line.rsplit("/", 1)[-1]
        if any(fnmatch.fnmatch(base, g) for g in SECRET_GLOBS):
            found.append(line)
    return found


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


def judge(repo, entry, base, gh, idle_days, now, cwd):
    """('remove' or 'keep', reason) for one linked worktree."""
    wt, head, branch = entry["path"], entry["head"], entry["branch"]
    if inside(wt, os.path.join(repo, APP_POOL)):
        return "keep", "desktop app pool (the app clears it)"
    if entry["prunable"] or not os.path.isdir(wt):
        return "keep", "folder is gone (prune clears the entry)"
    if entry["locked"]:
        return "keep", "locked"
    if inside(cwd, wt):
        return "keep", "current folder is inside it"
    idle = (now - last_activity(wt)) / 86400.0  # before any git call here could touch the index
    rc, out = git(wt, "status", "--porcelain", "--untracked-files=normal")
    if rc:
        return "keep", "git status failed"
    if out.strip():
        return "keep", "uncommitted or untracked changes (%d)" % len(out.splitlines())
    secrets = secret_files(wt)
    if secrets:
        return "keep", "ignored secret-like file: " + ", ".join(secrets[:3])
    merged = ""
    if base and head and not git(repo, "merge-base", "--is-ancestor", head, base)[0]:
        merged = "merged into " + base
    if not merged:
        heads = gh.merged_heads(repo, branch)
        if heads and head in heads:
            merged = "merged PR at this commit"
    if merged:
        grace = min(MERGED_GRACE_DAYS, idle_days)
        if idle >= grace:
            return "remove", merged
        return "keep", "%s, but active in the last day (a new worktree looks merged too)" % merged
    rc, out = git(repo, "rev-list", "--count", head, "--not", "--remotes")
    if rc or out.strip() != "0":
        return "keep", "commits not on any remote (%s)" % (out.strip() or "?")
    if idle >= idle_days:
        return "remove", "pushed, idle %d days" % idle
    return "keep", "not merged, idle %d of %d days" % (idle, idle_days)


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
            verdict, reason = judge(repo, entry, base, gh, args.idle_days, now, cwd)
            size = folder_size(entry["path"]) if os.path.isdir(entry["path"]) else None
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
    verdict, reason = judge(repo, entry, default_ref(repo), Gh(not args.no_gh), 0, time.time(), os.getcwd())
    size = folder_size(wt)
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
    for q in (s, r):
        q.add_argument("--no-fetch", action="store_true", help="do not fetch origin first")
        q.add_argument("--no-gh", action="store_true", help="do not ask gh about merged PRs")
    args = p.parse_args(argv)
    if args.cmd == "sweep" and args.idle_days < 0:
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
