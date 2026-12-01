"""Shared safety stops for review.py and argon_review.py. Import it, then call the functions.

Run the scripts as `python3 -I -B` (`python -I -B` on Windows). Every stop prints "Nothing was sent." and exits:
3 setup, 4 not allowed, 5 nothing to send, 6 too large, 7 likely secret, 8 bad screenshots, 9 the Argon call failed.

Routes (NFX-164). Argon runs through agy (the Antigravity CLI, Google AI Pro subscription) when the project's
outbound allow-list entry lists `agy`. It uses the billed gemini-api key when the entry lists `gemini` and agy is
not listed, is not installed, is not signed in, or reached the subscription limit. Any other agy failure (a
timeout, say) stops with exit 9: it never falls back to the billed key. The reply says which route ran, and why
when it fell back.

The scripts never read the Gemini key. gemini-api reads it from the OS keyring (macOS keychain, Windows
Credential Manager). check_key() refuses to run unless gemini-api reports the key's source as the keyring, and
child_env() hides the key variables from every child process.
"""
import functools
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import secret_patterns  # noqa: E402

HERE = os.path.dirname(os.path.realpath(__file__))
CLI_VERSION = "0.4.5"
MODEL = "gemini-4-argon"
AGY_MODEL = "gemini-4-neon-high"
AGY_MODEL_ARG_RE = re.compile(r"gemini-[a-z0-9.-]{1,60}")
AGY_TIMEOUT = 600
VIA_TIMEOUT = 30  # seconds for a via_outbound.py answer; it reads one small file and runs one git call
VIA_SCRIPTS = os.path.join(HERE, "..", "..", "..", "..", "plugins", "via", "scripts")
MODELS_TIMEOUT = 30  # seconds for `agy models`, which makes one network call
PINS = (("claude/skills/gemini-review/scripts/gemini_common.py", os.path.realpath(__file__), "AGY_MODEL"),
        ("plugins/via/scripts/via_second_opinion.py", os.path.join(VIA_SCRIPTS, "via_second_opinion.py"), "AGY_MODEL"),
        ("plugins/via/scripts/via_agy_call.py", os.path.join(VIA_SCRIPTS, "via_agy_call.py"), "MODEL"))
TIER_PY = os.path.join(HERE, "..", "..", "review-loop", "scripts", "tier.py")
MAX_BYTES = 200000  # the most diff text one call may send
STRIP_ENV = ("GEMINI_API_KEY", "GOOGLE_API_KEY")
CLI_TIMEOUT = 600

# Files that often hold secrets never go into a diff: the deny-rule patterns plus the broad ones (NFX-103).
EXCLUDE_NAMES = secret_patterns.DENY + secret_patterns.EXCLUDE_ONLY
EXCLUDES = [":(exclude,icase,glob)**/%s" % p for p in EXCLUDE_NAMES]

# Same pattern Via's setup uses (a test keeps them equal). Matched on bytes, so a line with invalid UTF-8 cannot hide a secret.
SECRET_PATTERN = (
    r"(AKIA[0-9A-Z]{16}|AIza[0-9A-Za-z_-]{35}|AQ\.[0-9A-Za-z_-]{20,}|gh[pousr]_[0-9A-Za-z]{36}"
    r"|github_pat_[0-9A-Za-z_]{20,}|glpat-[0-9A-Za-z_-]{20,}|(^|[^0-9A-Za-z_-])sk-[0-9A-Za-z_-]{20,}"
    r"|[sr]k_live_[0-9A-Za-z]{10,}|xox[baprs]-[0-9A-Za-z-]{10,}"
    r"|eyJ[0-9A-Za-z_-]{10,}\.eyJ[0-9A-Za-z_-]{10,}|-----BEGIN [A-Z ]*PRIVATE KEY)"
)
_SECRET_RE = re.compile(SECRET_PATTERN.encode("ascii"), re.MULTILINE)


def stop(code, message):
    sys.stderr.write(message + "\n")
    sys.exit(code)


def take_platform(argv):
    """Pops the test-only `--platform windows|posix`, accepted only as the first two arguments. Returns (platform, rest)."""
    platform = "windows" if os.name == "nt" else "posix"
    rest = list(argv)
    if rest[:1] == ["--platform"]:
        if len(rest) < 2 or rest[1] not in ("windows", "posix"):
            stop(3, "Bad --platform. Nothing was sent.")
        platform = rest[1]
        del rest[:2]
    return platform, rest


