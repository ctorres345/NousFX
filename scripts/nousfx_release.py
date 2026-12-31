"""nousfx_release: tell me what a model release left outdated (NFX-354). Used by nousfx_sync.py --check,
usage-report.py and review_replay.py (through usage-report).

One record, in <repo>/harness/models.toml beside the role table (read with nousfx_agents._parse_toml):

    [claude_code]
    min_version = "2.1.354"     # the oldest Claude Code that runs the models the roles name

    [prices.opus]               # $/MTok, public API list prices; usage-report weighs models with them
    input = 4.0
    output = 20.0
    cache_read = 0.20

The expected main model is personal, so it lives in <state-home>/local.toml, never in the repo:

    [claude]
    main_model = "opus"

`nousfx_sync.py --check` prints a warning on stderr (never a drift line, never a different exit code) when:
  - `claude --version` is below min_version, or cannot be read ("could not read");
  - ~/.claude/settings.json's "model" is a different family from main_model (skipped when unset);
  - a requirement line in the docs (REQUIREMENT_LINES) names another version or model. Dated records, such
    as a "passed 2026-12-22 (Claude Code 2.1.355)" result, are not requirement lines and are never read.
The version read has a 10 s timeout and is cached in <state-home>/claude-version.json, keyed by the binary's
real path, mtime and size (nousfx_agy.detect_cli_version, shared with agy); a normal sync run writes the
cache. --check reads it, and on a miss (after a Claude Code update) runs `claude --version` without saving.
"""
import json
import os
import re
import typing

import nousfx_agents
import nousfx_agy

VERSION_CACHE = "claude-version.json"
VERSION_TIMEOUT_SECONDS = 10  # a cold start through a Windows npm .cmd shim can take over 2 s
PRICE_KEYS = ("input", "output", "cache_read")
FAMILIES_MOST_SPECIFIC_FIRST = ("opusplan", "fable", "opus", "sonnet", "haiku")


class Requirement(typing.NamedTuple):
    """A doc line that states a requirement. kind "version" must equal min_version, kind "model" must be
    main_model's family. A file that exists but lost its line is reported too."""
    file: str
    pattern: re.Pattern
    kind: str


REQUIREMENT_LINES = tuple(Requirement(*row) for row in (
    ("README.md", re.compile(r"^- Claude Code (\S+) or later", re.M), "version"),
    ("docs/RUNBOOK.md", re.compile(r"^1\. Check Claude Code is (\S+) or later", re.M), "version"),
    ("README.md", re.compile(r'To use the same main model, add `"model": "([^"]*)"`'), "model"),
    ("docs/RUNBOOK.md", re.compile(r'^\s+"model": "([^"]*)",', re.M), "model"),
    ("claude/skills/review-loop/SKILL.md", re.compile(r"^The main model stays `([^`]*)`", re.M), "model"),
))


def load_record(repo):
    """(min_version tuple or None, {family: (input, output, cache_read)}) from harness/models.toml.
    Raises ValueError on a bad value; a missing file or table gives (None, {})."""
    path = os.path.join(repo, "harness", "models.toml")
    try:
        with open(path, encoding="utf-8") as f:
            data = nousfx_agents._parse_toml(f.read())
    except FileNotFoundError:
        return None, {}
    except (OSError, UnicodeDecodeError) as e:
        raise ValueError(f"cannot read {path} ({e})")
    raw = (data.get("claude_code") or {}).get("min_version")
    minimum = parse_version(raw) if raw is not None else None
    if raw is not None and minimum is None:
        raise ValueError(f"{path}: [claude_code] min_version {raw!r} is not X.Y.Z")
    prices = {}
    for fam, row in (data.get("prices") or {}).items():
        try:
            prices[fam] = tuple(float(row[k]) for k in PRICE_KEYS)
        except (KeyError, TypeError, ValueError):
            raise ValueError(f"{path}: [prices.{fam}] needs numbers for {', '.join(PRICE_KEYS)}")
    return minimum, prices


parse_version = nousfx_agy.parse_agy_version


