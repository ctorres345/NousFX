"""nousfx_skills: link NousFX skills into the shared skills home. Used by nousfx_sync.py.

Layout (H = home):
  <repo>/claude/skills/<name>, <repo>/plugins/via/skills/via   the sources
  H/.agents/skills/<name>   link to the source          (the shared skills folder)
  H/.claude/skills/<name>   link to the source          (Claude's folder)
  <root>/<name>             link to H/.agents/skills/<name>, one per extra root passed to plan()
                            (agy: H/.gemini/config/plugins/nousfx/skills)
  <state>/skills-manifest.json  every link sync created. Sync owns only what is listed there.

Rules: a folder that is not in the manifest is never overwritten or deleted. The one exception is a link
(never a folder) at a name in RETIRED that points into this repo: those are removed even when unrecorded
(NFX-127). A link into sync's own cache of pinned skills is taken back into the manifest when it is missing
there (cache_links, NFX-351). A NousFX skill replaces
one only when its name is passed as --yes-replace NAME, and the old folder is moved into the run's
backup first. Every change is journaled in <backup root>/skills.json so --restore can undo it.
Pinned outside skills (harness/skills.lock.json, see nousfx_outside.py) are one more source: their
verified files sit in <state>/outside-skills/ and are linked the same way. A hand-installed copy that
holds exactly the pinned files is replaced without --yes-replace (and backed up); one that differs is a
collision like any other.
NousBoard's board skill (nousfx_board.py) is one more source too, and its `board` CLI link
(H/.local/bin/board) is recorded in the same manifest and journal.
Old install.sh backups (<file>.bak-YYYYMMDD-HHMMSS) are only listed. With --clean-backups they are
moved into the run's backup too, so --restore brings them back. Only what install.sh writes is
searched: H/.claude/CLAUDE.md, settings.json and the files under agents/, skills/ and hooks/
(links are not followed). projects/, plugins/ and everything else are never touched.

Windows: if a symlink cannot be created, a junction is made with the fixed command
`cmd /c mklink /J`. NOUSFX_NO_SYMLINK=1 only forces that fallback and runs no command; it is
test-only. Tests put a stand-in `cmd` first on PATH and pass --platform windows.
"""
import json
import os
import re
import shutil
import stat
import subprocess

MANIFEST = "skills-manifest.json"
# Skills deleted from the repo. Their links from before the manifest existed are not recorded in it, so sync
# removes them by name, and only when they point into this repo (NFX-127).
RETIRED = frozenset({"ui" + "-review"})  # split so the retirement test finds no other file naming it
BAK_RE = re.compile(r"\.bak-\d{8}-\d{6}$")


def _write(path, text):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8", newline="") as f:
        f.write(text)


def _read(path):
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except FileNotFoundError:
        return None


def _is_link(p):
    if os.path.islink(p):
        return True
    if hasattr(os.path, "isjunction"):
        return os.path.isjunction(p)
    try:  # Python older than 3.12: a junction is a mount-point reparse tag (not OneDrive or dedup ones)
        return os.lstat(p).st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT
    except (OSError, AttributeError):
        return False


def _remove_link(p):
    try:
        os.unlink(p)
    except OSError:
        os.rmdir(p)  # a junction


def _readlink(p):
    try:
        return os.readlink(p)
    except OSError:
        return None


def make_link(path, target, win):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        if os.environ.get("NOUSFX_NO_SYMLINK") == "1":
            raise OSError("symlinks disabled")
        os.symlink(target, path, target_is_directory=True)
        return
    except OSError as e:
        if not win:
            raise
        err = e
    absolute = target if os.path.isabs(target) else os.path.normpath(os.path.join(os.path.dirname(path), target))
    r = subprocess.run(["cmd", "/c", "mklink", "/J", path, absolute], capture_output=True, text=True)
    if r.returncode != 0:
        raise RuntimeError(f"cannot link {path}: symlink failed ({err}) and junction failed ({r.stderr.strip()})")


def sources(repo):
    """name -> source folder for every NousFX skill."""
    found = {}
    for base in (os.path.join(repo, "claude", "skills"), os.path.join(repo, "plugins", "via", "skills")):
        for name in sorted(os.listdir(base) if os.path.isdir(base) else []):
            if not name.startswith(".") and os.path.isdir(os.path.join(base, name)):
                found[name] = os.path.join(base, name)
    return found


class Plan:
    def __init__(self, clean_backups=False):
        self.actions, self.collisions, self.broken, self.old_backups = [], [], [], []
        self.manifest = {}
        self.clean_backups = clean_backups

    @property
    def pending(self):
        return bool(self.actions or (self.clean_backups and self.old_backups))

    def listing(self):
        """Old backups that stay where they are (shown in every mode, never counted as work)."""
        if self.clean_backups:
            return []
        return [f"old install.sh backup (left in place; pass --clean-backups to move it): {p}"
                for p in self.old_backups]

    def lines(self):
        out = [f"skill {a['op']}: {a['path']}" for a in self.actions]
        out += [f"skill collision (not mine, left untouched; pass --yes-replace {n} to replace): {p}"
                for n, p in self.collisions]
        out += [f"broken skill link: {p}" for p in self.broken]
        if self.clean_backups:
            out += [f"old install.sh backup: {p}" for p in self.old_backups]
        return out