def home_dir():
    try:
        import pwd
        return os.path.realpath(pwd.getpwuid(os.getuid()).pw_dir)
    except ImportError:  # Windows has no pwd; the profile folder is its user record
        return os.path.realpath(os.environ.get("USERPROFILE") or os.path.expanduser("~"))


def child_env():
    return {k: v for k, v in os.environ.items() if k not in STRIP_ENV}


def _inside(path, folder):
    path, folder = os.path.normcase(os.path.realpath(path)), os.path.normcase(os.path.realpath(folder))
    try:
        return os.path.commonpath([path, folder]) == folder
    except ValueError:  # different drives
        return False


def _repo_top():
    """The folder holding .git above the current folder, found without running git (None outside a repo)."""
    folder = os.getcwd()
    while True:
        if os.path.exists(os.path.join(folder, ".git")):
            return folder
        parent = os.path.dirname(folder)
        if parent == folder:
            return None
        folder = parent


@functools.lru_cache(maxsize=None)
def which(name):
    """Absolute path of a program found on PATH, or None. Skips relative PATH entries and any folder inside the current folder or the repo.

    Windows CreateProcess looks a bare program name up in the current folder first, and that folder is the repo under
    review, so every program here is started by absolute path. On Windows only .exe and .com files count: a .bat or
    .cmd would run through cmd.exe, which looks its own commands up in the current folder.
    """
    skip = [d for d in (os.getcwd(), _repo_top()) if d]
    exts = [""] if os.name != "nt" or name.lower().endswith((".exe", ".com")) else [".exe", ".com"]
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        if not folder or not os.path.isabs(folder) or any(_inside(folder, d) for d in skip):
            continue
        for ext in exts:
            path = os.path.join(folder, name + ext)
            if os.path.isfile(path) and os.access(path, os.X_OK):
                return path
    return None


def find_cli(platform):
    """~/.local/bin first; else PATH, but never a program inside the repo being reviewed (which() skips those)."""
    name = "gemini-api.exe" if platform == "windows" else "gemini-api"
    local = os.path.join(home_dir(), ".local", "bin", name)
    if os.access(local, os.X_OK) and not any(_inside(local, d) for d in (os.getcwd(), _repo_top()) if d):
        return local  # the home folder can itself be a repo (dotfiles), so this is checked too
    cli = which(name)
    if not cli:
        stop(3, "gemini-api is not installed")
    return cli


def _run(cmd, **kw):
    """Runs a probe in an empty folder, so nothing in the repo can steer it."""
    with tempfile.TemporaryDirectory(prefix="gemini-") as empty:
        return subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, env=child_env(), timeout=30,
                              cwd=empty, **kw)


def check_cli(cli):
    try:
        out = _run([cli, "version"], text=True, errors="replace").stdout
    except (OSError, subprocess.SubprocessError):
        out = ""
    if not re.search(r"(^|[^0-9.])%s($|[^0-9.])" % re.escape(CLI_VERSION), out):
        stop(3, "Stopped: gemini-api is not the pinned %s. Nothing was sent." % CLI_VERSION)


def check_key(cli):
    """Stops unless gemini-api reports the key's source as the OS keyring. Only the source is read, never the value."""
    creds = None
    try:
        out = _run([cli, "whoami", "--output-format", "json"], text=True, errors="replace").stdout
        creds = json.loads(out).get("credentials")
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        pass
    if isinstance(creds, dict) and all(isinstance(e, dict) for e in creds.values()):
        sources = [e.get("source") for e in creds.values() if e.get("source") not in (None, "unset")]
        if sources and all(s == "keyring" for s in sources):  # every credential in use must come from the keyring
            return
    stop(3, "Stopped: the Gemini key must be in the OS keyring (run `gemini-api auth login`). Nothing was sent.")


def check_range(rng):
    if rng.startswith("-"):
        stop(3, "Stopped: bad range %s. Nothing was sent." % rng)


def git(*args):
    exe = which("git")
    if not exe:
        stop(3, "Stopped: git was not found on PATH. Nothing was sent.")
    try:
        return subprocess.run([exe, *args], stdin=subprocess.DEVNULL, capture_output=True)
    except OSError as e:
        stop(3, "Stopped: git could not run (%s). Nothing was sent." % type(e).__name__)


def go_to_root():
    r = git("rev-parse", "--show-toplevel")
    if r.returncode != 0 or not r.stdout.strip():
        stop(3, "Stopped: not in a git repo. Nothing was sent.")
    os.chdir(os.fsdecode(r.stdout.strip()))


