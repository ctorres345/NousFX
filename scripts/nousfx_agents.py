"""nousfx_agents: generate Claude Code agent files from role-based neutral sources.

An agent in <repo>/harness/agents/*.md names a role (fast, strong, deep) in its frontmatter
instead of a model:

    role: strong

<repo>/harness/models.toml maps each role, per tool, to a model and an effort level. The generator
replaces the `role:` line with `model:` and `effort:` lines (an `effort:` already in the agent
wins) and adds a generated header after the frontmatter. Everything else is copied untouched.

A subfolder of harness/agents that holds a `shared.md` is a family of agents with one prompt
(NFX-352: reviewer-light, reviewer and reviewer-high in harness/agents/reviewers/). Each other
*.md in it is one agent: its frontmatter keys (name, description, role, ...) come first, then
shared.md's keys, then shared.md's body. Its own body, if any, replaces the line
`<!-- variant text -->` in that body; an empty body drops the line and the blank line after it.
"""
import hashlib
import json
import os
import re

TOOL = "claude"


def _parse_toml(text):
    """tomllib on Python 3.11+, else a tiny reader for [a.b] tables of key = "string" or key = number."""
    try:
        import tomllib
        return tomllib.loads(text)
    except ImportError:
        pass
    data, table = {}, None
    for n, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        m = re.fullmatch(r"\[([\w.-]+)\]", line)
        if m:
            table = data
            for part in m.group(1).split("."):
                table = table.setdefault(part, {})
            continue
        m = re.fullmatch(r'([\w-]+)\s*=\s*(?:"([^"]*)"|(-?\d+(?:\.\d+)?))\s*(?:#.*)?', line)
        if not m or table is None:
            raise ValueError(f"line {n}: unsupported syntax")
        num = m.group(3)
        table[m.group(1)] = m.group(2) if num is None else (float(num) if "." in num else int(num))
    return data


def load_roles(repo, error):
    path = os.path.join(repo, "harness", "models.toml")
    try:
        with open(path, encoding="utf-8") as f:
            data = _parse_toml(f.read())
    except FileNotFoundError:
        raise error(f"missing models file: {path}", 2)
    except ValueError as e:
        raise error(f"{path} is not valid TOML ({e})", 2)
    return data.get(TOOL, {})


def render(name, source, roles, header, error):
    """header holds `{src}`, replaced by a hash of this agent's source and its role's model entry."""
    parts = source.split("\n---\n", 1)
    if not source.startswith("---\n") or len(parts) != 2:
        raise error(f"agent {name}: no frontmatter", 2)
    front_lines = parts[0].split("\n")
    body = parts[1]
    role_lines = [i for i, l in enumerate(front_lines) if l.startswith("role:")]
    if len(role_lines) != 1:
        raise error(f"agent {name}: needs exactly one `role:` line in its frontmatter", 2)
    role = front_lines[role_lines[0]].split(":", 1)[1].strip()
    if role not in roles or "model" not in roles[role]:
        known = ", ".join(sorted(roles)) or "none"
        raise error(f"agent {name}: unknown role '{role}' for {TOOL} "
                    f"(roles in harness/models.toml: {known})", 2)
    digest = hashlib.sha256(f"{source}\0{json.dumps(roles[role], sort_keys=True)}".encode("utf-8"))
    header = header.format(src=digest.hexdigest()[:12])
    out = [f"model: {roles[role]['model']}"]
    if not any(l.startswith("effort:") for l in front_lines) and "effort" in roles[role]:
        out.append(f"effort: {roles[role]['effort']}")
    front_lines[role_lines[0]:role_lines[0] + 1] = out
    return "\n".join(front_lines) + "\n---\n\n" + header + "\n" + body


FAMILY_SHARED = "shared.md"
VARIANT_MARK = "<!-- variant text -->\n\n"


def _split(name, text, error):
    parts = text.split("\n---\n", 1)
    if not text.startswith("---\n") or len(parts) != 2:
        raise error(f"agent {name}: no frontmatter", 2)
    return parts


def assemble(name, variant, shared, error):
    """One agent source from a family's shared.md and one variant file."""
    front, extra = _split(name, variant, error)
    shared_front, body = _split(f"{name} ({FAMILY_SHARED})", shared, error)
    if body.count(VARIANT_MARK) != 1:
        raise error(f"agent {name}: {FAMILY_SHARED} needs the line `{VARIANT_MARK.strip()}` once, "
                    "followed by a blank line", 2)
    keys = [{l.split(":", 1)[0] for l in part.split("\n")[1:] if ":" in l and not l[:1].isspace()}
            for part in (front, shared_front)]
    both = sorted(keys[0] & keys[1])
    if both:
        raise error(f"agent {name}: {', '.join(both)} set in both the agent and {FAMILY_SHARED}", 2)
    extra = extra.strip("\n")
    body = body.replace(VARIANT_MARK, extra + "\n\n" if extra else "")
    return front + "\n" + shared_front[len("---\n"):] + "\n---\n" + body


def sources(repo, error):
    """Map of agent file name -> source text: harness/agents/*.md plus each family's variants."""
    src = os.path.join(repo, "harness", "agents")
    out = {}

    def add(fname, text):
        if fname in out:
            raise error(f"agent {fname[:-3]}: defined twice in harness/agents", 2)
        out[fname] = text

    for fname in sorted(os.listdir(src)):
        path = os.path.join(src, fname)
        if fname.endswith(".md") and os.path.isfile(path):
            with open(path, encoding="utf-8") as f:
                add(fname, f.read())
        elif os.path.isfile(os.path.join(path, FAMILY_SHARED)):
            with open(os.path.join(path, FAMILY_SHARED), encoding="utf-8") as f:
                shared = f.read()
            for vname in sorted(os.listdir(path)):
                if not vname.endswith(".md") or vname == FAMILY_SHARED:
                    continue
                with open(os.path.join(path, vname), encoding="utf-8") as f:
                    add(vname, assemble(vname[:-3], f.read(), shared, error))
    return out


def plan_agents(repo, claude_dir, error):
    """Map of absolute path -> generated text. Empty when the repo has no harness/agents."""
    src = os.path.join(repo, "harness", "agents")
    if not os.path.isdir(src):
        return {}
    roles = load_roles(repo, error)
    header = ("<!-- generated by nousfx_sync src:{src}. "
              "Do not edit; change harness/agents and harness/models.toml and re-run. -->")
    return {os.path.join(claude_dir, "agents", fname): render(fname[:-3], text, roles, header, error)
            for fname, text in sources(repo, error).items()}