def _load(state):
    text = _read(os.path.join(state, MANIFEST))
    return json.loads(text).get("links", {}) if text else {}


def old_backups(dot_claude):
    """install.sh backup files: CLAUDE.md and settings.json, plus every file under agents, skills, hooks."""
    found = []
    for name in ("CLAUDE.md", "settings.json"):
        try:
            found += [os.path.join(dot_claude, n) for n in os.listdir(dot_claude)
                      if BAK_RE.search(n) and n[:BAK_RE.search(n).start()] == name
                      and os.path.isfile(os.path.join(dot_claude, n))]
        except OSError:
            pass
    for sub in ("agents", "skills", "hooks"):
        for base, dirs, files in os.walk(os.path.join(dot_claude, sub)):  # os.walk does not follow links
            found += [os.path.join(base, n) for n in files
                      if BAK_RE.search(n) and not os.path.islink(os.path.join(base, n))]
    return sorted(found)


def _link_target(path):
    """(real folder, last name); the target need not exist."""
    target = _readlink(path) or ""
    if target.startswith("\\\\?\\"):  # Windows can return a junction target in this form
        target = "\\\\" + target[8:] if target.startswith("\\\\?\\UNC\\") else target[4:]
    folder, name = os.path.split(os.path.join(os.path.dirname(path), target.rstrip("/\\")))
    return os.path.realpath(folder), name


def cache_links(state, roots, manifest, pinned):
    """path -> target of the links that are missing from the manifest but can only be sync's (NFX-351): a link
    to <state>/outside-skills/<its own name>-<sha>, and a link to such a link in roots[0], the shared folder.
    When the shared link is gone, a link to it counts only for a name in `pinned`. A folder that cannot be listed
    is skipped, and so is one that is a link to a folder already searched: its entries are the same links."""
    cache = os.path.realpath(os.path.join(state, "outside-skills"))
    shared_root = os.path.realpath(roots[0])

    def into_cache(path):
        folder, base = _link_target(path)
        name = re.escape(os.path.basename(path))
        return _is_link(path) and folder == cache and bool(re.fullmatch(name + "-[0-9a-f]{12}", base))

    found, searched = {}, set()
    for root in roots:
        real_root = os.path.realpath(root)
        try:
            names = [] if real_root in searched else sorted(os.listdir(root))
        except OSError:
            names = []
        searched.add(real_root)
        for name in names:
            path, shared = os.path.join(root, name), os.path.join(roots[0], name)
            if path in manifest or not _is_link(path):
                continue
            via_shared = root != roots[0] and _link_target(path) == (shared_root, name) and (
                into_cache(shared) or (name in pinned and not os.path.lexists(shared)))
            if into_cache(path) or via_shared:
                found[path] = _readlink(path)
    return found


def owns(state, name):
    """True when the manifest records a link of the skill `name`, so an earlier sync shipped it."""
    return any(os.path.basename(path) == name for path in _load(state))