def read_visibility():
    """The origin repo's visibility (PUBLIC, PRIVATE, INTERNAL) or UNKNOWN. Reads origin on purpose: a bare `gh repo view` prefers `upstream`, so a private fork would read as public."""
    try:
        url = os.fsdecode(git("remote", "get-url", "origin").stdout.strip())
        gh = which("gh")
        if url and gh:
            out = _run([gh, "repo", "view", url, "--json", "visibility"], text=True, errors="replace")
            return str(json.loads(out.stdout).get("visibility") or "UNKNOWN")
    except (OSError, subprocess.SubprocessError, ValueError, AttributeError):
        pass
    return "UNKNOWN"


def git_diff(rng, paths):
    """The diff as bytes, with secret-looking files excluded. External diff and textconv programs from repo config never run."""
    r = git("diff", "--no-ext-diff", "--no-textconv", rng, "--", *paths, *EXCLUDES)
    if r.returncode != 0:
        stop(3, "Stopped: git diff failed for %s. Nothing was sent." % rng)
    return r.stdout


def _via(script, *args, timeout=30):
    """Runs a Via script from this repo, never from the plugin cache: a cache copy can be stale or hand-edited.
    Started from an empty folder: on Windows its bare `git` calls would otherwise look in the repo first."""
    path = os.path.join(VIA_SCRIPTS, script)
    if not os.path.isfile(path):
        stop(3, "Stopped: %s not found (run this from a NousFX checkout). Nothing was sent." % script)
    if any(_inside(sys.executable, d) for d in (os.getcwd(), _repo_top()) if d):
        stop(3, "Stopped: the Python interpreter is inside the repo being reviewed. Nothing was sent.")
    with tempfile.TemporaryDirectory(prefix="argon-") as empty:
        try:
            return subprocess.run([sys.executable, "-I", "-B", path, *args], stdin=subprocess.DEVNULL,
                                  capture_output=True, timeout=timeout, cwd=empty)
        except (OSError, subprocess.SubprocessError):
            return None


def _outbound(*args):
    """Asks via_outbound.py about this project. Stops with exit 3 when it cannot run or does not answer in time, so a
    stalled answer is never read as "not allowed" or "no code paths" (NFX-203)."""
    r = _via("via_outbound.py", *args, "--project", os.getcwd(), timeout=VIA_TIMEOUT)
    if r is None:
        stop(3, "Stopped: via_outbound.py did not answer in %d s (it would not start, or the machine is too busy). "
                "Try again. Nothing was sent." % VIA_TIMEOUT)
    return r


def _allowed(dest):
    code = _outbound("check", "--dest", dest).returncode
    if code not in (0, 20):
        stop(3, "Stopped: could not read the outbound allow-list (via_outbound.py exit %d). Nothing was sent." % code)
    return code == 0


def plan_route():
    """Which routes the outbound allow-list opens, and the code paths Gemini may see. Any doubt stops the run."""
    route = {"agy": _allowed("agy"), "gemini": _allowed("gemini")}
    if not (route["agy"] or route["gemini"]):
        stop(4, "Stopped: this project is not allow-listed for agy or gemini in ~/.config/nousfx/via.json. "
                "Nothing was sent.")
    listed = _outbound("paths", "--dest", "agy" if route["agy"] else "gemini")
    paths = [os.fsdecode(p) for p in listed.stdout.split(b"\0") if p] if listed.returncode == 0 else []
    if not paths:
        stop(4, "Stopped: the allow-list entry names no gemini_code_paths. Nothing was sent.")
    route["paths"] = paths
    return route


def read_pins():
    """[(model, "file:line")] of the pinned agy models, read from the source so the line is the real one."""
    pins = []
    for shown, path, name in PINS:
        found = None
        try:
            with open(path, encoding="utf-8") as f:
                for number, line in enumerate(f, 1):
                    found = re.match(r'%s = "([^"]+)"' % name, line)
                    if found:
                        pins.append((found.group(1), "%s:%d" % (shown, number)))
                        break
        except (OSError, ValueError):
            pass
        if not found:
            stop(3, "Stopped: no pinned %s could be read in %s. Nothing was sent." % (name, shown))
    return pins