def load_prices(repo):
    """{family: (input, output, cache_read)} from the record; ValueError when there is none, so a broken checkout
    never prices every run at $0."""
    prices = load_record(repo)[1]
    if not prices:
        raise ValueError(f"no [prices.*] tables in {os.path.join(repo, 'harness', 'models.toml')}")
    return prices


def show(version):
    return ".".join(map(str, version))


def family(model):
    """"opus" for "opus", "claude-opus-5-6" or "opus[1m]"; the trimmed lowercase name for anything else."""
    name = (model or "").strip().lower()
    for fam in FAMILIES_MOST_SPECIFIC_FIRST:
        if fam in name:
            return fam
    return name


def claude_version(state=None, write_cache=False, timeout=VERSION_TIMEOUT_SECONDS):
    """The installed Claude Code version as a tuple, or None when `claude` is missing or says something odd."""
    return nousfx_agy.detect_cli_version("claude", VERSION_CACHE, state, write_cache, timeout)


def write_version_cache_for_check(repo, state):
    """Write the version cache for --check, when the repo records a minimum. Never fails the run."""
    try:
        if load_record(repo)[0]:
            claude_version(state=state, write_cache=True)
    except ValueError:
        pass


def expected_model(local):
    """main_model from the parsed local.toml, or None when it is not set."""
    value = (local.get("claude") or {}).get("main_model") if isinstance(local, dict) else None
    return value.strip() if isinstance(value, str) and value.strip() else None


def settings_model(home):
    """(model or None, problem or None) from ~/.claude/settings.json."""
    path = os.path.join(home, ".claude", "settings.json")
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return None, None
    except (OSError, ValueError) as e:
        return None, f"could not read {path} ({e})"
    model = data.get("model") if isinstance(data, dict) else None
    return (model if isinstance(model, str) else None), None


def version_warning(minimum, version):
    if minimum is None:
        return None
    if version is None:
        return (f"warning: could not read the Claude Code version (`claude --version`); NousFX needs "
                f"{show(minimum)} or later (harness/models.toml).")
    if version < minimum:
        return (f"warning: Claude Code is {show(version)}, older than the {show(minimum)} that harness/models.toml "
                f"needs. Run `claude update`.")
    return None


def model_warning(expected, home):
    if not expected:
        return None
    model, problem = settings_model(home)
    where = os.path.join(home, ".claude", "settings.json")
    if problem:
        return f"warning: {problem}; local.toml expects main model {expected!r}."
    if model is None:
        return f"warning: {where} sets no \"model\"; local.toml expects main model {expected!r}."
    if family(model) != family(expected):
        return (f"warning: {where} uses main model {model!r}, but local.toml expects {expected!r}. "
                f"Change one of them.")
    return None


def docs_warnings(repo, minimum, expected):
    """One warning per stale or missing requirement line. Model lines are checked only when expected is set."""
    out, texts = [], {}
    for rel, pattern, kind in REQUIREMENT_LINES:
        want = show(minimum) if kind == "version" and minimum else expected if kind == "model" else None
        if not want:
            continue
        if rel not in texts:
            try:
                with open(os.path.join(repo, *rel.split("/")), encoding="utf-8") as f:
                    texts[rel] = f.read()
            except (OSError, UnicodeDecodeError):
                texts[rel] = None
        text = texts[rel]
        if text is None:
            continue
        m = pattern.search(text)
        if not m:
            out.append(f"warning: {rel} lost its Claude Code {kind} requirement line (nousfx_release.py).")
            continue
        line = text.count("\n", 0, m.start(1)) + 1
        found = m.group(1)
        stale = (parse_version(found) != minimum) if kind == "version" else (family(found) != family(want))
        if stale:
            out.append(f"warning: {rel}:{line} says {found}; it should say {want}.")
    return out


def warnings(repo, home, state, local, version_reader=claude_version):
    """Every release warning for --check, in a fixed order. Raises ValueError on a bad models.toml record."""
    minimum, _ = load_record(repo)
    expected = expected_model(local)
    lines = [version_warning(minimum, version_reader(state)) if minimum else None, model_warning(expected, home)]
    return [line for line in lines if line] + docs_warnings(repo, minimum, expected)
