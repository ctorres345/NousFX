#!/usr/bin/env python3
"""Where a repo's handoff note lives, for Claude and agy alike (NFX-319).

    python3 -I -B handoff_path.py [PATH] [--legacy] [--prepare]

Prints <home>/.local/state/nousfx/handoffs/<key>.md for the repo that holds PATH (default: the current folder).
<key> is the real path of the repo's main checkout with every character that is not a letter or digit turned
into '-', which is Claude Code's own project folder name, so a real checkout, a symlink to it, a subfolder and
any worktree give one key. A key over 200 bytes is cut and gets a hash suffix. --legacy prints the old place,
~/.claude/projects/<key>/handoff.md. --prepare makes the folder 0700 and an existing note 0600 (it never creates the note, so
it cannot hide an older one) and refuses a symlinked folder or file; run it again after saving. Exit 0 on success, 3 when it refuses or cannot run. Python 3.8+, POSIX modes.
"""
import argparse
import hashlib
import os
import re
import stat
import subprocess
import sys

sys.dont_write_bytecode = True
MAX_NAME = 200  # bytes of file name before it is cut; 255 is the usual limit and ".md" and the hash need room
STATE = (".local", "state", "nousfx", "handoffs")


class Refused(Exception):
    pass


def _git(cwd, *args):
    try:
        env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}  # a hook's GIT_DIR would point at another repo
        r = subprocess.run(["git", "-C", cwd, *args], capture_output=True, text=True, timeout=20, env=env)
    except (OSError, subprocess.SubprocessError):
        return 1, ""
    return r.returncode, r.stdout.strip()


def slug(path):
    """Claude Code's project folder name: every character that is not a letter or digit becomes '-'."""
    return re.sub(r"[^A-Za-z0-9]", "-", os.path.realpath(path))


def main_checkout(path):
    """The main checkout of the repo holding path: a worktree, a subfolder or a symlink resolves to it."""
    path = os.path.realpath(path)
    code, common = _git(path, "rev-parse", "--path-format=absolute", "--git-common-dir")
    if code != 0 or not common:
        return path
    common = os.path.realpath(common)
    if os.path.basename(common) == ".git":
        return os.path.dirname(common)
    code, sub = _git(common, "config", "core.worktree")  # set only in a submodule
    if code == 0 and sub:
        return os.path.realpath(os.path.join(common, sub))
    code, top = _git(path, "rev-parse", "--show-toplevel")  # a bare repo has no main checkout
    return os.path.realpath(top) if code == 0 and top else path


def key(path):
    return slug(main_checkout(path))


def file_name(k):
    if len(k.encode("utf-8")) <= MAX_NAME:
        return k + ".md"
    return f"{k[:150]}-{hashlib.sha256(k.encode('utf-8')).hexdigest()[:16]}.md"


_CUT = re.compile(r"^.{150}-[0-9a-f]{16}$", re.S)


def is_cut(stem):
    """True for a note name (without .md) that file_name cut and hashed: it cannot be turned back into a path."""
    return bool(_CUT.match(stem))


def state_dir(home=None):
    return os.path.join(home or os.path.expanduser("~"), *STATE)


def note_path(path, home=None):
    return os.path.join(state_dir(home), file_name(key(path)))


def legacy_path(path, home=None):
    return os.path.join(home or os.path.expanduser("~"), ".claude", "projects", key(path), "handoff.md")


def mode_problems(note):
    """Messages for a note file or its folder that group or others can reach. [] when private or missing."""
    out = []
    if not hasattr(os, "geteuid"):
        return out  # no POSIX mode bits to read
    for p, what in ((os.path.dirname(note), "folder"), (note, "file")):
        try:
            mode = stat.S_IMODE(os.lstat(p).st_mode)
        except OSError:
            continue
        if mode & 0o077:
            out.append(f"{what} {p} is {oct(mode)}; it should be {'0o700' if what == 'folder' else '0o600'}")
    return out


def prepare(path, home=None):
    """Make the folder 0700 and an existing note 0600, refusing links. Never creates the note: an empty
    one would hide an older note from the migration. Returns the note path."""
    note = note_path(path, home)
    folder = os.path.dirname(note)
    if not hasattr(os, "O_NOFOLLOW") or not hasattr(os, "geteuid"):
        raise Refused("--prepare needs POSIX file modes; on Windows save the note by hand and keep the folder private")
    try:
        os.makedirs(os.path.dirname(folder), exist_ok=True)
        if os.path.islink(folder):
            raise Refused(f"{folder} is a link; not used")
        os.makedirs(folder, exist_ok=True)
        dfd = os.open(folder, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            if os.fstat(dfd).st_uid != os.geteuid():
                raise Refused(f"{folder} is not owned by you")
            os.fchmod(dfd, 0o700)
        finally:
            os.close(dfd)
        if os.path.lexists(note):
            fd = os.open(note, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            try:
                st = os.fstat(fd)
                if not stat.S_ISREG(st.st_mode):
                    raise Refused(f"{note} is not a regular file")
                if st.st_uid != os.geteuid():
                    raise Refused(f"{note} is not owned by you")
                os.fchmod(fd, 0o600)
            finally:
                os.close(fd)
    except OSError as e:
        raise Refused(f"{e.filename or folder}: {e.strerror} (a link, a file in the way, or no write access)")
    return note


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("path", nargs="?", default=".", help="a folder in the repo (default: the current one)")
    ap.add_argument("--legacy", action="store_true", help="print the old place, beside Claude's memory folder")
    ap.add_argument("--prepare", action="store_true", help="make the folder 0700 and an existing note 0600 first")
    ap.add_argument("--home", default=None, help=argparse.SUPPRESS)
    args = ap.parse_args(argv)
    try:
        if args.legacy:
            print(legacy_path(args.path, args.home))
        else:
            print(prepare(args.path, args.home) if args.prepare else note_path(args.path, args.home))
    except Refused as e:
        print(f"handoff_path: {e}", file=sys.stderr)
        return 3
    return 0


if __name__ == "__main__":
    sys.exit(main())
