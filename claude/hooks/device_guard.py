#!/usr/bin/env python3
"""PreToolUse hook: an agent does not create Android or iOS devices without Cesar's OK (NFX-341).

    python3 -I -B device_guard.py                 # Claude Code: asks; denies when nobody can answer
    python3 -I -B device_guard.py --format agy    # agy: always denies

Catches `avdmanager create`, `simctl create` and `simctl clone` typed as a command, also behind xcrun, wrappers,
`bash -c`, `eval`, `$(...)` and absolute paths. Quoted text and heredocs that only mention them pass. The slot
scripts create devices through subprocess calls, which no hook sees.

It is a guardrail against mistakes, not a sandbox: script files, `python -c`, text piped or here-string'd into a
shell, `env -S`, a tool path run from `$(xcrun -f ...)`, Xcode's own test clones and other creation tools are not
looked into. It never answers "allow", and anything it cannot read, or any error of its
own, passes with no output and exit 0, so it can never block another command.
"""
import importlib.util
import json
import os
import re
import sys

MAX_COMMAND = 100_000
MENTION = re.compile(r"avdmanager|simctl", re.I)
VALUE_FLAGS = {"simctl": {"--set", "--profiles"}, "xcrun": {"--sdk", "-sdk", "--toolchain", "-toolchain"},
               "avdmanager": set()}
XCRUN_LOOKUPS = {"-f", "--find", "-find", "--show-sdk-path"}
CREATES = {"avdmanager": {"create"}, "simctl": {"create", "clone"}}
REASON = ("This creates a new emulator or simulator, which fills Cesar's disk. Use the shared slots instead: "
          "the emulator-slot skill (Android) or the simulator-slot skill (iOS).")
ASK = REASON + " Approve only if this ticket truly needs another device."
DENY = REASON + " If this ticket truly needs another device, ask Cesar to run the command himself."


def parser_module():
    """pr_create_parser.py from this folder; -I keeps the folder off sys.path."""
    path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "pr_create_parser.py")
    spec = importlib.util.spec_from_file_location("pr_create_parser", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def first_positional(args, tool):
    """Index of the first word that is neither a flag of `tool` nor a flag's value, or None."""
    k = 0
    while k < len(args):
        text = args[k].text
        if not text.startswith("-"):
            return k
        k += 2 if text in VALUE_FLAGS[tool] else 1
    return None


def creates_device(parser, command, ps=False, depth=0):
    if depth > 5:
        return False

    def name_of(word):
        name = parser.command_name(word.text)
        return name[:-4] if name.endswith(".bat") else name

    def visit(words):
        while words and (words[0].text in parser.KEYWORDS or parser.ASSIGNMENT.match(words[0].text)):
            words = words[1:]
        if not words:
            return False
        name, args = name_of(words[0]), words[1:]
        if name in parser.WRAPPERS or name == "arch":
            if name == "command" and args and args[0].text in ("-v", "-V"):
                return False
            targets = {"avdmanager", "simctl", "xcrun", "eval", "arch"} | parser.SHELLS
            return any(visit(args[k:]) for k, w in enumerate(args) if name_of(w) in targets)
        if name == "xcrun":
            k = first_positional(args, "xcrun")
            if any(a.text in XCRUN_LOOKUPS for a in args[:k]):
                return False
            return k is not None and visit(args[k:])
        if name in CREATES:
            k = first_positional(args, name)
            return k is not None and args[k].text in CREATES[name]
        if name == "eval":
            script = args[1:] if args and args[0].text == "--" else args
            return creates_device(parser, " ".join(a.text for a in script), ps, depth + 1)
        for k, word in enumerate(words[:-1]):
            if name_of(word) in parser.SHELLS:
                for j in range(k + 1, len(words) - 1):
                    if parser.SHELL_C_FLAG.match(words[j].text):
                        inner = name_of(word) in ("pwsh", "powershell")
                        rest = words[j + 1:]
                        while rest and not inner and rest[0].text.startswith("-"):
                            rest = rest[1:]
                        script = rest if inner else rest[:1]
                        return creates_device(parser, " ".join(w.text for w in script), inner, depth + 1)
            if name in parser.PRINTERS:
                break
        return False

    return any(visit(event) for event in parser.parse(command, ps) if isinstance(event, list))


def found(command, shells):
    if not isinstance(command, str) or len(command) > MAX_COMMAND or not MENTION.search(command):
        return False
    parser = parser_module()
    for ps in shells:
        try:
            if creates_device(parser, command, ps):
                return True
        except ValueError:
            pass
    return False


def answer(payload, fmt, env, windows=os.name == "nt"):
    """The JSON to print for this hook payload, or None to stay silent."""
    if fmt == "agy":
        command = payload["toolCall"]["args"]["CommandLine"]
        return {"decision": "deny", "reason": DENY} if found(command, (False, True) if windows else (False,)) else None
    command = payload["tool_input"]["command"]
    if not found(command, (payload.get("tool_name") == "PowerShell",)):
        return None
    nobody = (payload.get("permission_mode") == "bypassPermissions"
              or env.get("VIA_UNATTENDED", "").strip().lower() in ("1", "true", "yes"))
    return {"hookSpecificOutput": {"hookEventName": "PreToolUse",
                                   "permissionDecision": "deny" if nobody else "ask",
                                   "permissionDecisionReason": DENY if nobody else ASK}}


def main(argv=None):
    try:
        argv = sys.argv[1:] if argv is None else argv
        fmt = "agy" if argv[:2] == ["--format", "agy"] else "claude"
        reply = answer(json.loads(sys.stdin.buffer.read().decode("utf-8")), fmt, os.environ)
        if reply:
            print(json.dumps(reply))
    except Exception:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