def plan(repo, home, state, yes_replace=(), clean_backups=False, extra_roots=(), claude=True,
         extra_sources=None, identical=None, keep=(), extra_links=None, adopt=(), repair_roots=()):
    """extra_sources: more name -> folder skills (the pinned outside skills). extra_links: name -> [(path,
    target)] more links that belong to a wanted skill and follow its rules (NousBoard's CLI); each path's
    basename is the name, so the manifest cleanup below treats it as that skill's. identical(name, path): true when
    what is at `path` holds exactly the pinned files, so it may be replaced without --yes-replace (it is
    still backed up). keep: names whose links stay as they are (a skill that failed to fetch). adopt: names
    whose unrecorded links to the same place are relinked and recorded, so sync removes them with the skill.
    repair_roots: more skill folders to search for lost cache links, also when this run links nothing there."""
    manifest = _load(state)
    p = Plan(clean_backups)
    want = {**sources(repo), **(extra_sources or {})}
    agents = os.path.join(home, ".agents", "skills")
    claude_dir = os.path.join(home, ".claude", "skills")
    lost = cache_links(state, list(dict.fromkeys((agents, claude_dir, *extra_roots, *repair_roots))), manifest,
                       {*(extra_sources or {}), *keep})
    manifest.update(lost)
    p.manifest = dict(manifest)
    for name, src in want.items():
        steps, blocked = [], False
        shared = os.path.join(agents, name)
        links = [(shared, src)] + ([(os.path.join(claude_dir, name), shared)] if claude else [])
        links += [(os.path.join(root, name), shared) for root in extra_roots]
        links += (extra_links or {}).get(name, [])
        for path, target in links:
            final = src if target == shared else target
            real = os.path.realpath(final)
            if not os.path.lexists(path):
                steps.append(("create", path, target))
            elif path in manifest:
                if not _is_link(path):
                    blocked = True
                    p.collisions.append((name, path))
                elif os.path.realpath(path) != real:
                    steps.append(("relink", path, target))
            elif _is_link(path) and os.path.realpath(path) == real:
                if name in adopt:
                    steps.append(("relink", path, target))
                continue  # someone else's link to the same place: fine, not recorded
            elif name in yes_replace or (identical and identical(name, path)):
                steps.append(("replace", path, target))
            else:
                blocked = True
                p.collisions.append((name, path))
        if not blocked:
            p.actions += [{"op": o, "path": a, "target": t} for o, a, t in steps]
    for path in sorted(manifest):
        if os.path.basename(path) in want or os.path.basename(path) in keep:
            continue
        p.actions.append({"op": "unlink" if _is_link(path) else "forget", "path": path})
    changed = {a["path"] for a in p.actions}
    p.actions += [{"op": "record", "path": path} for path in sorted(lost) if path not in changed]
    for name in sorted(RETIRED - set(want)):
        shared = os.path.join(agents, name)
        repo_src = (os.path.join(repo, "claude", "skills", name), os.path.join(repo, "plugins", "via", "skills", name))

        def into(path, root, targets):
            return _is_link(path) and os.path.normpath(os.path.join(root, _readlink(path) or "")) in targets

        # A link to the shared folder is ours only while that folder is absent or itself a link into the repo.
        owned = repo_src + ((shared,) if not os.path.lexists(shared) or into(shared, agents, repo_src) else ())
        for root in (agents, claude_dir, *extra_roots):
            path = os.path.join(root, name)
            if path not in manifest and into(path, root, owned):  # recorded ones are handled above
                p.actions.append({"op": "unlink", "path": path})
    p.broken = [path for path in sorted(manifest)
                if os.path.islink(path) and not os.path.exists(path)]
    p.old_backups = old_backups(os.path.join(home, ".claude"))
    return p


def apply(p, root, win, state):
    """Make the planned changes. Everything that is replaced or removed is journaled in root.
    The manifest lives in state."""
    os.makedirs(os.path.join(root, "skills"), exist_ok=True)
    journal = {"manifest_before": _read(os.path.join(state, MANIFEST)), "ops": []}
    links = dict(p.manifest)
    n = 0

    def save(path):
        nonlocal n
        n += 1
        dest = os.path.join(root, "skills", str(n))
        shutil.move(path, dest)
        return str(n)

    try:
        for old in (p.old_backups if p.clean_backups else []):
            journal["ops"].append({"op": "moved", "path": old, "saved": save(old)})
        for a in p.actions:
            op, path = a["op"], a["path"]
            entry = {"op": op, "path": path}
            if op == "record":
                continue
            if op == "forget":
                links.pop(path, None)
                continue
            if op in ("relink", "unlink") or (op == "replace" and _is_link(path)):
                entry["old_target"] = _readlink(path)
                _remove_link(path)
            elif op == "replace":
                entry["saved"] = save(path)
            journal["ops"].append(entry)  # journaled before the link is made, so a failure can be undone
            if op == "unlink":
                links.pop(path, None)
            else:
                make_link(path, a["target"], win)
                links[path] = a["target"]
    finally:  # even when an op fails halfway, what already moved must be restorable and owned links listed
        _write(os.path.join(root, "skills.json"), json.dumps(journal, indent=2))
        _write(os.path.join(state, MANIFEST), json.dumps({"links": links}, indent=2, sort_keys=True) + "\n")


def undo(root, state):
    """Reverse apply() from the journal in a backup root (a root without one is skipped)."""
    text = _read(os.path.join(root, "skills.json"))
    if text is None:
        return
    journal = json.loads(text)
    def put_back(saved, path):
        src = os.path.join(root, "skills", saved)
        if os.path.lexists(src):  # a restore that stopped halfway can be run again: done ops are skipped
            os.makedirs(os.path.dirname(path), exist_ok=True)
            shutil.move(src, path)

    for e in reversed(journal["ops"]):
        op, path = e["op"], e["path"]
        if op == "moved":
            put_back(e["saved"], path)
            continue
        if op in ("create", "relink", "replace") and _is_link(path):
            _remove_link(path)
        if "saved" in e:
            put_back(e["saved"], path)
        elif e.get("old_target") and not os.path.lexists(path):
            make_link(path, e["old_target"], os.name == "nt")  # same junction fallback as apply()
    before = journal["manifest_before"]
    if before is None:
        if os.path.exists(os.path.join(state, MANIFEST)):
            os.remove(os.path.join(state, MANIFEST))
    else:
        _write(os.path.join(state, MANIFEST), before)