def check_pins():
    """Stops with exit 3 when `agy models` does not list a pinned agy model (NFX-331). A list that cannot be read
    proves nothing about the models, so it is only a note, and so is agy missing, signed out or at its limit."""
    pins = read_pins()
    r = _via("via_agy_call.py", "models", "--project", os.getcwd(), "--timeout", str(MODELS_TIMEOUT),
             timeout=MODELS_TIMEOUT * 2 + 30)  # its own wait is up to twice the limit
    said = os.fsdecode(r.stderr).strip() if r else "It did not answer."
    if r and r.returncode in (21, 22):
        sys.stderr.write("Note: the pinned agy models were not checked. %s\n" % said)
        return
    try:
        models = json.loads(r.stdout)["models"] if r and r.returncode == 0 else None
    except (ValueError, KeyError, TypeError):
        models = None
    if not isinstance(models, list) or not models:
        sys.stderr.write("Note: could not read the `agy models` list, so the pinned models were not checked. %s\n" % said)
        return
    gone = ["%s (pinned at %s)" % pin for pin in pins if pin[0] not in models]
    if gone:
        stop(3, "Stopped: not listed by `agy models`: %s. Nothing was sent." % ", ".join(gone))


def outside_paths(paths, rng=None):
    """Files outside the allowed paths: those the diff `rng` changes plus untracked ones, or with no `rng` every
    tracked and untracked file. A two-commit range (`a..b`) leaves out untracked files, which it does not change.
    A caller that cannot limit what agy reads to the allowed paths stops on any."""
    excludes = [":(exclude)%s" % p for p in paths]
    listed = git("diff", "--no-ext-diff", "--name-only", "-z", rng, "--", ".", *excludes) if rng else \
        git("ls-files", "-z", "--cached", "--", ".", *excludes)
    untracked = git("ls-files", "-z", "--others", "--exclude-standard", "--", ".", *excludes) \
        if not (rng and ".." in rng) else subprocess.CompletedProcess([], 0, b"", b"")
    if listed.returncode != 0 or untracked.returncode != 0:
        stop(3, "Stopped: git could not list the files outside gemini_code_paths. Nothing was sent.")
    return sorted({os.fsdecode(n) for n in (listed.stdout + b"\0" + untracked.stdout).split(b"\0") if n})


