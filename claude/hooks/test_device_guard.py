"""NFX-341: the device guard asks or denies before an agent creates an emulator or simulator."""
import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
GUARD = os.path.join(HERE, "device_guard.py")

CREATING = [
    "avdmanager create avd -n x -k img",
    "avdmanager -v create avd -n x",
    "$ANDROID_HOME/cmdline-tools/latest/bin/avdmanager create avd -n x",
    '"${ANDROID_HOME:-$HOME/Library/Android/sdk}/cmdline-tools/latest/bin/avdmanager" create avd -n x',
    "echo no | avdmanager create avd -n x",
    "avdmanager.bat create avd -n x",
    "xcrun simctl create 'ANI271 iPhone 17' com.apple.CoreSimulator.SimDeviceType.iPhone-17",
    "xcrun --sdk iphonesimulator simctl clone booted copy",
    "xcrun simctl --set /tmp/set create a b",
    "/usr/bin/xcrun simctl clone A B",
    "/Applications/Xcode.app/Contents/Developer/usr/bin/simctl create a b",
    "cd /tmp && xcrun simctl create a b",
    "true; xcrun simctl create a b",
    "ls\nxcrun simctl create a b",
    "ANDROID_HOME=/x avdmanager create avd -n y",
    "env A=1 xcrun simctl create a b",
    "timeout 60 xcrun simctl create a b",
    "bash -c 'xcrun simctl create a b'",
    'zsh -lc "avdmanager create avd -n x"',
    "bash -c -- 'xcrun simctl create a b'",
    "sh -c -e 'avdmanager create avd -n x'",
    "env -u bash xcrun simctl create a b",
    "arch -arm64 xcrun simctl create a b",
    "uv run xcrun simctl create a b",
    "flock /tmp/l xcrun simctl create a b",
    "sudo -u me env A=1 avdmanager create avd -n x",
    "eval -- 'xcrun simctl create a b'",
    "xcrun simctl clone ABC copy -f",
    "eval 'xcrun simctl create a b'",
    "UDID=$(xcrun simctl create a b)",
    'echo "$(xcrun simctl clone a b)"',
    "if true; then xcrun simctl create a b; fi",
]
HARMLESS = [
    "xcrun simctl list devices",
    "xcrun simctl boot ABC",
    "xcrun simctl delete unavailable",
    "xcrun --find simctl",
    "command -v avdmanager",
    "which avdmanager",
    "avdmanager list avd",
    "avdmanager delete avd -n create",
    "echo 'xcrun simctl create a b'",
    "git commit -m 'never run avdmanager create'",
    "grep -rn 'simctl clone' docs",
    "cat <<'EOF' > notes.md\nxcrun simctl create a b\nEOF",
    "python3 ~/.agents/skills/simulator-slot/scripts/simulator_slot.py setup",
    "python3 ~/.agents/skills/emulator-slot/scripts/emulator_slot.py setup",
    "xcrun simctl create 'unclosed",
]


def run(payload, *args, env=None, raw=None):
    clean = {k: v for k, v in os.environ.items() if k != "VIA_UNATTENDED"}
    r = subprocess.run([sys.executable, "-I", "-B", GUARD, *args], capture_output=True, text=True,
                       input=raw if raw is not None else json.dumps(payload), env={**clean, **(env or {})})
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout) if r.stdout.strip() else None


def claude(command, mode="default", tool="Bash", env=None):
    reply = run({"tool_name": tool, "tool_input": {"command": command}, "permission_mode": mode}, env=env)
    return reply and reply["hookSpecificOutput"]["permissionDecision"]


def agy(command):
    reply = run({"toolCall": {"name": "run_command", "args": {"CommandLine": command}}}, "--format", "agy")
    return reply and reply["decision"]


class GuardTest(unittest.TestCase):
    def test_creating_commands_ask(self):
        for command in CREATING:
            with self.subTest(command=command):
                self.assertEqual(claude(command), "ask")

    def test_other_commands_pass_silently(self):
        for command in HARMLESS:
            with self.subTest(command=command):
                self.assertIsNone(claude(command))
                self.assertIsNone(agy(command))

    def test_denies_when_nobody_can_answer(self):
        self.assertEqual(claude(CREATING[0], mode="bypassPermissions"), "deny")
        self.assertEqual(claude(CREATING[0], env={"VIA_UNATTENDED": "1"}), "deny")
        for mode in ("acceptEdits", "plan", "auto"):
            self.assertEqual(claude(CREATING[0], mode=mode), "ask")

    def test_agy_always_denies(self):
        self.assertEqual(agy("xcrun simctl create a b"), "deny")

    def test_powershell_path(self):
        self.assertEqual(claude(r"C:\Android\bin\avdmanager.bat create avd -n x", tool="PowerShell"), "ask")

    def test_bad_input_never_blocks(self):
        for raw in ("", "not json", "[]", '{"tool_input": {}}', '{"tool_input": {"command": 5}}'):
            with self.subTest(raw=raw):
                self.assertIsNone(run(None, raw=raw))
                self.assertIsNone(run(None, "--format", "agy", raw=raw))


if __name__ == "__main__":
    unittest.main()