def load_is_doc(path=TIER_PY):
    """review-loop's doc rule (tier.py's is_doc) minus tier.py's built-in risk paths (requirements.txt,
    CMakeLists.txt, .github/), which a deep review must see; or None, with a stderr note, when tier.py cannot be
    loaded (NFX-293)."""
    try:
        spec = importlib.util.spec_from_file_location("tier_for_gemini_review", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        is_doc, risk_path_hit = module.is_doc, module.risk_path_hit
    except Exception as e:  # noqa: BLE001 - any load failure means no doc rule, so every outside file still stops the run
        sys.stderr.write("Note: could not load tier.py (%s: %s), so docs outside gemini_code_paths stop the run "
                         "too.\n" % (path, type(e).__name__))
        return None
    return lambda name: is_doc(name) and not risk_path_hit(name, ())


def split_docs(names, is_doc):
    """(not docs, docs). With no doc rule, every file counts as not a doc."""
    if is_doc is None:
        return list(names), []
    return [n for n in names if not is_doc(n)], [n for n in names if is_doc(n)]


def new_files(paths, budget):
    """Untracked text files inside the allowed paths, as diff-like text. Regular files only: a symlink could point outside them."""
    if budget < 0:  # the tracked diff alone is over the limit: stop before any untracked file is read
        stop(6, "Stopped: the diff is over the %d limit. Nothing was sent." % MAX_BYTES)
    r = git("ls-files", "-z", "--others", "--exclude-standard", "--", *paths, *EXCLUDES)
    if r.returncode != 0:
        stop(3, "Stopped: git ls-files failed. Nothing was sent.")
    out = b""
    for raw in r.stdout.split(b"\0"):
        if not raw:
            continue
        name = os.fsdecode(raw)
        if not os.path.isfile(name) or os.path.islink(name):
            continue
        try:
            with open(name, "rb") as f:
                content = f.read(budget + 1)
        except OSError:
            stop(3, "Stopped: cannot read %s. Nothing was sent." % name)
        if b"\0" in content:
            continue
        out += b"\n--- new file: " + raw + b"\n" + content
        if len(out) > budget:
            stop(6, "Stopped: the new files are over the %d limit. Nothing was sent." % MAX_BYTES)
    return out


def allowed_diff(rng, paths):
    """The diff inside the allowed paths, plus untracked files there, as bytes."""
    diff = git_diff(rng, paths)
    return diff + new_files(paths, MAX_BYTES - len(diff))


def stop_on_secret(data):
    """Scans the text as it is and again with each line's diff marker (+, - or space) removed: a secret at the start of a removed line follows a `-`."""
    if _SECRET_RE.search(data) or _SECRET_RE.search(re.sub(rb"(?m)^[-+ ]", b"", data)):
        stop(7, "Stopped: the text looks like it contains a secret. Nothing was sent.")


def run_analyze(cli, args, files):
    """Runs `gemini-api analyze` in an empty temp folder (repo files stay out of reach). Returns its JSON reply."""
    workdir = tempfile.mkdtemp(prefix="gemini-")
    try:
        for name, data in files.items():
            with open(os.path.join(workdir, name), "wb") as f:
                f.write(data)
        try:
            r = subprocess.run([cli, "analyze", *args], cwd=workdir, env=child_env(), stdout=subprocess.PIPE,
                               stdin=subprocess.DEVNULL, timeout=CLI_TIMEOUT)
        except (OSError, subprocess.SubprocessError) as e:
            stop(9, "gemini-api failed (%s)." % type(e).__name__)
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    if r.returncode != 0:
        stop(9, "gemini-api failed (exit %d)." % r.returncode)
    try:
        reply = json.loads(r.stdout)
    except ValueError:
        reply = None
    if not isinstance(reply, dict) or not isinstance(reply.get("text"), str):
        stop(9, "gemini-api answered in an unexpected shape.")
    return reply


def run_agy(system, question, files, model=AGY_MODEL):
    """One Argon call through via_agy_call.py. Returns (reply, None), or (None, why) when the caller may fall back
    to the billed key: agy reached the subscription limit (exit 21), or is not installed or not signed in (22).
    Stops with exit 9 on any other failure."""
    workdir = tempfile.mkdtemp(prefix="argon-agy-")
    try:
        args = []
        for name, data in files.items():
            with open(os.path.join(workdir, name), "wb") as f:
                f.write(data)
            args += ["--file", os.path.join(workdir, name)]
        prompt = os.path.join(workdir, ".prompt")
        with open(prompt, "w", encoding="utf-8") as f:
            f.write("%s\n\nThe attached files: %s.\n\n%s" % (system, ", ".join(sorted(files)), question))
        r = _via("via_agy_call.py", "text", "--prompt-file", prompt, "--model", model, "--project", os.getcwd(),
                 "--timeout", str(AGY_TIMEOUT), *args, timeout=AGY_TIMEOUT + 120)  # inner wait is +30 s
    finally:
        shutil.rmtree(workdir, ignore_errors=True)
    if r is None:
        stop(9, "Stopped: agy did not answer. Argon did not run.")
    said = os.fsdecode(r.stderr).strip()
    if r.returncode in (21, 22):
        return None, said
    if r.returncode != 0:
        stop(9, said or "Stopped: agy failed (exit %d). Argon did not run." % r.returncode)
    try:
        reply = json.loads(r.stdout)
        text, usage = reply["response"], reply.get("usage")
    except (ValueError, KeyError, TypeError):
        stop(9, "Stopped: agy answered in an unexpected shape. Argon did not run.")
    return {"text": text, "usage": usage if isinstance(usage, dict) else {}}, None


def ask(route, platform, system, question, files, model=AGY_MODEL, extra=None):
    """Sends the files to Argon on the route plan_route() chose, and prints the JSON reply: {"text", "usage",
    "route": "agy" or "gemini-api"}, plus "fallback" (why) when agy could not answer and the billed key did, plus
    the caller's `extra` fields."""
    why = None
    extra = extra or {}
    if route["agy"]:
        reply, why = run_agy(system, question, files, model=model)
        if reply is not None:
            return _print(dict(reply, route="agy", **extra))
        if not route["gemini"]:
            stop(9, "%s The project does not allow the billed Gemini API (gemini), so Argon did not run." % why)
        sys.stderr.write("Note: agy could not answer (%s). Trying the billed Gemini API key.\n" % why)
    cli = find_cli(platform)
    check_cli(cli)
    check_key(cli)
    inputs = []
    for name in files:
        inputs += ["-i", name]
    reply = run_analyze(cli, ["-m", MODEL, *inputs, "--system", system, "--output-format", "json", question], files)
    reply["route"] = "gemini-api"
    reply.update(extra)
    if why:
        reply["fallback"] = "agy could not answer, so the billed Gemini API key was used. %s" % why
        sys.stderr.write("Note: %s\n" % reply["fallback"])
    _print(reply)


def _print(reply):
    sys.stdout.write(json.dumps(reply) + "\n")
    sys.stdout.flush()
